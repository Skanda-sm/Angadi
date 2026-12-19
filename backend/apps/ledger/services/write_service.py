import hashlib
import json
import threading
from datetime import datetime, timedelta
from datetime import timezone as dt_tz
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.db import connection, transaction
from django.utils import timezone

from apps.core.clients import cache_delete, write_audit_log
from apps.core.network import get_client_ip, get_user_agent
from apps.ledger.models import Customer, LedgerSyncQueue, Transaction, TransactionItem
from apps.ledger.window import get_shop_today, get_shop_tz
from config.exceptions import AppError, BusinessRuleError, ConflictError, ResourceNotFoundError

_SQLITE_CUSTOMER_LOCKS = {}
_SQLITE_LOCKS_GUARD = threading.Lock()


def _get_customer_lock(customer_id: str) -> threading.Lock:
    with _SQLITE_LOCKS_GUARD:
        lock = _SQLITE_CUSTOMER_LOCKS.get(customer_id)
        if lock is None:
            lock = threading.Lock()
            _SQLITE_CUSTOMER_LOCKS[customer_id] = lock
        return lock


def parse_money(raw_value, field_name="amount") -> Decimal:
    if raw_value is None or isinstance(raw_value, bool):
        raise AppError("VALIDATION_ERROR", f"Invalid {field_name}.", status_code=400)
    try:
        dec = Decimal(str(raw_value).strip())
    except (InvalidOperation, ValueError):
        raise AppError("VALIDATION_ERROR", f"{field_name} must be a valid decimal number.", status_code=400)
    if dec.is_nan() or dec.is_infinite():
        raise AppError("VALIDATION_ERROR", f"Invalid {field_name}.", status_code=400)
    if dec <= Decimal("0.00"):
        raise AppError("VALIDATION_ERROR", f"{field_name} must be greater than 0.", status_code=400)
    if dec.as_tuple().exponent < -2:
        raise AppError("VALIDATION_ERROR", f"{field_name} cannot have more than 2 decimal places.", status_code=400)
    max_amount = Decimal(settings.MAX_LEDGER_AMOUNT)
    if dec > max_amount:
        raise AppError("VALIDATION_ERROR", f"{field_name} exceeds maximum allowed limit.", status_code=400)
    return dec.quantize(Decimal("0.01"))


def _canonical_request_hash(payload: dict) -> str:
    encoded = json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _validate_txn_at(shop, raw_txn_at):
    now = timezone.now()
    if not raw_txn_at:
        return now
    if shop.backdate_limit_days == 0:
        raise BusinessRuleError(
            "BACKDATE_NOT_ALLOWED",
            "Backdating entries is disabled for this shop.",
        )
    if isinstance(raw_txn_at, str):
        from django.utils.dateparse import parse_datetime

        parsed = parse_datetime(raw_txn_at)
        if not parsed:
            raise AppError("VALIDATION_ERROR", "Invalid txn_at datetime.", status_code=400)
        if timezone.is_naive(parsed):
            parsed = timezone.make_aware(parsed, timezone.get_current_timezone())
        dt = parsed
    else:
        dt = raw_txn_at

    if dt > now + timedelta(minutes=5):
        raise BusinessRuleError("BACKDATE_NOT_ALLOWED", "Transaction time cannot be in the future.")
    earliest = now - timedelta(days=shop.backdate_limit_days)
    if dt < earliest:
        raise BusinessRuleError(
            "BACKDATE_NOT_ALLOWED",
            f"Backdating is limited to {shop.backdate_limit_days} days.",
        )
    return dt


def serialize_transaction(txn: Transaction) -> dict:
    return {
        "id": str(txn.id),
        "customer_id": str(txn.customer_id),
        "entry_no": txn.entry_no,
        "type": txn.txn_type,
        "effect": txn.effect,
        "amount": f"{txn.amount:.2f}",
        "balance_before": f"{txn.balance_before:.2f}",
        "balance_after": f"{txn.balance_after:.2f}",
        "payment_mode": txn.payment_mode,
        "reference_no": txn.reference_no,
        "bill_no": txn.bill_no,
        "description": txn.description,
        "due_date": txn.due_date.isoformat() if txn.due_date else None,
        "txn_at": txn.txn_at.isoformat(),
        "created_at": txn.created_at.isoformat(),
        "recorded_by": txn.created_by.full_name if txn.created_by_id else "",
        "reverses_txn_id": str(txn.reverses_txn_id) if txn.reverses_txn_id else None,
    }


def _record_entry(
    *,
    shop,
    user,
    user_role: str,
    customer_id: str,
    idempotency_key: str,
    req_hash: str,
    txn_type: str,
    effect: int,
    amount: Decimal,
    payment_mode: str | None = None,
    reference_no: str = "",
    bill_no: str = "",
    description: str = "",
    due_date=None,
    txn_at=None,
    override_limit: bool = False,
    items: list | None = None,
    reverses_txn: Transaction | None = None,
    request=None,
):
    if not idempotency_key or len(idempotency_key) > 64:
        raise AppError("IDEMPOTENCY_KEY_REQUIRED", "Idempotency-Key header is required.", status_code=400)

    lock = _get_customer_lock(str(customer_id)) if connection.vendor == "sqlite" else None
    if lock:
        lock.acquire()
    try:
        with transaction.atomic():
            existing = (
                Transaction.objects.select_related("created_by")
                .filter(shop_id=shop.id, idempotency_key=idempotency_key)
                .first()
            )
            if existing:
                if existing.request_hash and existing.request_hash != req_hash:
                    raise ConflictError(
                        "IDEMPOTENCY_CONFLICT",
                        "Idempotency-Key was already used with a different request payload.",
                    )
                return {
                    "transaction": serialize_transaction(existing),
                    "balance_before": f"{existing.balance_before:.2f}",
                    "balance_after": f"{existing.balance_after:.2f}",
                    "remaining": f"{existing.balance_after:.2f}",
                    "idempotent_replay": True,
                }

            cust_qs = Customer.objects.filter(shop_id=shop.id, id=customer_id, deleted_at__isnull=True)
            if connection.vendor == "postgresql":
                cust_qs = cust_qs.select_for_update()
            customer = cust_qs.first()
            if not customer:
                raise ResourceNotFoundError("NOT_FOUND", "Customer not found.")
            if not customer.is_active:
                raise BusinessRuleError("CUSTOMER_INACTIVE", "Customer is archived/inactive.")

            plan = shop.plan
            if plan.max_txn_per_month is not None:
                tz = get_shop_tz(shop)
                today_local = get_shop_today(shop)
                month_start = datetime(today_local.year, today_local.month, 1, tzinfo=tz).astimezone(dt_tz.utc)
                month_txns = Transaction.objects.filter(shop_id=shop.id, created_at__gte=month_start).count()
                if month_txns >= plan.max_txn_per_month:
                    raise BusinessRuleError(
                        "PLAN_LIMIT_REACHED",
                        f"Your {plan.name} plan allows up to {plan.max_txn_per_month} transactions per month.",
                    )

            effective_txn_at = txn_at if reverses_txn else _validate_txn_at(shop, txn_at)
            balance_before = customer.current_balance
            balance_after = (balance_before + (Decimal(effect) * amount)).quantize(Decimal("0.01"))

            warning_limit = False
            if txn_type == Transaction.TxnType.CREDIT:
                limit = customer.credit_limit if customer.credit_limit is not None else shop.default_credit_limit
                if limit is not None and balance_after > limit:
                    if shop.block_over_limit and not (override_limit and user_role == "OWNER"):
                        raise BusinessRuleError(
                            "CREDIT_LIMIT_EXCEEDED",
                            f"New balance ₹{balance_after:.2f} exceeds credit limit ₹{limit:.2f}.",
                            details={"limit": f"{limit:.2f}", "projected_balance": f"{balance_after:.2f}"},
                        )
                    warning_limit = True

            if txn_type == Transaction.TxnType.PAYMENT:
                if not shop.allow_advance_payment and amount > balance_before:
                    raise BusinessRuleError(
                        "OVERPAYMENT",
                        f"Payment ₹{amount:.2f} exceeds remaining balance ₹{balance_before:.2f}.",
                        details={"remaining": f"{balance_before:.2f}"},
                    )

            if reverses_txn is not None:
                if hasattr(reverses_txn, "reversed_by_txn"):
                    raise ConflictError("ALREADY_REVERSED", "This transaction has already been reversed.")

            next_entry_no = customer.entry_count + 1
            txn = Transaction.objects.create(
                shop=shop,
                customer=customer,
                entry_no=next_entry_no,
                txn_type=txn_type,
                effect=effect,
                amount=amount,
                balance_before=balance_before,
                balance_after=balance_after,
                payment_mode=payment_mode,
                reference_no=(reference_no or "")[:80],
                bill_no=(bill_no or "")[:60],
                description=(description or "")[:300],
                due_date=due_date,
                txn_at=effective_txn_at,
                created_by=user,
                reverses_txn=reverses_txn,
                idempotency_key=idempotency_key,
                request_hash=req_hash,
            )

            if items and txn_type == Transaction.TxnType.CREDIT:
                item_objs = []
                total_lines = Decimal("0.00")
                for it in items:
                    qty = Decimal(str(it["quantity"]))
                    unit_price = parse_money(it["unit_price"], "unit_price")
                    line_total = (qty * unit_price).quantize(Decimal("0.01"))
                    total_lines += line_total
                    item_objs.append(
                        TransactionItem(
                            shop=shop,
                            transaction=txn,
                            item_name=str(it["item_name"])[:120],
                            quantity=qty,
                            unit=str(it.get("unit") or "pcs")[:24],
                            unit_price=unit_price,
                            line_total=line_total,
                        )
                    )
                if total_lines != amount:
                    raise AppError(
                        "VALIDATION_ERROR",
                        "Sum of item line totals must equal credit amount.",
                        status_code=400,
                    )
                TransactionItem.objects.bulk_create(item_objs)

            customer.current_balance = balance_after
            customer.entry_count = next_entry_no
            update_fields = ["current_balance", "entry_count", "updated_at"]
            if txn_type == Transaction.TxnType.CREDIT:
                if customer.last_credit_at is None or effective_txn_at > customer.last_credit_at:
                    customer.last_credit_at = effective_txn_at
                    update_fields.append("last_credit_at")
            elif txn_type == Transaction.TxnType.PAYMENT:
                if customer.last_payment_at is None or effective_txn_at > customer.last_payment_at:
                    customer.last_payment_at = effective_txn_at
                    update_fields.append("last_payment_at")
            customer.save(update_fields=update_fields)

            LedgerSyncQueue.objects.create(
                shop=shop,
                customer=customer,
                reason=LedgerSyncQueue.Reason.ENTRY,
            )

            def _after_commit():
                cache_delete(f"shop:{shop.id}:dash")
                write_audit_log(
                    shop_id=shop.id,
                    user_id=user.id,
                    role=user_role,
                    action=f"LEDGER_{txn_type}",
                    entity_type="transaction",
                    entity_id=txn.id,
                    after={
                        "customer_id": str(customer.id),
                        "entry_no": next_entry_no,
                        "amount": f"{amount:.2f}",
                        "balance_after": f"{balance_after:.2f}",
                    },
                    ip=get_client_ip(request) if request else None,
                    user_agent=get_user_agent(request) if request else None,
                    request_id=getattr(request, "request_id", None) if request else None,
                )

            transaction.on_commit(_after_commit)

            return {
                "transaction": serialize_transaction(txn),
                "balance_before": f"{balance_before:.2f}",
                "balance_after": f"{balance_after:.2f}",
                "remaining": f"{balance_after:.2f}",
                "credit_limit_warning": warning_limit,
                "idempotent_replay": False,
            }
    finally:
        if lock:
            lock.release()


def record_credit(*, shop, user, user_role, customer_id, idempotency_key, data, request=None):
    amount = parse_money(data.get("amount"), "amount")
    req_hash = _canonical_request_hash(
        {
            "op": "CREDIT",
            "customer_id": str(customer_id),
            "amount": f"{amount:.2f}",
            "bill_no": data.get("bill_no", ""),
            "description": data.get("description", ""),
            "due_date": str(data.get("due_date") or ""),
            "txn_at": str(data.get("txn_at") or ""),
        }
    )
    return _record_entry(
        shop=shop,
        user=user,
        user_role=user_role,
        customer_id=customer_id,
        idempotency_key=idempotency_key,
        req_hash=req_hash,
        txn_type=Transaction.TxnType.CREDIT,
        effect=1,
        amount=amount,
        bill_no=data.get("bill_no", ""),
        description=data.get("description", ""),
        due_date=data.get("due_date"),
        txn_at=data.get("txn_at"),
        override_limit=bool(data.get("override_limit", False)),
        items=data.get("items"),
        request=request,
    )


def record_payment(*, shop, user, user_role, customer_id, idempotency_key, data, request=None):
    amount = parse_money(data.get("amount"), "amount")
    mode = (data.get("payment_mode") or "").upper()
    if mode not in Transaction.PaymentMode.values:
        raise AppError(
            "VALIDATION_ERROR",
            "payment_mode must be one of CASH, UPI, CARD, BANK, OTHER.",
            status_code=400,
        )
    req_hash = _canonical_request_hash(
        {
            "op": "PAYMENT",
            "customer_id": str(customer_id),
            "amount": f"{amount:.2f}",
            "payment_mode": mode,
            "reference_no": data.get("reference_no", ""),
            "description": data.get("note") or data.get("description", ""),
            "txn_at": str(data.get("txn_at") or ""),
        }
    )
    return _record_entry(
        shop=shop,
        user=user,
        user_role=user_role,
        customer_id=customer_id,
        idempotency_key=idempotency_key,
        req_hash=req_hash,
        txn_type=Transaction.TxnType.PAYMENT,
        effect=-1,
        amount=amount,
        payment_mode=mode,
        reference_no=data.get("reference_no", ""),
        description=data.get("note") or data.get("description", ""),
        txn_at=data.get("txn_at"),
        request=request,
    )


def record_adjustment(*, shop, user, user_role, customer_id, idempotency_key, data, request=None):
    if user_role != "OWNER":
        raise AppError("FORBIDDEN", "Only the shop owner can record adjustments.", status_code=403)
    direction = (data.get("direction") or "").upper()
    if direction not in ("INCREASE", "DECREASE"):
        raise AppError("VALIDATION_ERROR", "direction must be INCREASE or DECREASE.", status_code=400)
    reason = (data.get("reason") or "").strip()
    if not reason:
        raise AppError("VALIDATION_ERROR", "reason is required for adjustments.", status_code=400)
    amount = parse_money(data.get("amount"), "amount")
    effect = 1 if direction == "INCREASE" else -1
    req_hash = _canonical_request_hash(
        {
            "op": "ADJUSTMENT",
            "customer_id": str(customer_id),
            "direction": direction,
            "amount": f"{amount:.2f}",
            "reason": reason,
        }
    )
    return _record_entry(
        shop=shop,
        user=user,
        user_role=user_role,
        customer_id=customer_id,
        idempotency_key=idempotency_key,
        req_hash=req_hash,
        txn_type=Transaction.TxnType.ADJUSTMENT,
        effect=effect,
        amount=amount,
        description=reason,
        request=request,
    )


def reverse_transaction(*, shop, user, user_role, transaction_id, idempotency_key, reason, request=None):
    if user_role != "OWNER":
        raise AppError("FORBIDDEN", "Only the shop owner can reverse an entry.", status_code=403)
    reason_clean = (reason or "").strip()
    if not reason_clean:
        raise AppError("VALIDATION_ERROR", "reason is required to reverse a transaction.", status_code=400)

    target = Transaction.objects.filter(shop_id=shop.id, id=transaction_id).first()
    if not target:
        raise ResourceNotFoundError("NOT_FOUND", "Transaction not found.")
    if target.txn_type == Transaction.TxnType.REVERSAL:
        raise BusinessRuleError("CANNOT_REVERSE_REVERSAL", "Cannot reverse a reversal entry.")

    req_hash = _canonical_request_hash(
        {
            "op": "REVERSAL",
            "transaction_id": str(transaction_id),
            "reason": reason_clean,
        }
    )
    return _record_entry(
        shop=shop,
        user=user,
        user_role=user_role,
        customer_id=target.customer_id,
        idempotency_key=idempotency_key,
        req_hash=req_hash,
        txn_type=Transaction.TxnType.REVERSAL,
        effect=-target.effect,
        amount=target.amount,
        description=f"Reversal #{target.entry_no}: {reason_clean}",
        txn_at=timezone.now(),
        reverses_txn=target,
        request=request,
    )
