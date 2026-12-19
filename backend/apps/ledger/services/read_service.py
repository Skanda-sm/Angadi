import hashlib
import logging
from decimal import Decimal

from django.db.models import Count, Max, Min, Sum
from django.db.models.functions import Coalesce

from apps.core.clients import get_mongo_db, invalidate_mongo
from apps.ledger.models import Customer, LedgerSyncQueue, Transaction
from apps.ledger.window import compute_ledger_window
from config.exceptions import ResourceNotFoundError

logger = logging.getLogger(__name__)


def compute_doc_checksum(customer_id: str, last_entry_no: int, closing_balance: Decimal) -> str:
    raw = f"{customer_id}|{last_entry_no}|{closing_balance:.2f}"
    return "sha256:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _to_decimal(val) -> Decimal:
    if val is None:
        return Decimal("0.00")
    if hasattr(val, "to_decimal"):
        return val.to_decimal().quantize(Decimal("0.01"))
    return Decimal(str(val)).quantize(Decimal("0.01"))


def _compute_running_and_totals(carried_amount: Decimal, chronological_entries: list[dict]):
    running = carried_amount
    credit_total = Decimal("0.00")
    payment_total = Decimal("0.00")

    for e in chronological_entries:
        amt = _to_decimal(e["amount"])
        eff = int(e["effect"])
        running = (running + Decimal(eff) * amt).quantize(Decimal("0.01"))
        e["running_balance"] = f"{running:.2f}"
        e["amount"] = f"{amt:.2f}"
        if eff == 1:
            credit_total += amt
        else:
            payment_total += amt

    return running, credit_total.quantize(Decimal("0.01")), payment_total.quantize(Decimal("0.01"))


def _serialize_sql_entry(txn: Transaction, reversed_ids: set[str]) -> dict:
    return {
        "entry_no": txn.entry_no,
        "txn_id": str(txn.id),
        "type": txn.txn_type,
        "effect": txn.effect,
        "amount": txn.amount,
        "running_balance": "0.00",
        "txn_at": txn.txn_at.isoformat(),
        "recorded_at": txn.created_at.isoformat(),
        "payment_mode": txn.payment_mode,
        "reference_no": txn.reference_no,
        "bill_no": txn.bill_no,
        "description": txn.description,
        "due_date": txn.due_date.isoformat() if txn.due_date else None,
        "recorded_by": txn.created_by.full_name if txn.created_by_id else "",
        "reversed": str(txn.id) in reversed_ids,
        "reverses_txn_id": str(txn.reverses_txn_id) if txn.reverses_txn_id else None,
    }


def _queue_rebuild_safely(shop_id, customer_id):
    try:
        LedgerSyncQueue.objects.create(
            shop_id=shop_id,
            customer_id=customer_id,
            reason=LedgerSyncQueue.Reason.MANUAL,
        )
    except Exception:
        pass


def get_customer_ledger_view(shop, customer_id: str, window_months: int | None = None, as_of_date=None):
    customer = Customer.objects.filter(shop_id=shop.id, id=customer_id, deleted_at__isnull=True).first()
    if not customer:
        raise ResourceNotFoundError("NOT_FOUND", "Customer not found.")

    months, today_local, from_date, window_from_dt = compute_ledger_window(
        shop, window_months=window_months, as_of_date=as_of_date
    )

    reversed_ids = set(
        str(x)
        for x in Transaction.objects.filter(
            shop_id=shop.id, customer_id=customer.id, reverses_txn_id__isnull=False
        ).values_list("reverses_txn_id", flat=True)
    )

    # Try MongoDB snapshot + SQL delta (Rules M2-M5) when viewing shop's configured window
    mongo_db = get_mongo_db()
    if mongo_db is not None and months == shop.ledger_window_months and as_of_date is None:
        try:
            doc = mongo_db.customer_ledger_view.find_one(
                {"shop_id": str(shop.id), "customer_id": str(customer.id)}
            )
            if doc:
                win = doc.get("window", {})
                sync_meta = doc.get("sync", {})
                doc_closing = _to_decimal(doc.get("closing_balance"))
                last_entry_no = int(sync_meta.get("last_entry_no", 0))
                expected_checksum = compute_doc_checksum(str(customer.id), last_entry_no, doc_closing)

                doc_valid = (
                    doc.get("schema_version") == 1
                    and win.get("months") == months
                    and win.get("from_date") == from_date.isoformat()
                    and last_entry_no <= customer.entry_count
                    and sync_meta.get("checksum") == expected_checksum
                )
                if doc_valid:
                    cf = doc.get("carried_forward", {})
                    cf_credit = _to_decimal(cf.get("credit_total"))
                    cf_payment = _to_decimal(cf.get("payment_total"))
                    cf_amount = _to_decimal(cf.get("amount"))
                    cf_count = int(cf.get("entries_count", 0))

                    base_entries = []
                    for e in doc.get("entries", []):
                        entry_copy = dict(e)
                        entry_copy["amount"] = _to_decimal(entry_copy.get("amount"))
                        if hasattr(entry_copy.get("txn_at"), "isoformat"):
                            entry_copy["txn_at"] = entry_copy["txn_at"].isoformat()
                        if hasattr(entry_copy.get("recorded_at"), "isoformat"):
                            entry_copy["recorded_at"] = entry_copy["recorded_at"].isoformat()
                        entry_copy["reversed"] = entry_copy.get("txn_id") in reversed_ids
                        base_entries.append(entry_copy)

                    delta_txns = list(
                        Transaction.objects.select_related("created_by")
                        .filter(shop_id=shop.id, customer_id=customer.id, entry_no__gt=last_entry_no)
                        .order_by("txn_at", "entry_no")
                    )

                    for d in delta_txns:
                        if d.txn_at < window_from_dt:
                            # Rule M4: Late/backdated delta before window rolls into Previous balance
                            if d.effect == 1:
                                cf_credit += d.amount
                            else:
                                cf_payment += d.amount
                            cf_amount = (cf_amount + Decimal(d.effect) * d.amount).quantize(Decimal("0.01"))
                            cf_count += 1
                        else:
                            base_entries.append(_serialize_sql_entry(d, reversed_ids))

                    base_entries.sort(key=lambda x: (x["txn_at"], int(x["entry_no"])))
                    closing_bal, win_credit, win_payment = _compute_running_and_totals(
                        cf_amount, base_entries
                    )
                    if closing_bal == customer.current_balance:
                        unpaid_in_window = bool(
                            cf_amount > Decimal("0.00")
                            and not any(e["type"] == Transaction.TxnType.PAYMENT for e in base_entries)
                        )
                        days_since = (
                            (today_local - customer.last_payment_at.astimezone(window_from_dt.tzinfo).date()).days
                            if customer.last_payment_at
                            else None
                        )
                        # Return newest first for mobile display (Rule R12)
                        base_entries.reverse()
                        return _format_ledger_response(
                            customer=customer,
                            months=months,
                            from_date=from_date,
                            today_local=today_local,
                            cf_amount=cf_amount,
                            cf_credit=cf_credit,
                            cf_payment=cf_payment,
                            cf_count=cf_count,
                            cf_oldest=cf.get("oldest_entry_at"),
                            cf_newest=cf.get("newest_entry_at"),
                            entries=base_entries,
                            win_credit=win_credit,
                            win_payment=win_payment,
                            closing_balance=closing_bal,
                            days_since_last_payment=days_since,
                            unpaid_in_window=unpaid_in_window,
                            source="mongo+sql_delta",
                        )
                    logger.warning(
                        "Ledger snapshot mismatch for customer %s (mongo=%s, sql=%s); falling back to SQL",
                        customer.id,
                        closing_bal,
                        customer.current_balance,
                    )
                _queue_rebuild_safely(shop.id, customer.id)
        except Exception as exc:
            invalidate_mongo()
            logger.warning("MongoDB read failed for customer %s, falling back to SQL: %s", customer.id, exc)

    # Rule M6: Pure SQL path (exact source of truth)
    older_qs = Transaction.objects.filter(
        shop_id=shop.id, customer_id=customer.id, txn_at__lt=window_from_dt
    )
    older_credits = (
        older_qs.filter(effect=1).aggregate(s=Coalesce(Sum("amount"), Decimal("0.00")))["s"]
    )
    older_payments = (
        older_qs.filter(effect=-1).aggregate(s=Coalesce(Sum("amount"), Decimal("0.00")))["s"]
    )
    older_meta = older_qs.aggregate(
        cnt=Count("id"),
        oldest=Min("txn_at"),
        newest=Max("txn_at"),
    )
    cf_amount = (older_credits - older_payments).quantize(Decimal("0.01"))
    cf_count = int(older_meta["cnt"] or 0)

    window_txns = list(
        Transaction.objects.select_related("created_by")
        .filter(shop_id=shop.id, customer_id=customer.id, txn_at__gte=window_from_dt)
        .order_by("txn_at", "entry_no")
    )
    chronological = [_serialize_sql_entry(t, reversed_ids) for t in window_txns]
    closing_bal, win_credit, win_payment = _compute_running_and_totals(cf_amount, chronological)

    unpaid_in_window = bool(
        cf_amount > Decimal("0.00")
        and not any(t.txn_type == Transaction.TxnType.PAYMENT for t in window_txns)
    )
    from apps.ledger.window import get_shop_tz

    shop_tz = get_shop_tz(shop)
    days_since = (
        (today_local - customer.last_payment_at.astimezone(shop_tz).date()).days
        if customer.last_payment_at
        else None
    )

    chronological.reverse()
    return _format_ledger_response(
        customer=customer,
        months=months,
        from_date=from_date,
        today_local=today_local,
        cf_amount=cf_amount,
        cf_credit=older_credits,
        cf_payment=older_payments,
        cf_count=cf_count,
        cf_oldest=older_meta["oldest"].isoformat() if older_meta["oldest"] else None,
        cf_newest=older_meta["newest"].isoformat() if older_meta["newest"] else None,
        entries=chronological,
        win_credit=win_credit,
        win_payment=win_payment,
        closing_balance=closing_bal,
        days_since_last_payment=days_since,
        unpaid_in_window=unpaid_in_window,
        source="sql",
    )


def _format_ledger_response(
    *,
    customer,
    months,
    from_date,
    today_local,
    cf_amount,
    cf_credit,
    cf_payment,
    cf_count,
    cf_oldest,
    cf_newest,
    entries,
    win_credit,
    win_payment,
    closing_balance,
    days_since_last_payment,
    unpaid_in_window,
    source,
):
    return {
        "customer": {
            "id": str(customer.id),
            "name": customer.name,
            "phone": customer.phone,
            "credit_limit": f"{customer.credit_limit:.2f}" if customer.credit_limit is not None else None,
            "current_balance": f"{customer.current_balance:.2f}",
        },
        "window": {
            "months": months,
            "from_date": from_date.isoformat(),
            "to_date": today_local.isoformat(),
        },
        "carried_forward": {
            "amount": f"{cf_amount:.2f}",
            "credit_total": f"{cf_credit:.2f}",
            "payment_total": f"{cf_payment:.2f}",
            "entries_count": cf_count,
            "oldest_entry_at": cf_oldest,
            "newest_entry_at": cf_newest,
        },
        "entries": entries,
        "window_totals": {
            "credit": f"{win_credit:.2f}",
            "payment": f"{win_payment:.2f}",
            "entries_count": len(entries),
        },
        "closing_balance": f"{closing_balance:.2f}",
        "last_payment_at": customer.last_payment_at.isoformat() if customer.last_payment_at else None,
        "days_since_last_payment": days_since_last_payment,
        "unpaid_in_window": unpaid_in_window,
        "source": source,
    }


def get_older_ledger_entries(shop, customer_id: str, cursor_entry_no: int | None = None, limit: int = 50):
    customer = Customer.objects.filter(shop_id=shop.id, id=customer_id, deleted_at__isnull=True).first()
    if not customer:
        raise ResourceNotFoundError("NOT_FOUND", "Customer not found.")

    _, _, from_date, window_from_dt = compute_ledger_window(shop)
    qs = Transaction.objects.select_related("created_by").filter(
        shop_id=shop.id, customer_id=customer.id, txn_at__lt=window_from_dt
    )
    if cursor_entry_no is not None:
        qs = qs.filter(entry_no__lt=cursor_entry_no)

    qs = qs.order_by("-txn_at", "-entry_no")[: limit + 1]
    rows = list(qs)
    has_more = len(rows) > limit
    rows = rows[:limit]

    reversed_ids = set(
        str(x)
        for x in Transaction.objects.filter(
            shop_id=shop.id, customer_id=customer.id, reverses_txn_id__isnull=False
        ).values_list("reverses_txn_id", flat=True)
    )
    entries = []
    for t in rows:
        entries.append(
            {
                "entry_no": t.entry_no,
                "txn_id": str(t.id),
                "type": t.txn_type,
                "effect": t.effect,
                "amount": f"{t.amount:.2f}",
                "balance_after": f"{t.balance_after:.2f}",
                "payment_mode": t.payment_mode,
                "bill_no": t.bill_no,
                "description": t.description,
                "txn_at": t.txn_at.isoformat(),
                "recorded_by": t.created_by.full_name if t.created_by_id else "",
                "reversed": str(t.id) in reversed_ids,
            }
        )
    next_cursor = rows[-1].entry_no if has_more and rows else None
    return {
        "window_from": from_date.isoformat(),
        "entries": entries,
        "next_cursor": next_cursor,
    }
