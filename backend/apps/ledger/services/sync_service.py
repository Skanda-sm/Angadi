import logging
import random
import uuid
from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Count, Max, Min, Sum
from django.db.models.functions import Coalesce
from django.utils import timezone

from apps.accounts.models import Shop
from apps.core.clients import (
    cache_delete,
    cache_set,
    drain_audit_outbox,
    get_mongo_db,
    invalidate_mongo,
    raise_ops_alert,
)
from apps.core.tenant import shop_tenant_context
from apps.ledger.models import (
    Customer,
    DailyShopSummary,
    LedgerSyncQueue,
    LedgerSyncRun,
    Transaction,
)
from apps.ledger.services.read_service import compute_doc_checksum
from apps.ledger.window import compute_ledger_window, get_shop_today, get_shop_tz

logger = logging.getLogger(__name__)


def _d128(val: Decimal):
    from bson.decimal128 import Decimal128

    return Decimal128(f"{val.quantize(Decimal('0.01')):.2f}")


def build_customer_ledger_document(shop: Shop, customer: Customer, source_tag: str = "NIGHTLY", run_id: str = ""):
    months, today_local, from_date, window_from_dt = compute_ledger_window(shop)

    older_qs = Transaction.objects.filter(
        shop_id=shop.id, customer_id=customer.id, txn_at__lt=window_from_dt
    )
    older_credits = older_qs.filter(effect=1).aggregate(s=Coalesce(Sum("amount"), Decimal("0.00")))["s"]
    older_payments = older_qs.filter(effect=-1).aggregate(s=Coalesce(Sum("amount"), Decimal("0.00")))["s"]
    older_meta = older_qs.aggregate(cnt=Count("id"), oldest=Min("txn_at"), newest=Max("txn_at"))
    cf_amount = (older_credits - older_payments).quantize(Decimal("0.01"))

    window_txns = list(
        Transaction.objects.select_related("created_by")
        .filter(shop_id=shop.id, customer_id=customer.id, txn_at__gte=window_from_dt)
        .order_by("txn_at", "entry_no")[:1001]
    )
    if len(window_txns) > 1000:
        logger.info("Customer %s has >1000 window entries; skipping MongoDB snapshot", customer.id)
        return None, "TOO_MANY_ENTRIES"

    reversed_ids = set(
        str(x)
        for x in Transaction.objects.filter(
            shop_id=shop.id, customer_id=customer.id, reverses_txn_id__isnull=False
        ).values_list("reverses_txn_id", flat=True)
    )

    running = cf_amount
    win_credit = Decimal("0.00")
    win_payment = Decimal("0.00")
    entries_doc = []
    max_entry_no = int(older_qs.aggregate(m=Coalesce(Max("entry_no"), 0))["m"] or 0)

    for t in window_txns:
        running = (running + Decimal(t.effect) * t.amount).quantize(Decimal("0.01"))
        if t.effect == 1:
            win_credit += t.amount
        else:
            win_payment += t.amount
        if t.entry_no > max_entry_no:
            max_entry_no = t.entry_no
        entries_doc.append(
            {
                "entry_no": t.entry_no,
                "txn_id": str(t.id),
                "type": t.txn_type,
                "effect": t.effect,
                "amount": _d128(t.amount),
                "running_balance": _d128(running),
                "txn_at": t.txn_at,
                "recorded_at": t.created_at,
                "payment_mode": t.payment_mode,
                "reference_no": t.reference_no,
                "bill_no": t.bill_no,
                "description": t.description,
                "due_date": t.due_date.isoformat() if t.due_date else None,
                "recorded_by": t.created_by.full_name if t.created_by_id else "",
                "reversed": str(t.id) in reversed_ids,
                "reverses_txn_id": str(t.reverses_txn_id) if t.reverses_txn_id else None,
            }
        )

    if running != customer.current_balance:
        logger.error(
            "Sync verification mismatch for shop=%s customer=%s doc=%s sql=%s",
            shop.id,
            customer.id,
            running,
            customer.current_balance,
        )
        return None, "BALANCE_MISMATCH"

    unpaid_in_window = bool(
        cf_amount > Decimal("0.00")
        and not any(t.txn_type == Transaction.TxnType.PAYMENT for t in window_txns)
    )
    shop_tz = get_shop_tz(shop)
    days_since = (
        (today_local - customer.last_payment_at.astimezone(shop_tz).date()).days
        if customer.last_payment_at
        else None
    )

    doc = {
        "shop_id": str(shop.id),
        "customer_id": str(customer.id),
        "schema_version": 1,
        "window": {
            "months": months,
            "from_date": from_date.isoformat(),
            "built_for_date": today_local.isoformat(),
            "tz": shop.timezone,
        },
        "carried_forward": {
            "amount": _d128(cf_amount),
            "credit_total": _d128(older_credits),
            "payment_total": _d128(older_payments),
            "entries_count": int(older_meta["cnt"] or 0),
            "oldest_entry_at": older_meta["oldest"],
            "newest_entry_at": older_meta["newest"],
        },
        "entries": entries_doc,
        "window_totals": {
            "credit": _d128(win_credit),
            "payment": _d128(win_payment),
            "entries_count": len(entries_doc),
        },
        "closing_balance": _d128(running),
        "last_payment_at": customer.last_payment_at,
        "days_since_last_payment": days_since,
        "unpaid_in_window": unpaid_in_window,
        "sync": {
            "last_entry_no": max_entry_no,
            "synced_at": timezone.now(),
            "run_id": str(run_id),
            "source": source_tag,
            "checksum": compute_doc_checksum(str(customer.id), max_entry_no, running),
        },
    }
    return doc, "OK"


def rebuild_daily_shop_summary(shop: Shop, summary_date):
    from datetime import datetime, time
    from datetime import timezone as dt_tz

    tz = get_shop_tz(shop)
    start_dt = datetime.combine(summary_date, time.min, tzinfo=tz).astimezone(dt_tz.utc)
    end_dt = datetime.combine(summary_date + timedelta(days=1), time.min, tzinfo=tz).astimezone(dt_tz.utc)

    txns = Transaction.objects.filter(shop_id=shop.id, txn_at__gte=start_dt, txn_at__lt=end_dt)
    credit_given = txns.filter(effect=1).aggregate(s=Coalesce(Sum("amount"), Decimal("0.00")))["s"]
    collected = txns.filter(effect=-1).aggregate(s=Coalesce(Sum("amount"), Decimal("0.00")))["s"]
    txn_count = txns.count()
    new_customers = Customer.objects.filter(
        shop_id=shop.id, created_at__gte=start_dt, created_at__lt=end_dt
    ).count()
    closing_outstanding = Customer.objects.filter(
        shop_id=shop.id, deleted_at__isnull=True, is_active=True
    ).aggregate(s=Coalesce(Sum("current_balance"), Decimal("0.00")))["s"]

    DailyShopSummary.objects.update_or_create(
        shop_id=shop.id,
        summary_date=summary_date,
        defaults={
            "total_credit_given": credit_given,
            "total_collected": collected,
            "txn_count": txn_count,
            "new_customers": new_customers,
            "closing_outstanding": closing_outstanding,
        },
    )


def run_nightly_sync(trigger: str = LedgerSyncRun.Trigger.SCHEDULED, target_shop_id=None) -> LedgerSyncRun:
    from zoneinfo import ZoneInfo

    ist_today = timezone.now().astimezone(ZoneInfo("Asia/Kolkata")).date()
    if target_shop_id:
        target_shop = Shop.objects.filter(id=target_shop_id).first()
        run_local_date = get_shop_today(target_shop) if target_shop else ist_today
    else:
        run_local_date = ist_today

    run = LedgerSyncRun.objects.create(
        run_date=run_local_date,
        trigger=trigger,
        status=LedgerSyncRun.Status.RUNNING,
    )
    shops_qs = Shop.objects.filter(status=Shop.Status.ACTIVE)
    if target_shop_id:
        shops_qs = shops_qs.filter(id=target_shop_id)

    shops_processed = 0
    customers_rebuilt = 0
    mismatches = 0
    errors = 0
    notes = []

    mongo_db = get_mongo_db()
    if mongo_db is None:
        raise_ops_alert("SYNC_MONGO_UNAVAILABLE", "MongoDB unreachable during ledger sync; leaving queue rows pending.")
    else:
        drain_audit_outbox()

    worker_id = str(uuid.uuid4())

    for shop in shops_qs:
        lock_key = f"sync:lock:{shop.id}"
        if not cache_set(lock_key, worker_id, ttl_seconds=1800, nx=True):
            notes.append(f"Skipped locked shop {shop.id}")
            continue
        try:
            with transaction.atomic():
                with shop_tenant_context(shop.id):
                    today_local = get_shop_today(shop)
                    _, _, new_from_date, new_from_dt = compute_ledger_window(shop, as_of_date=today_local)
                    _, _, _, prev_from_dt = compute_ledger_window(
                        shop, as_of_date=today_local - timedelta(days=1)
                    )

                    pending_rows = list(
                        LedgerSyncQueue.objects.filter(
                            shop_id=shop.id, processed_at__isnull=True
                        ).values_list("id", "customer_id")
                    )
                    max_queue_id = max((r[0] for r in pending_rows), default=0)
                    cust_ids = {r[1] for r in pending_rows}

                    aged_ids = Transaction.objects.filter(
                        shop_id=shop.id,
                        txn_at__gte=prev_from_dt,
                        txn_at__lt=new_from_dt,
                    ).values_list("customer_id", flat=True).distinct()
                    cust_ids.update(aged_ids)

                    if mongo_db is not None:
                        try:
                            stale_docs = mongo_db.customer_ledger_view.find(
                                {"shop_id": str(shop.id), "window.from_date": {"$ne": new_from_date.isoformat()}},
                                {"customer_id": 1},
                            )
                            for d in stale_docs:
                                try:
                                    cust_ids.add(uuid.UUID(d["customer_id"]))
                                except Exception:
                                    pass

                            all_active_ids = set(
                                Customer.objects.filter(
                                    shop_id=shop.id, deleted_at__isnull=True
                                ).values_list("id", flat=True)
                            )
                            existing_doc_ids = {
                                uuid.UUID(d["customer_id"])
                                for d in mongo_db.customer_ledger_view.find(
                                    {"shop_id": str(shop.id)}, {"customer_id": 1}
                                )
                                if d.get("customer_id")
                            }
                            cust_ids.update(all_active_ids - existing_doc_ids)
                        except Exception as exc:
                            invalidate_mongo()
                            mongo_db = None
                            errors += 1
                            notes.append(f"Mongo read error for shop {shop.id}: {exc}")

                    shop_mongo_ok = mongo_db is not None
                    if mongo_db is None:
                        # MongoDB down: rebuild daily SQL summary, leave queue rows pending, mark PARTIAL
                        errors += 1
                        notes.append(f"MongoDB down for shop {shop.id}; queue preserved.")
                    else:
                        for cid in cust_ids:
                            customer = Customer.objects.filter(
                                shop_id=shop.id, id=cid, deleted_at__isnull=True
                            ).first()
                            if not customer:
                                continue
                            doc, reason = build_customer_ledger_document(
                                shop,
                                customer,
                                source_tag="NIGHTLY" if trigger == "SCHEDULED" else "REBUILD",
                                run_id=str(run.id),
                            )
                            if reason == "BALANCE_MISMATCH":
                                mismatches += 1
                                raise_ops_alert(
                                    "SYNC_BALANCE_MISMATCH",
                                    f"Balance mismatch detected during sync for customer {customer.id}",
                                    {"shop_id": str(shop.id), "customer_id": str(customer.id)},
                                )
                                try:
                                    mongo_db.customer_ledger_view.delete_one(
                                        {"shop_id": str(shop.id), "customer_id": str(customer.id)}
                                    )
                                except Exception:
                                    invalidate_mongo()
                                continue
                            if doc is None:
                                continue

                            try:
                                existing = mongo_db.customer_ledger_view.find_one(
                                    {"shop_id": str(shop.id), "customer_id": str(customer.id)},
                                    {"window.built_for_date": 1, "sync.last_entry_no": 1},
                                )
                                if existing:
                                    ex_date = existing.get("window", {}).get("built_for_date", "")
                                    ex_no = int(existing.get("sync", {}).get("last_entry_no", 0))
                                    new_date = doc["window"]["built_for_date"]
                                    new_no = doc["sync"]["last_entry_no"]
                                    if (new_date, new_no) < (ex_date, ex_no):
                                        continue
                                mongo_db.customer_ledger_view.replace_one(
                                    {"shop_id": str(shop.id), "customer_id": str(customer.id)},
                                    doc,
                                    upsert=True,
                                )
                                customers_rebuilt += 1
                            except Exception as exc:
                                errors += 1
                                shop_mongo_ok = False
                                invalidate_mongo()
                                notes.append(f"Mongo write error for shop {shop.id}: {exc}")
                                break

                    if shop_mongo_ok and max_queue_id > 0:
                        LedgerSyncQueue.objects.filter(
                            shop_id=shop.id,
                            id__lte=max_queue_id,
                            processed_at__isnull=True,
                        ).update(processed_at=timezone.now())

                    LedgerSyncQueue.objects.filter(
                        shop_id=shop.id,
                        processed_at__lt=timezone.now() - timedelta(days=7),
                    ).delete()

                    rebuild_daily_shop_summary(shop, today_local - timedelta(days=1))
                    shops_processed += 1
        except Exception as exc:
            errors += 1
            notes.append(f"Shop {shop.id} failed: {exc}")
            logger.exception("Nightly sync failed for shop %s", shop.id)
        finally:
            cache_delete(lock_key)

    # Queue depth monitoring alert (Rule S14)
    pending_total = LedgerSyncQueue.all_tenants.filter(processed_at__isnull=True).count()
    if pending_total > 10000:
        raise_ops_alert("SYNC_QUEUE_BACKLOG", f"Sync queue pending count high: {pending_total}")

    run.finished_at = timezone.now()
    run.shops_processed = shops_processed
    run.customers_rebuilt = customers_rebuilt
    run.mismatches = mismatches
    run.errors = errors
    run.notes = "\n".join(notes)[:2000]
    if errors > 0 and shops_processed == 0:
        run.status = LedgerSyncRun.Status.FAILED
        raise_ops_alert("SYNC_RUN_FAILED", "Nightly ledger sync failed.", {"run_id": str(run.id)})
    elif errors > 0 or mismatches > 0:
        run.status = LedgerSyncRun.Status.PARTIAL
        raise_ops_alert(
            "SYNC_RUN_PARTIAL",
            "Nightly ledger sync finished PARTIAL.",
            {"run_id": str(run.id), "errors": errors, "mismatches": mismatches},
        )
    else:
        run.status = LedgerSyncRun.Status.OK
    run.save()
    return run


def run_reconciliation(full: bool = False) -> dict:
    """Verify SQL sum identity and MongoDB closing_balance (1% sample min 20/shop daily, or full weekly)."""
    checked = 0
    mismatches = []
    mongo_db = get_mongo_db()

    for shop in Shop.objects.filter(status=Shop.Status.ACTIVE):
        with transaction.atomic():
            with shop_tenant_context(shop.id):
                all_customers = list(Customer.objects.filter(shop_id=shop.id, deleted_at__isnull=True))
                if not full and len(all_customers) > 20:
                    sample_size = max(20, int(len(all_customers) * 0.01))
                    customers = random.sample(all_customers, min(sample_size, len(all_customers)))
                else:
                    customers = all_customers

                for c in customers:
                    checked += 1
                    pos = Transaction.objects.filter(
                        shop_id=shop.id, customer_id=c.id, effect=1
                    ).aggregate(s=Coalesce(Sum("amount"), Decimal("0.00")))["s"]
                    neg = Transaction.objects.filter(
                        shop_id=shop.id, customer_id=c.id, effect=-1
                    ).aggregate(s=Coalesce(Sum("amount"), Decimal("0.00")))["s"]
                    expected = (pos - neg).quantize(Decimal("0.01"))
                    sql_bad = expected != c.current_balance
                    mongo_bad = False
                    if mongo_db is not None:
                        try:
                            doc = mongo_db.customer_ledger_view.find_one(
                                {"shop_id": str(shop.id), "customer_id": str(c.id)},
                                {"closing_balance": 1},
                            )
                            if doc:
                                cb = doc["closing_balance"]
                                mongo_val = (
                                    cb.to_decimal().quantize(Decimal("0.01"))
                                    if hasattr(cb, "to_decimal")
                                    else Decimal(str(cb)).quantize(Decimal("0.01"))
                                )
                                if mongo_val != c.current_balance:
                                    mongo_bad = True
                                    mongo_db.customer_ledger_view.delete_one(
                                        {"shop_id": str(shop.id), "customer_id": str(c.id)}
                                    )
                        except Exception:
                            invalidate_mongo()

                    if sql_bad or mongo_bad:
                        info = {
                            "shop_id": str(shop.id),
                            "customer_id": str(c.id),
                            "sql_sum": f"{expected:.2f}",
                            "current_balance": f"{c.current_balance:.2f}",
                            "mongo_mismatch": mongo_bad,
                        }
                        mismatches.append(info)
                        LedgerSyncQueue.objects.create(
                            shop_id=shop.id, customer_id=c.id, reason=LedgerSyncQueue.Reason.MANUAL
                        )

    if mismatches:
        raise_ops_alert(
            "RECONCILIATION_MISMATCH",
            f"Reconciliation detected {len(mismatches)} mismatch(es).",
            {"mismatches": mismatches[:10]},
        )
    return {"checked": checked, "full": full, "mismatches": mismatches}
