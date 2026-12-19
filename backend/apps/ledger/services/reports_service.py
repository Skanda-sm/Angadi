import csv
import io
import json
from datetime import datetime, time, timedelta
from datetime import timezone as dt_tz
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.db.models import Count, Sum
from django.db.models.functions import Coalesce
from django.utils import timezone
from openpyxl import Workbook
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from apps.core.clients import cache_get, cache_set, get_mongo_db, invalidate_mongo
from apps.ledger.models import Customer, ExportJob, Transaction
from apps.ledger.window import compute_ledger_window, get_shop_today, get_shop_tz


def get_dashboard_metrics(shop) -> dict:
    cache_key = f"shop:{shop.id}:dash"
    cached = cache_get(cache_key)
    if cached:
        return json.loads(cached)

    tz = get_shop_tz(shop)
    today_local = get_shop_today(shop)
    start_today = datetime.combine(today_local, time.min, tzinfo=tz).astimezone(dt_tz.utc)
    end_today = datetime.combine(today_local + timedelta(days=1), time.min, tzinfo=tz).astimezone(dt_tz.utc)

    cust_qs = Customer.objects.filter(shop_id=shop.id, deleted_at__isnull=True, is_active=True)
    totals = cust_qs.aggregate(
        total_outstanding=Coalesce(Sum("current_balance"), Decimal("0.00")),
        total_customers=Count("id"),
    )
    customers_with_dues = cust_qs.filter(current_balance__gt=Decimal("0.00")).count()

    today_txns = Transaction.objects.filter(shop_id=shop.id, txn_at__gte=start_today, txn_at__lt=end_today)
    today_credit = today_txns.filter(effect=1).aggregate(s=Coalesce(Sum("amount"), Decimal("0.00")))["s"]
    today_collected = today_txns.filter(effect=-1).aggregate(s=Coalesce(Sum("amount"), Decimal("0.00")))["s"]

    week_trend = []
    for offset in range(6, -1, -1):
        d = today_local - timedelta(days=offset)
        s_dt = datetime.combine(d, time.min, tzinfo=tz).astimezone(dt_tz.utc)
        e_dt = datetime.combine(d + timedelta(days=1), time.min, tzinfo=tz).astimezone(dt_tz.utc)
        d_txns = Transaction.objects.filter(shop_id=shop.id, txn_at__gte=s_dt, txn_at__lt=e_dt)
        d_cr = d_txns.filter(effect=1).aggregate(s=Coalesce(Sum("amount"), Decimal("0.00")))["s"]
        d_pay = d_txns.filter(effect=-1).aggregate(s=Coalesce(Sum("amount"), Decimal("0.00")))["s"]
        week_trend.append({"date": d.isoformat(), "credit": f"{d_cr:.2f}", "collected": f"{d_pay:.2f}"})

    long_overdue = get_long_overdue_customers(shop)

    data = {
        "total_outstanding": f"{totals['total_outstanding']:.2f}",
        "total_customers": totals["total_customers"],
        "customers_with_dues": customers_with_dues,
        "today_credit": f"{today_credit:.2f}",
        "today_collected": f"{today_collected:.2f}",
        "week_trend": week_trend,
        "long_overdue_count": len(long_overdue["results"]),
    }
    cache_set(cache_key, json.dumps(data), ttl_seconds=60)
    return data


def get_daily_report(shop, target_date=None) -> dict:
    tz = get_shop_tz(shop)
    d = target_date or get_shop_today(shop)
    s_dt = datetime.combine(d, time.min, tzinfo=tz).astimezone(dt_tz.utc)
    e_dt = datetime.combine(d + timedelta(days=1), time.min, tzinfo=tz).astimezone(dt_tz.utc)

    txns = Transaction.objects.filter(shop_id=shop.id, txn_at__gte=s_dt, txn_at__lt=e_dt)
    credit_given = txns.filter(effect=1).aggregate(s=Coalesce(Sum("amount"), Decimal("0.00")))["s"]
    collected = txns.filter(effect=-1).aggregate(s=Coalesce(Sum("amount"), Decimal("0.00")))["s"]

    by_mode = {}
    for row in (
        txns.filter(txn_type=Transaction.TxnType.PAYMENT)
        .values("payment_mode")
        .annotate(total=Coalesce(Sum("amount"), Decimal("0.00")))
    ):
        by_mode[row["payment_mode"] or "OTHER"] = f"{row['total']:.2f}"

    new_customers = Customer.objects.filter(shop_id=shop.id, created_at__gte=s_dt, created_at__lt=e_dt).count()
    return {
        "date": d.isoformat(),
        "credit_given": f"{credit_given:.2f}",
        "collected": f"{collected:.2f}",
        "by_mode": by_mode,
        "count": txns.count(),
        "new_customers": new_customers,
    }


def get_collections_report(shop, from_date=None, to_date=None, group_by="day") -> dict:
    tz = get_shop_tz(shop)
    today = get_shop_today(shop)
    end_d = to_date or today
    start_d = from_date or (end_d - timedelta(days=29))

    s_dt = datetime.combine(start_d, time.min, tzinfo=tz).astimezone(dt_tz.utc)
    e_dt = datetime.combine(end_d + timedelta(days=1), time.min, tzinfo=tz).astimezone(dt_tz.utc)

    txns = Transaction.objects.filter(shop_id=shop.id, txn_at__gte=s_dt, txn_at__lt=e_dt).order_by("txn_at")
    buckets = {}
    for t in txns:
        local_d = t.txn_at.astimezone(tz).date()
        key = local_d.strftime("%Y-%m") if group_by == "month" else local_d.isoformat()
        if key not in buckets:
            buckets[key] = {"period": key, "credit": Decimal("0.00"), "collected": Decimal("0.00"), "count": 0}
        if t.effect == 1:
            buckets[key]["credit"] += t.amount
        else:
            buckets[key]["collected"] += t.amount
        buckets[key]["count"] += 1

    series = [
        {
            "period": k,
            "credit": f"{v['credit']:.2f}",
            "collected": f"{v['collected']:.2f}",
            "count": v["count"],
        }
        for k, v in sorted(buckets.items())
    ]
    return {"from": start_d.isoformat(), "to": end_d.isoformat(), "group_by": group_by, "series": series}


def get_long_overdue_customers(shop, min_amount: Decimal = Decimal("0.00")) -> dict:
    months, today_local, from_date, window_from_dt = compute_ledger_window(shop)
    tz = get_shop_tz(shop)

    mongo_db = get_mongo_db()
    if mongo_db is not None:
        try:
            docs = list(
                mongo_db.customer_ledger_view.find(
                    {
                        "shop_id": str(shop.id),
                        "window.from_date": from_date.isoformat(),
                        "unpaid_in_window": True,
                    }
                ).sort("carried_forward.amount", -1)
            )
            if docs:
                cust_map = {
                    str(c.id): c
                    for c in Customer.objects.filter(
                        shop_id=shop.id,
                        id__in=[d["customer_id"] for d in docs],
                        deleted_at__isnull=True,
                        is_active=True,
                    )
                }
                results = []
                for d in docs:
                    c = cust_map.get(d["customer_id"])
                    if not c:
                        continue
                    prev_bal = Decimal(str(d["carried_forward"]["amount"].to_decimal())).quantize(Decimal("0.01"))
                    if prev_bal <= min_amount:
                        continue
                    days_since = (
                        (today_local - c.last_payment_at.astimezone(tz).date()).days
                        if c.last_payment_at
                        else None
                    )
                    results.append(
                        {
                            "customer_id": str(c.id),
                            "name": c.name,
                            "phone": c.phone,
                            "previous_balance": f"{prev_bal:.2f}",
                            "current_balance": f"{c.current_balance:.2f}",
                            "last_payment_at": c.last_payment_at.isoformat() if c.last_payment_at else None,
                            "days_since_last_payment": days_since,
                        }
                    )
                return {
                    "as_of": "last midnight (MongoDB snapshot)",
                    "window_months": months,
                    "results": results,
                }
        except Exception:
            invalidate_mongo()

    candidates = Customer.objects.filter(
        shop_id=shop.id, deleted_at__isnull=True, is_active=True, current_balance__gt=Decimal("0.00")
    )
    results = []
    for c in candidates:
        older_qs = Transaction.objects.filter(shop_id=shop.id, customer_id=c.id, txn_at__lt=window_from_dt)
        pos = older_qs.filter(effect=1).aggregate(s=Coalesce(Sum("amount"), Decimal("0.00")))["s"]
        neg = older_qs.filter(effect=-1).aggregate(s=Coalesce(Sum("amount"), Decimal("0.00")))["s"]
        prev_bal = (pos - neg).quantize(Decimal("0.01"))
        if prev_bal <= Decimal("0.00") or prev_bal <= min_amount:
            continue
        has_window_payment = Transaction.objects.filter(
            shop_id=shop.id,
            customer_id=c.id,
            txn_at__gte=window_from_dt,
            txn_type=Transaction.TxnType.PAYMENT,
        ).exists()
        if not has_window_payment:
            days_since = (
                (today_local - c.last_payment_at.astimezone(tz).date()).days
                if c.last_payment_at
                else None
            )
            results.append(
                {
                    "customer_id": str(c.id),
                    "name": c.name,
                    "phone": c.phone,
                    "previous_balance": f"{prev_bal:.2f}",
                    "current_balance": f"{c.current_balance:.2f}",
                    "last_payment_at": c.last_payment_at.isoformat() if c.last_payment_at else None,
                    "days_since_last_payment": days_since,
                }
            )
    results.sort(key=lambda r: Decimal(r["previous_balance"]), reverse=True)
    return {"as_of": "live SQL", "window_months": months, "results": results}


def get_ageing_report(shop) -> list[dict]:
    today = get_shop_today(shop)
    tz = get_shop_tz(shop)
    customers = Customer.objects.filter(
        shop_id=shop.id, deleted_at__isnull=True, is_active=True, current_balance__gt=Decimal("0.00")
    ).order_by("-current_balance")

    rows = []
    for c in customers:
        txns = list(
            Transaction.objects.filter(shop_id=shop.id, customer_id=c.id).order_by("txn_at", "entry_no")
        )
        open_credits = []
        for t in txns:
            if t.effect == 1:
                open_credits.append([t.txn_at.astimezone(tz).date(), t.amount])
            else:
                pay_rem = t.amount
                while pay_rem > Decimal("0.00") and open_credits:
                    head_date, head_amt = open_credits[0]
                    if head_amt <= pay_rem:
                        pay_rem -= head_amt
                        open_credits.pop(0)
                    else:
                        open_credits[0][1] = (head_amt - pay_rem).quantize(Decimal("0.01"))
                        pay_rem = Decimal("0.00")

        b0_30 = Decimal("0.00")
        b31_60 = Decimal("0.00")
        b61_90 = Decimal("0.00")
        b90_plus = Decimal("0.00")
        for c_date, amt in open_credits:
            age = (today - c_date).days
            if age <= 30:
                b0_30 += amt
            elif age <= 60:
                b31_60 += amt
            elif age <= 90:
                b61_90 += amt
            else:
                b90_plus += amt

        rows.append(
            {
                "customer_id": str(c.id),
                "name": c.name,
                "phone": c.phone,
                "current_balance": f"{c.current_balance:.2f}",
                "b0_30": f"{b0_30:.2f}",
                "b31_60": f"{b31_60:.2f}",
                "b61_90": f"{b61_90:.2f}",
                "b90_plus": f"{b90_plus:.2f}",
            }
        )
    return rows


def generate_customer_statement_csv(shop, customer, entries) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["Shop", shop.name])
    writer.writerow(["Customer", customer.name, customer.phone or ""])
    writer.writerow(["Current Balance (INR)", f"{customer.current_balance:.2f}"])
    writer.writerow([])
    writer.writerow(["Entry #", "Date/Time", "Type", "Credit (INR)", "Payment (INR)", "Balance (INR)", "Mode", "Note"])
    for e in entries:
        credit_col = e["amount"] if e["effect"] == 1 else ""
        pay_col = e["amount"] if e["effect"] == -1 else ""
        writer.writerow(
            [
                e["entry_no"],
                e["txn_at"],
                e["type"],
                credit_col,
                pay_col,
                e["running_balance"],
                e.get("payment_mode") or "",
                e.get("description") or "",
            ]
        )
    return buf.getvalue()


def generate_customer_statement_pdf(shop, customer, from_date, to_date, entries) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    width, height = A4
    y = height - 48

    c.setFont("Helvetica-Bold", 15)
    c.drawString(40, y, f"{shop.name[:60]} - Customer Statement")
    y -= 20
    c.setFont("Helvetica", 10)
    c.drawString(40, y, f"Customer: {customer.name[:60]}   Phone: {customer.phone or '-'}")
    y -= 15
    c.drawString(
        40,
        y,
        f"Period: {from_date.isoformat()} to {to_date.isoformat()}   Current Balance: INR {customer.current_balance:.2f}",
    )
    y -= 22

    c.setFont("Helvetica-Bold", 9)
    c.drawString(40, y, "#")
    c.drawString(65, y, "Date")
    c.drawString(175, y, "Type")
    c.drawString(245, y, "Amount (INR)")
    c.drawString(330, y, "Balance (INR)")
    c.drawString(420, y, "Note")
    y -= 10
    c.line(40, y, width - 40, y)
    y -= 14

    c.setFont("Helvetica", 9)
    for e in entries:
        if y < 56:
            c.showPage()
            y = height - 48
            c.setFont("Helvetica", 9)
        sign = "+" if e["effect"] == 1 else "-"
        c.drawString(40, y, str(e["entry_no"]))
        c.drawString(65, y, str(e["txn_at"])[:16].replace("T", " "))
        c.drawString(175, y, e["type"])
        c.drawString(245, y, f"{sign}{e['amount']}")
        c.drawString(330, y, str(e["running_balance"]))
        c.drawString(420, y, str(e.get("description") or "")[:28])
        y -= 14

    c.save()
    return buf.getvalue()


def generate_transaction_receipt_pdf(shop, txn: Transaction) -> bytes:
    tz = get_shop_tz(shop)
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    y = A4[1] - 56

    c.setFont("Helvetica-Bold", 16)
    c.drawString(48, y, shop.name[:60])
    y -= 20
    c.setFont("Helvetica", 10)
    c.drawString(48, y, f"Transaction Receipt   |   Entry #{txn.entry_no}   |   ID: {str(txn.id)[:8]}")
    y -= 16
    c.line(48, y, 540, y)
    y -= 24

    rows = [
        ("Customer", f"{txn.customer.name} ({txn.customer.phone or 'No phone'})"),
        ("Date / Time", txn.txn_at.astimezone(tz).strftime("%d %b %Y, %I:%M %p")),
        ("Type", txn.txn_type),
        ("Amount", f"INR {txn.amount:.2f}"),
        ("Balance Before", f"INR {txn.balance_before:.2f}"),
        ("Balance After", f"INR {txn.balance_after:.2f}"),
    ]
    if txn.payment_mode:
        rows.append(("Payment Mode", txn.payment_mode))
    if txn.bill_no:
        rows.append(("Bill No", txn.bill_no))
    if txn.reference_no:
        rows.append(("Reference No", txn.reference_no))
    if txn.description:
        rows.append(("Note", txn.description[:80]))
    if txn.created_by_id:
        rows.append(("Recorded By", txn.created_by.full_name))

    for label, val in rows:
        c.setFont("Helvetica-Bold", 10)
        c.drawString(48, y, f"{label}:")
        c.setFont("Helvetica", 10)
        c.drawString(170, y, str(val))
        y -= 18

    c.save()
    return buf.getvalue()


def run_export_job(export_job: ExportJob) -> ExportJob:
    shop = export_job.shop
    report = export_job.report_type
    fmt = export_job.export_format

    headers = []
    rows = []
    if report == "outstanding":
        headers = ["Customer Name", "Phone", "Balance (INR)", "Last Payment"]
        for c in Customer.objects.filter(
            shop_id=shop.id, deleted_at__isnull=True, is_active=True, current_balance__gt=Decimal("0.00")
        ).order_by("-current_balance"):
            rows.append([c.name, c.phone or "", f"{c.current_balance:.2f}", c.last_payment_at.isoformat() if c.last_payment_at else ""])
    elif report == "long_overdue":
        headers = ["Customer Name", "Phone", "Previous Balance (INR)", "Current Balance (INR)", "Last Payment"]
        data = get_long_overdue_customers(shop)
        for r in data["results"]:
            rows.append([r["name"], r["phone"] or "", r["previous_balance"], r["current_balance"], r["last_payment_at"] or ""])
    elif report == "ageing":
        headers = ["Customer Name", "Phone", "Total (INR)", "0-30d", "31-60d", "61-90d", "90+d"]
        for r in get_ageing_report(shop):
            rows.append([r["name"], r["phone"] or "", r["current_balance"], r["b0_30"], r["b31_60"], r["b61_90"], r["b90_plus"]])
    elif report == "transactions":
        headers = ["Entry #", "Customer", "Type", "Amount (INR)", "Balance After (INR)", "Mode", "Date/Time", "Note"]
        for t in Transaction.objects.select_related("customer").filter(shop_id=shop.id).order_by("-txn_at")[:5000]:
            rows.append([t.entry_no, t.customer.name, t.txn_type, f"{t.amount:.2f}", f"{t.balance_after:.2f}", t.payment_mode or "", t.txn_at.isoformat(), t.description])
    else:
        export_job.status = ExportJob.Status.FAILED
        export_job.error_message = f"Unsupported report type: {report}"
        export_job.save()
        return export_job

    shop_dir = Path(settings.EXPORTS_DIR) / "shops" / str(shop.id)
    shop_dir.mkdir(parents=True, exist_ok=True)
    ext = "xlsx" if fmt == "xlsx" else "csv"
    file_name = f"angadi-{report}-{export_job.id}.{ext}"
    file_path = shop_dir / file_name

    if ext == "xlsx":
        wb = Workbook()
        ws = wb.active
        ws.title = report[:31]
        ws.append(headers)
        for r in rows:
            ws.append(r)
        wb.save(file_path)
    else:
        with open(file_path, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(headers)
            writer.writerows(rows)

    export_job.status = ExportJob.Status.READY
    export_job.file_name = file_name
    export_job.file_path = str(file_path)
    export_job.expires_at = timezone.now() + timedelta(days=7)
    export_job.save()
    return export_job


def cleanup_expired_exports() -> int:
    expired = list(ExportJob.all_tenants.filter(expires_at__lt=timezone.now()))
    count = 0
    for job in expired:
        if job.file_path:
            try:
                Path(job.file_path).unlink(missing_ok=True)
            except Exception:
                pass
        job.delete()
        count += 1
    return count
