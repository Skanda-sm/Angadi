from datetime import datetime, time, timedelta
from datetime import timezone as dt_tz
from decimal import Decimal
from pathlib import Path

from django.core import signing
from django.db import IntegrityError, transaction
from django.db.models import Q, Sum
from django.db.models.functions import Coalesce
from django.http import FileResponse, HttpResponse
from django.utils import timezone
from django.utils.dateparse import parse_date
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.serializers import normalize_phone
from apps.core.clients import cache_delete, check_rate_limit, get_mongo_db, invalidate_mongo, write_audit_log
from apps.core.network import get_client_ip, get_user_agent
from apps.core.otp_providers import dispatch_reminder
from apps.core.permissions import IsPlatformAdmin, IsShopOwner, IsShopUser
from apps.ledger.models import (
    AuditOutbox,
    Customer,
    ExportJob,
    LedgerSyncRun,
    ReminderLog,
    Transaction,
)
from apps.ledger.services.read_service import get_customer_ledger_view, get_older_ledger_entries
from apps.ledger.services.reports_service import (
    generate_customer_statement_csv,
    generate_customer_statement_pdf,
    generate_transaction_receipt_pdf,
    get_ageing_report,
    get_collections_report,
    get_daily_report,
    get_dashboard_metrics,
    get_long_overdue_customers,
    run_export_job,
)
from apps.ledger.services.sync_service import run_nightly_sync
from apps.ledger.services.voice_service import parse_voice_command
from apps.ledger.services.write_service import (
    parse_money,
    record_adjustment,
    record_credit,
    record_payment,
    reverse_transaction,
    serialize_transaction,
)
from apps.ledger.window import compute_ledger_window, get_shop_today, get_shop_tz
from config.exceptions import AppError, BusinessRuleError, RateLimitError, ResourceNotFoundError


def _reject_mongo_operators(val):
    """Reject NoSQL operator injection attempts in JSON bodies or query filters."""
    if isinstance(val, dict):
        for k, v in val.items():
            if isinstance(k, str) and k.startswith("$"):
                raise AppError("VALIDATION_ERROR", "Invalid operator in request.", status_code=400)
            _reject_mongo_operators(v)
    elif isinstance(val, list):
        for item in val:
            _reject_mongo_operators(item)
    elif isinstance(val, str):
        stripped = val.strip()
        if stripped.startswith("{") and '"$' in stripped:
            raise AppError("VALIDATION_ERROR", "Invalid filter operator.", status_code=400)


def _get_customer_or_404(shop_id, customer_id) -> Customer:
    c = Customer.objects.filter(shop_id=shop_id, id=customer_id, deleted_at__isnull=True).first()
    if not c:
        raise ResourceNotFoundError("NOT_FOUND", "Customer not found.")
    return c


def _is_customer_unpaid_in_window(shop, customer: Customer, window_from_dt) -> bool:
    if customer.current_balance <= Decimal("0.00"):
        return False
    older_qs = Transaction.objects.filter(
        shop_id=shop.id, customer_id=customer.id, txn_at__lt=window_from_dt
    )
    pos = older_qs.filter(effect=1).aggregate(s=Coalesce(Sum("amount"), Decimal("0.00")))["s"]
    neg = older_qs.filter(effect=-1).aggregate(s=Coalesce(Sum("amount"), Decimal("0.00")))["s"]
    if (pos - neg) <= Decimal("0.00"):
        return False
    return not Transaction.objects.filter(
        shop_id=shop.id,
        customer_id=customer.id,
        txn_at__gte=window_from_dt,
        txn_type=Transaction.TxnType.PAYMENT,
    ).exists()


def _serialize_customer_summary(c: Customer, unpaid_in_window: bool = False) -> dict:
    return {
        "id": str(c.id),
        "name": c.name,
        "phone": c.phone,
        "alt_phone": c.alt_phone,
        "address": c.address,
        "notes": c.notes,
        "credit_limit": f"{c.credit_limit:.2f}" if c.credit_limit is not None else None,
        "current_balance": f"{c.current_balance:.2f}",
        "entry_count": c.entry_count,
        "last_credit_at": c.last_credit_at.isoformat() if c.last_credit_at else None,
        "last_payment_at": c.last_payment_at.isoformat() if c.last_payment_at else None,
        "is_active": c.is_active,
        "unpaid_in_window": unpaid_in_window,
    }


def _send_and_log_reminder(shop, customer: Customer, channel: str, message: str, user) -> ReminderLog:
    status_val, prov_id = dispatch_reminder(customer.phone, message, channel=channel)
    rec = ReminderLog.objects.create(
        shop=shop,
        customer=customer,
        channel=channel,
        message=message,
        status=status_val,
        provider_message_id=prov_id,
        created_by=user,
    )
    mongo_db = get_mongo_db()
    if mongo_db is not None:
        try:
            mongo_db.notification_logs.insert_one(
                {
                    "shop_id": str(shop.id),
                    "customer_id": str(customer.id),
                    "channel": channel,
                    "to_masked": f"***{customer.phone[-4:]}" if customer.phone else "",
                    "status": status_val,
                    "provider_message_id": prov_id,
                    "ts": timezone.now(),
                }
            )
        except Exception:
            invalidate_mongo()
    return rec


class CustomerListCreateView(APIView):
    permission_classes = [IsShopUser]

    def get(self, request):
        for k, v in request.query_params.items():
            _reject_mongo_operators(v)
        shop = request.shop
        qs = Customer.objects.filter(shop_id=shop.id, deleted_at__isnull=True)

        is_active_param = request.query_params.get("is_active")
        if is_active_param == "false":
            qs = qs.filter(is_active=False)
        elif is_active_param != "all":
            qs = qs.filter(is_active=True)

        q = (request.query_params.get("q") or "").strip()
        if q:
            qs = qs.filter(Q(name__icontains=q) | Q(phone__icontains=q) | Q(notes__icontains=q))

        has_balance = request.query_params.get("has_balance")
        if has_balance == "true":
            qs = qs.filter(current_balance__gt=Decimal("0.00"))
        elif has_balance == "false":
            qs = qs.filter(current_balance__lte=Decimal("0.00"))

        sort = request.query_params.get("sort") or "-current_balance"
        allowed_sorts = {
            "name": "name",
            "-name": "-name",
            "balance": "current_balance",
            "-balance": "-current_balance",
            "current_balance": "current_balance",
            "-current_balance": "-current_balance",
            "-updated_at": "-updated_at",
        }
        qs = qs.order_by(allowed_sorts.get(sort, "-current_balance"), "name")

        unpaid_filter = request.query_params.get("unpaid_in_window") == "true"
        _, _, _, window_from_dt = compute_ledger_window(shop)

        if unpaid_filter:
            all_rows = list(qs)
            filtered = [
                (c, True)
                for c in all_rows
                if _is_customer_unpaid_in_window(shop, c, window_from_dt)
            ]
            total = len(filtered)
            page = max(1, int(request.query_params.get("page", 1)))
            page_size = min(100, max(1, int(request.query_params.get("page_size", 25))))
            chunk = filtered[(page - 1) * page_size : page * page_size]
            results = [_serialize_customer_summary(c, u) for c, u in chunk]
        else:
            total = qs.count()
            page = max(1, int(request.query_params.get("page", 1)))
            page_size = min(100, max(1, int(request.query_params.get("page_size", 25))))
            chunk = list(qs[(page - 1) * page_size : page * page_size])
            results = [
                _serialize_customer_summary(c, _is_customer_unpaid_in_window(shop, c, window_from_dt))
                for c in chunk
            ]

        return Response(
            {
                "results": results,
                "count": total,
                "page": page,
                "page_size": page_size,
                "has_next": (page * page_size) < total,
            }
        )

    def post(self, request):
        _reject_mongo_operators(request.data)
        shop = request.shop
        plan = shop.plan
        if plan.max_customers is not None:
            active_count = Customer.objects.filter(shop_id=shop.id, deleted_at__isnull=True).count()
            if active_count >= plan.max_customers:
                raise BusinessRuleError(
                    "PLAN_LIMIT_REACHED",
                    f"Your {plan.name} plan allows up to {plan.max_customers} customers.",
                )

        name = (request.data.get("name") or "").strip()
        if not name:
            raise AppError("VALIDATION_ERROR", "Customer name is required.", status_code=400)

        raw_phone = (request.data.get("phone") or "").strip()
        phone = normalize_phone(raw_phone) if raw_phone else None

        raw_alt = (request.data.get("alt_phone") or "").strip()
        alt_phone = normalize_phone(raw_alt) if raw_alt else ""

        credit_limit = None
        if request.data.get("credit_limit") not in (None, ""):
            if request.user_role != "OWNER":
                raise AppError("FORBIDDEN", "Only owner can set custom credit limits.", status_code=403)
            credit_limit = parse_money(request.data.get("credit_limit"), "credit_limit")

        opening_balance_raw = request.data.get("opening_balance")

        try:
            with transaction.atomic():
                cust = Customer.objects.create(
                    shop=shop,
                    name=name[:120],
                    phone=phone,
                    alt_phone=alt_phone,
                    address=(request.data.get("address") or "").strip(),
                    notes=(request.data.get("notes") or "").strip(),
                    credit_limit=credit_limit,
                    created_by=request.user,
                )
                if opening_balance_raw not in (None, "", "0", "0.00", 0):
                    if request.user_role != "OWNER":
                        raise AppError(
                            "FORBIDDEN",
                            "Only owner can set an opening balance.",
                            status_code=403,
                        )
                    record_adjustment(
                        shop=shop,
                        user=request.user,
                        user_role=request.user_role,
                        customer_id=cust.id,
                        idempotency_key=f"opening-{cust.id}",
                        data={
                            "direction": "INCREASE",
                            "amount": opening_balance_raw,
                            "reason": "Opening balance",
                        },
                        request=request,
                    )
                    cust.refresh_from_db()
        except IntegrityError:
            raise AppError(
                "CUSTOMER_PHONE_EXISTS",
                "Another active customer in this shop already uses this phone number.",
                status_code=409,
            )

        cache_delete(f"shop:{shop.id}:dash")
        write_audit_log(
            shop_id=shop.id,
            user_id=request.user.id,
            role=request.user_role,
            action="CUSTOMER_CREATED",
            entity_type="customer",
            entity_id=cust.id,
            after={"name": cust.name, "phone": cust.phone},
            ip=get_client_ip(request),
            user_agent=get_user_agent(request),
            request_id=getattr(request, "request_id", None),
        )
        return Response(_serialize_customer_summary(cust, False), status=status.HTTP_201_CREATED)


class CustomerDetailView(APIView):
    permission_classes = [IsShopUser]

    def get(self, request, customer_id):
        c = _get_customer_or_404(request.shop_id, customer_id)
        _, _, _, window_from_dt = compute_ledger_window(request.shop)
        return Response(
            _serialize_customer_summary(c, _is_customer_unpaid_in_window(request.shop, c, window_from_dt))
        )

    def patch(self, request, customer_id):
        _reject_mongo_operators(request.data)
        c = _get_customer_or_404(request.shop_id, customer_id)
        before = _serialize_customer_summary(c)

        if "name" in request.data:
            name = (request.data.get("name") or "").strip()
            if not name:
                raise AppError("VALIDATION_ERROR", "Customer name cannot be empty.", status_code=400)
            c.name = name[:120]
        if "phone" in request.data:
            raw_phone = (request.data.get("phone") or "").strip()
            c.phone = normalize_phone(raw_phone) if raw_phone else None
        if "alt_phone" in request.data:
            raw_alt = (request.data.get("alt_phone") or "").strip()
            c.alt_phone = normalize_phone(raw_alt) if raw_alt else ""
        if "address" in request.data:
            c.address = (request.data.get("address") or "").strip()
        if "notes" in request.data:
            c.notes = (request.data.get("notes") or "").strip()
        if "credit_limit" in request.data:
            if request.user_role != "OWNER":
                raise AppError("FORBIDDEN", "Only owner can update credit limit.", status_code=403)
            val = request.data.get("credit_limit")
            c.credit_limit = parse_money(val, "credit_limit") if val not in (None, "") else None

        try:
            c.save()
        except IntegrityError:
            raise AppError(
                "CUSTOMER_PHONE_EXISTS",
                "Another active customer in this shop already uses this phone number.",
                status_code=409,
            )

        after = _serialize_customer_summary(c)
        write_audit_log(
            shop_id=request.shop_id,
            user_id=request.user.id,
            role=request.user_role,
            action="CUSTOMER_UPDATED",
            entity_type="customer",
            entity_id=c.id,
            before=before,
            after=after,
            ip=get_client_ip(request),
            user_agent=get_user_agent(request),
            request_id=getattr(request, "request_id", None),
        )
        return Response(after)


class CustomerDeactivateView(APIView):
    permission_classes = [IsShopOwner]

    def post(self, request, customer_id):
        c = _get_customer_or_404(request.shop_id, customer_id)
        if c.current_balance != Decimal("0.00"):
            raise BusinessRuleError(
                "NON_ZERO_BALANCE",
                "Cannot archive a customer with an outstanding balance. Record a payment or adjustment first.",
            )
        c.is_active = False
        c.save(update_fields=["is_active", "updated_at"])
        cache_delete(f"shop:{request.shop_id}:dash")
        return Response(_serialize_customer_summary(c))


class CustomerActivateView(APIView):
    permission_classes = [IsShopOwner]

    def post(self, request, customer_id):
        c = _get_customer_or_404(request.shop_id, customer_id)
        c.is_active = True
        c.save(update_fields=["is_active", "updated_at"])
        cache_delete(f"shop:{request.shop_id}:dash")
        return Response(_serialize_customer_summary(c))


class CustomerDataExportView(APIView):
    """DPDP privacy right: export customer profile and complete ledger."""

    permission_classes = [IsShopOwner]

    def get(self, request, customer_id):
        c = _get_customer_or_404(request.shop_id, customer_id)
        txns = [
            serialize_transaction(t)
            for t in Transaction.objects.select_related("created_by")
            .filter(shop_id=request.shop_id, customer_id=c.id)
            .order_by("entry_no")
        ]
        return Response({"customer": _serialize_customer_summary(c), "transactions": txns})


class CustomerAnonymizeView(APIView):
    """DPDP privacy right: scrub PII while preserving balanced accounting entries."""

    permission_classes = [IsShopOwner]

    def post(self, request, customer_id):
        c = _get_customer_or_404(request.shop_id, customer_id)
        if c.current_balance != Decimal("0.00"):
            raise BusinessRuleError(
                "NON_ZERO_BALANCE",
                "Cannot delete/anonymize customer personal data while balance is non-zero.",
            )
        c.name = f"Deleted Customer #{str(c.id)[:6]}"
        c.phone = None
        c.alt_phone = ""
        c.address = ""
        c.notes = ""
        c.is_active = False
        c.deleted_at = timezone.now()
        c.save()
        write_audit_log(
            shop_id=request.shop_id,
            user_id=request.user.id,
            role=request.user_role,
            action="CUSTOMER_ANONYMIZED",
            entity_type="customer",
            entity_id=c.id,
            ip=get_client_ip(request),
            user_agent=get_user_agent(request),
            request_id=getattr(request, "request_id", None),
        )
        return Response({"id": str(c.id), "anonymized": True})


class CustomerBalanceView(APIView):
    permission_classes = [IsShopUser]

    def get(self, request, customer_id):
        c = _get_customer_or_404(request.shop_id, customer_id)
        txns = Transaction.objects.filter(shop_id=request.shop_id, customer_id=c.id)
        total_credit = txns.filter(effect=1).aggregate(s=Coalesce(Sum("amount"), Decimal("0.00")))["s"]
        total_paid = txns.filter(effect=-1).aggregate(s=Coalesce(Sum("amount"), Decimal("0.00")))["s"]
        return Response(
            {
                "customer_id": str(c.id),
                "total_credit": f"{total_credit:.2f}",
                "total_paid": f"{total_paid:.2f}",
                "remaining": f"{c.current_balance:.2f}",
                "as_of": timezone.now().isoformat(),
            }
        )


class CustomerLedgerView(APIView):
    permission_classes = [IsShopUser]

    def get(self, request, customer_id):
        win_param = request.query_params.get("window_months")
        win_months = None
        if win_param is not None:
            try:
                win_months = int(win_param)
                if not 1 <= win_months <= 12:
                    raise ValueError
            except ValueError:
                raise AppError("VALIDATION_ERROR", "window_months must be between 1 and 12.", status_code=400)
        data = get_customer_ledger_view(request.shop, customer_id, window_months=win_months)
        return Response(data)


class CustomerLedgerOlderView(APIView):
    permission_classes = [IsShopUser]

    def get(self, request, customer_id):
        cursor_raw = request.query_params.get("cursor")
        cursor = int(cursor_raw) if cursor_raw else None
        limit = min(100, max(1, int(request.query_params.get("limit", 50))))
        return Response(get_older_ledger_entries(request.shop, customer_id, cursor_entry_no=cursor, limit=limit))


class CustomerStatementView(APIView):
    permission_classes = [IsShopUser]

    def get(self, request, customer_id):
        c = _get_customer_or_404(request.shop_id, customer_id)
        tz = get_shop_tz(request.shop)
        today = get_shop_today(request.shop)

        from_str = request.query_params.get("from")
        to_str = request.query_params.get("to")
        from_d = parse_date(from_str) if from_str else (today - timedelta(days=365))
        to_d = parse_date(to_str) if to_str else today
        if not from_d or not to_d or from_d > to_d:
            raise AppError("VALIDATION_ERROR", "Invalid from/to dates.", status_code=400)

        start_dt = datetime.combine(from_d, time.min, tzinfo=tz).astimezone(dt_tz.utc)
        end_dt = datetime.combine(to_d + timedelta(days=1), time.min, tzinfo=tz).astimezone(dt_tz.utc)

        prior = Transaction.objects.filter(shop_id=request.shop_id, customer_id=c.id, txn_at__lt=start_dt)
        opening = (
            prior.filter(effect=1).aggregate(s=Coalesce(Sum("amount"), Decimal("0.00")))["s"]
            - prior.filter(effect=-1).aggregate(s=Coalesce(Sum("amount"), Decimal("0.00")))["s"]
        ).quantize(Decimal("0.01"))

        txns = list(
            Transaction.objects.select_related("created_by")
            .filter(shop_id=request.shop_id, customer_id=c.id, txn_at__gte=start_dt, txn_at__lt=end_dt)
            .order_by("txn_at", "entry_no")
        )
        running = opening
        entries = []
        for t in txns:
            running = (running + Decimal(t.effect) * t.amount).quantize(Decimal("0.01"))
            entries.append(
                {
                    "entry_no": t.entry_no,
                    "txn_id": str(t.id),
                    "type": t.txn_type,
                    "effect": t.effect,
                    "amount": f"{t.amount:.2f}",
                    "running_balance": f"{running:.2f}",
                    "payment_mode": t.payment_mode,
                    "description": t.description,
                    "txn_at": t.txn_at.astimezone(tz).isoformat(),
                }
            )

        fmt = (request.query_params.get("format") or "json").lower()
        if fmt == "csv":
            csv_body = generate_customer_statement_csv(request.shop, c, entries)
            resp = HttpResponse(csv_body, content_type="text/csv; charset=utf-8")
            resp["Content-Disposition"] = f'attachment; filename="statement-{c.id}.csv"'
            return resp
        if fmt == "pdf":
            pdf_bytes = generate_customer_statement_pdf(request.shop, c, from_d, to_d, entries)
            resp = HttpResponse(pdf_bytes, content_type="application/pdf")
            resp["Content-Disposition"] = f'attachment; filename="statement-{c.id}.pdf"'
            return resp
        return Response(
            {
                "customer": _serialize_customer_summary(c),
                "from": from_d.isoformat(),
                "to": to_d.isoformat(),
                "opening_balance": f"{opening:.2f}",
                "closing_balance": f"{running:.2f}",
                "entries": entries,
            }
        )


class CustomerCreditCreateView(APIView):
    permission_classes = [IsShopUser]

    def post(self, request, customer_id):
        _reject_mongo_operators(request.data)
        idem_key = request.headers.get("Idempotency-Key") or ""
        res = record_credit(
            shop=request.shop,
            user=request.user,
            user_role=request.user_role,
            customer_id=customer_id,
            idempotency_key=idem_key,
            data=request.data,
            request=request,
        )
        code = status.HTTP_200_OK if res.get("idempotent_replay") else status.HTTP_201_CREATED
        return Response(res, status=code)


class CustomerPaymentCreateView(APIView):
    permission_classes = [IsShopUser]

    def post(self, request, customer_id):
        _reject_mongo_operators(request.data)
        idem_key = request.headers.get("Idempotency-Key") or ""
        res = record_payment(
            shop=request.shop,
            user=request.user,
            user_role=request.user_role,
            customer_id=customer_id,
            idempotency_key=idem_key,
            data=request.data,
            request=request,
        )
        code = status.HTTP_200_OK if res.get("idempotent_replay") else status.HTTP_201_CREATED
        return Response(res, status=code)


class CustomerAdjustmentCreateView(APIView):
    permission_classes = [IsShopOwner]

    def post(self, request, customer_id):
        _reject_mongo_operators(request.data)
        idem_key = request.headers.get("Idempotency-Key") or ""
        res = record_adjustment(
            shop=request.shop,
            user=request.user,
            user_role=request.user_role,
            customer_id=customer_id,
            idempotency_key=idem_key,
            data=request.data,
            request=request,
        )
        code = status.HTTP_200_OK if res.get("idempotent_replay") else status.HTTP_201_CREATED
        return Response(res, status=code)


class TransactionReverseView(APIView):
    permission_classes = [IsShopOwner]

    def post(self, request, txn_id):
        _reject_mongo_operators(request.data)
        idem_key = request.headers.get("Idempotency-Key") or ""
        res = reverse_transaction(
            shop=request.shop,
            user=request.user,
            user_role=request.user_role,
            transaction_id=txn_id,
            idempotency_key=idem_key,
            reason=request.data.get("reason", ""),
            request=request,
        )
        code = status.HTTP_200_OK if res.get("idempotent_replay") else status.HTTP_201_CREATED
        return Response(res, status=code)


class TransactionListView(APIView):
    permission_classes = [IsShopUser]

    def get(self, request):
        for v in request.query_params.values():
            _reject_mongo_operators(v)
        qs = Transaction.objects.select_related("customer", "created_by").filter(shop_id=request.shop_id)
        if request.query_params.get("type"):
            qs = qs.filter(txn_type=request.query_params["type"].upper())
        if request.query_params.get("customer_id"):
            qs = qs.filter(customer_id=request.query_params["customer_id"])
        if request.query_params.get("mode"):
            qs = qs.filter(payment_mode=request.query_params["mode"].upper())
        if request.query_params.get("created_by"):
            qs = qs.filter(created_by_id=request.query_params["created_by"])

        tz = get_shop_tz(request.shop)
        if request.query_params.get("from"):
            d = parse_date(request.query_params["from"])
            if d:
                qs = qs.filter(txn_at__gte=datetime.combine(d, time.min, tzinfo=tz).astimezone(dt_tz.utc))
        if request.query_params.get("to"):
            d = parse_date(request.query_params["to"])
            if d:
                qs = qs.filter(
                    txn_at__lt=datetime.combine(d + timedelta(days=1), time.min, tzinfo=tz).astimezone(dt_tz.utc)
                )

        limit = min(100, max(1, int(request.query_params.get("limit", 50))))
        rows = list(qs.order_by("-txn_at", "-entry_no")[:limit])
        results = []
        for t in rows:
            item = serialize_transaction(t)
            item["customer_name"] = t.customer.name
            results.append(item)
        return Response({"results": results, "count": len(results)})


class TransactionDetailView(APIView):
    permission_classes = [IsShopUser]

    def get(self, request, txn_id):
        txn = (
            Transaction.objects.select_related("customer", "created_by")
            .filter(shop_id=request.shop_id, id=txn_id)
            .first()
        )
        if not txn:
            raise ResourceNotFoundError("NOT_FOUND", "Transaction not found.")
        data = serialize_transaction(txn)
        data["customer_name"] = txn.customer.name
        return Response(data)


class TransactionReceiptView(APIView):
    permission_classes = [IsShopUser]

    def get(self, request, txn_id):
        txn = (
            Transaction.objects.select_related("customer", "created_by")
            .filter(shop_id=request.shop_id, id=txn_id)
            .first()
        )
        if not txn:
            raise ResourceNotFoundError("NOT_FOUND", "Transaction not found.")
        fmt = (request.query_params.get("format") or "pdf").lower()
        if fmt == "json":
            data = serialize_transaction(txn)
            data["shop_name"] = request.shop.name
            data["customer_name"] = txn.customer.name
            return Response(data)
        pdf_bytes = generate_transaction_receipt_pdf(request.shop, txn)
        resp = HttpResponse(pdf_bytes, content_type="application/pdf")
        resp["Content-Disposition"] = f'attachment; filename="receipt-{txn.entry_no}.pdf"'
        return resp


class VoiceCommandParseView(APIView):
    permission_classes = [IsShopUser]

    def post(self, request):
        _reject_mongo_operators(request.data)
        transcript = request.data.get("transcript", "")
        if not isinstance(transcript, str) or len(transcript) > 400:
            raise AppError("VALIDATION_ERROR", "transcript must be a string up to 400 chars.", status_code=400)
        return Response(parse_voice_command(request.shop, transcript))


class DashboardReportView(APIView):
    permission_classes = [IsShopUser]

    def get(self, request):
        return Response(get_dashboard_metrics(request.shop))


class DailyReportView(APIView):
    permission_classes = [IsShopUser]

    def get(self, request):
        date_str = request.query_params.get("date")
        target = parse_date(date_str) if date_str else None
        if date_str and not target:
            raise AppError("VALIDATION_ERROR", "Invalid date parameter (YYYY-MM-DD).", status_code=400)
        return Response(get_daily_report(request.shop, target_date=target))


class OutstandingReportView(APIView):
    permission_classes = [IsShopUser]

    def get(self, request):
        min_bal = Decimal("0.00")
        if request.query_params.get("min_balance"):
            min_bal = parse_money(request.query_params["min_balance"], "min_balance")
        qs = Customer.objects.filter(
            shop_id=request.shop_id,
            deleted_at__isnull=True,
            is_active=True,
            current_balance__gt=min_bal,
        ).order_by("-current_balance", "name")
        total = qs.aggregate(s=Coalesce(Sum("current_balance"), Decimal("0.00")))["s"]
        rows = [
            {
                "customer_id": str(c.id),
                "name": c.name,
                "phone": c.phone,
                "current_balance": f"{c.current_balance:.2f}",
                "last_payment_at": c.last_payment_at.isoformat() if c.last_payment_at else None,
            }
            for c in qs[:200]
        ]
        return Response({"total_outstanding": f"{total:.2f}", "count": len(rows), "results": rows})


class LongOverdueReportView(APIView):
    permission_classes = [IsShopOwner]

    def get(self, request):
        min_amt = Decimal("0.00")
        if request.query_params.get("min_amount"):
            min_amt = parse_money(request.query_params["min_amount"], "min_amount")
        return Response(get_long_overdue_customers(request.shop, min_amount=min_amt))


class AgeingReportView(APIView):
    permission_classes = [IsShopOwner]

    def get(self, request):
        return Response({"results": get_ageing_report(request.shop)})


class CollectionsReportView(APIView):
    permission_classes = [IsShopOwner]

    def get(self, request):
        from_d = parse_date(request.query_params["from"]) if request.query_params.get("from") else None
        to_d = parse_date(request.query_params["to"]) if request.query_params.get("to") else None
        group_by = request.query_params.get("group_by", "day")
        if group_by not in ("day", "month"):
            raise AppError("VALIDATION_ERROR", "group_by must be day or month.", status_code=400)
        return Response(get_collections_report(request.shop, from_date=from_d, to_date=to_d, group_by=group_by))


class TopDebtorsReportView(APIView):
    permission_classes = [IsShopUser]

    def get(self, request):
        limit = min(50, max(1, int(request.query_params.get("limit", 10))))
        qs = Customer.objects.filter(
            shop_id=request.shop_id,
            deleted_at__isnull=True,
            is_active=True,
            current_balance__gt=Decimal("0.00"),
        ).order_by("-current_balance")[:limit]
        return Response(
            {
                "results": [
                    {
                        "customer_id": str(c.id),
                        "name": c.name,
                        "phone": c.phone,
                        "current_balance": f"{c.current_balance:.2f}",
                    }
                    for c in qs
                ]
            }
        )


class ExportsCreateView(APIView):
    permission_classes = [IsShopOwner]

    def post(self, request):
        _reject_mongo_operators(request.data)
        if not check_rate_limit("export_shop", str(request.shop_id), limit=5, window_seconds=3600):
            raise RateLimitError("RATE_LIMITED", "Export limit reached (max 5 per hour).")
        report_type = (request.data.get("report") or "outstanding").lower()
        fmt = (request.data.get("format") or "xlsx").lower()
        if report_type not in ("outstanding", "long_overdue", "ageing", "transactions"):
            raise AppError("VALIDATION_ERROR", "Unsupported report type.", status_code=400)
        if fmt not in ("csv", "xlsx"):
            raise AppError("VALIDATION_ERROR", "format must be csv or xlsx.", status_code=400)

        job = ExportJob.objects.create(
            shop=request.shop,
            created_by=request.user,
            report_type=report_type,
            export_format=fmt,
            filters=request.data.get("filters") or {},
        )
        run_export_job(job)
        signed = signing.dumps({"export_id": str(job.id), "shop_id": str(request.shop_id)}, salt="angadi-export")
        return Response(
            {
                "export_id": str(job.id),
                "status": job.status,
                "url": f"/api/v1/reports/exports/{job.id}/download?token={signed}",
            },
            status=status.HTTP_202_ACCEPTED,
        )


class ExportDetailView(APIView):
    permission_classes = [IsShopOwner]

    def get(self, request, export_id):
        job = ExportJob.objects.filter(shop_id=request.shop_id, id=export_id).first()
        if not job:
            raise ResourceNotFoundError("NOT_FOUND", "Export not found.")
        signed = signing.dumps({"export_id": str(job.id), "shop_id": str(request.shop_id)}, salt="angadi-export")
        return Response(
            {
                "export_id": str(job.id),
                "status": job.status,
                "report": job.report_type,
                "format": job.export_format,
                "url": f"/api/v1/reports/exports/{job.id}/download?token={signed}" if job.status == "READY" else None,
                "expires_at": job.expires_at.isoformat() if job.expires_at else None,
            }
        )


class ExportDownloadView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request, export_id):
        token = request.query_params.get("token") or ""
        try:
            payload = signing.loads(token, salt="angadi-export", max_age=600)
        except signing.BadSignature:
            raise AppError("INVALID_TOKEN", "Signed export URL is invalid or expired.", status_code=403)
        if payload.get("export_id") != str(export_id):
            raise AppError("INVALID_TOKEN", "Export mismatch.", status_code=403)

        job = ExportJob.all_tenants.filter(
            id=export_id, shop_id=payload.get("shop_id"), status=ExportJob.Status.READY
        ).first()
        if not job or not job.file_path or not Path(job.file_path).is_file():
            raise ResourceNotFoundError("NOT_FOUND", "Export file unavailable.")

        ctype = (
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            if job.export_format == "xlsx"
            else "text/csv; charset=utf-8"
        )
        return FileResponse(open(job.file_path, "rb"), as_attachment=True, filename=job.file_name, content_type=ctype)


class CustomerReminderView(APIView):
    permission_classes = [IsShopOwner]

    def post(self, request, customer_id):
        _reject_mongo_operators(request.data)
        c = _get_customer_or_404(request.shop_id, customer_id)
        channel = (request.data.get("channel") or "WHATSAPP").upper()
        if channel not in ("SMS", "WHATSAPP"):
            raise AppError("VALIDATION_ERROR", "channel must be SMS or WHATSAPP.", status_code=400)
        message = (request.data.get("message") or "").strip() or (
            f"Namaste {c.name}, gentle reminder from {request.shop.name}: "
            f"your pending ledger balance is Rs {c.current_balance:,.2f}. Thank you!"
        )
        rec = _send_and_log_reminder(request.shop, c, channel, message, request.user)
        return Response(
            {
                "reminder_id": str(rec.id),
                "customer_id": str(c.id),
                "channel": channel,
                "message": message,
                "status": rec.status,
            },
            status=status.HTTP_202_ACCEPTED,
        )


class BulkRemindersView(APIView):
    permission_classes = [IsShopOwner]

    def post(self, request):
        _reject_mongo_operators(request.data)
        channel = (request.data.get("channel") or "WHATSAPP").upper()
        if channel not in ("SMS", "WHATSAPP"):
            raise AppError("VALIDATION_ERROR", "channel must be SMS or WHATSAPP.", status_code=400)
        min_balance = Decimal("0.00")
        if request.data.get("min_balance"):
            min_balance = parse_money(request.data["min_balance"], "min_balance")
        unpaid_only = bool(request.data.get("unpaid_in_window", False))

        if unpaid_only:
            lo = get_long_overdue_customers(request.shop, min_amount=min_balance)
            cust_ids = [r["customer_id"] for r in lo["results"]]
            targets = list(Customer.objects.filter(shop_id=request.shop_id, id__in=cust_ids))
        else:
            targets = list(
                Customer.objects.filter(
                    shop_id=request.shop_id,
                    deleted_at__isnull=True,
                    is_active=True,
                    current_balance__gt=min_balance,
                )[:200]
            )

        sent = 0
        for c in targets:
            msg = (
                f"Namaste {c.name}, reminder from {request.shop.name}: "
                f"your pending ledger balance is Rs {c.current_balance:,.2f}. Thank you!"
            )
            _send_and_log_reminder(request.shop, c, channel, msg, request.user)
            sent += 1
        return Response({"recipients_count": sent, "channel": channel}, status=status.HTTP_202_ACCEPTED)


class RemindersListView(APIView):
    permission_classes = [IsShopOwner]

    def get(self, request):
        qs = ReminderLog.objects.select_related("customer").filter(shop_id=request.shop_id).order_by("-created_at")
        if request.query_params.get("customer_id"):
            qs = qs.filter(customer_id=request.query_params["customer_id"])
        if request.query_params.get("status"):
            qs = qs.filter(status=request.query_params["status"].upper())
        rows = [
            {
                "id": str(r.id),
                "customer_id": str(r.customer_id),
                "customer_name": r.customer.name,
                "channel": r.channel,
                "message": r.message,
                "status": r.status,
                "created_at": r.created_at.isoformat(),
            }
            for r in qs[:100]
        ]
        return Response({"results": rows, "count": len(rows)})


class AuditLogsView(APIView):
    permission_classes = [IsShopOwner]

    def get(self, request):
        mongo_db = get_mongo_db()
        if mongo_db is not None:
            try:
                docs = list(
                    mongo_db.audit_logs.find({"shop_id": str(request.shop_id)}, {"_id": 0})
                    .sort("ts", -1)
                    .limit(100)
                )
                for d in docs:
                    if hasattr(d.get("ts"), "isoformat"):
                        d["ts"] = d["ts"].isoformat()
                return Response({"results": docs})
            except Exception:
                invalidate_mongo()

        outbox_rows = list(
            AuditOutbox.objects.filter(shop_id=request.shop_id).order_by("-created_at")[:100]
        )
        return Response(
            {
                "results": [r.payload for r in outbox_rows],
                "note": "Showing SQL audit fallback outbox while MongoDB is disconnected.",
            }
        )


class PlatformSyncRunView(APIView):
    permission_classes = [IsPlatformAdmin]

    def post(self, request):
        shop_id = request.data.get("shop_id")
        run = run_nightly_sync(trigger=LedgerSyncRun.Trigger.MANUAL, target_shop_id=shop_id)
        return Response(
            {
                "run_id": str(run.id),
                "status": run.status,
                "shops_processed": run.shops_processed,
                "customers_rebuilt": run.customers_rebuilt,
                "mismatches": run.mismatches,
                "errors": run.errors,
            },
            status=status.HTTP_202_ACCEPTED,
        )


class PlatformSyncRunsListView(APIView):
    permission_classes = [IsPlatformAdmin]

    def get(self, request):
        runs = LedgerSyncRun.objects.order_by("-started_at")[:50]
        return Response(
            {
                "results": [
                    {
                        "id": str(r.id),
                        "run_date": r.run_date.isoformat(),
                        "trigger": r.trigger,
                        "status": r.status,
                        "shops_processed": r.shops_processed,
                        "customers_rebuilt": r.customers_rebuilt,
                        "mismatches": r.mismatches,
                        "errors": r.errors,
                        "started_at": r.started_at.isoformat(),
                        "finished_at": r.finished_at.isoformat() if r.finished_at else None,
                    }
                    for r in runs
                ]
            }
        )
