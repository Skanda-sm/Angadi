from zoneinfo import ZoneInfo

from celery import shared_task
from django.utils import timezone

from apps.accounts.services import cleanup_expired_refresh_tokens
from apps.core.clients import drain_audit_outbox
from apps.ledger.models import LedgerSyncRun
from apps.ledger.services.reports_service import cleanup_expired_exports
from apps.ledger.services.sync_service import run_nightly_sync, run_reconciliation


@shared_task(name="apps.ledger.tasks.run_nightly_sync_task")
def run_nightly_sync_task(target_shop_id=None):
    run = run_nightly_sync(trigger=LedgerSyncRun.Trigger.SCHEDULED, target_shop_id=target_shop_id)
    return {
        "run_id": str(run.id),
        "status": run.status,
        "shops_processed": run.shops_processed,
        "customers_rebuilt": run.customers_rebuilt,
        "mismatches": run.mismatches,
        "errors": run.errors,
    }


@shared_task(name="apps.ledger.tasks.retry_failed_syncs_task")
def retry_failed_syncs_task():
    today_ist = timezone.now().astimezone(ZoneInfo("Asia/Kolkata")).date()
    last_run = LedgerSyncRun.objects.filter(run_date=today_ist).order_by("-started_at").first()
    if last_run and last_run.status == LedgerSyncRun.Status.OK:
        return {"skipped": True, "reason": "Today's sync already OK"}
    run = run_nightly_sync(trigger=LedgerSyncRun.Trigger.RETRY)
    return {"run_id": str(run.id), "status": run.status, "errors": run.errors}


@shared_task(name="apps.ledger.tasks.run_reconciliation_task")
def run_reconciliation_task():
    today_ist = timezone.now().astimezone(ZoneInfo("Asia/Kolkata")).date()
    is_weekly_full = today_ist.weekday() == 6  # Sunday full check
    return run_reconciliation(full=is_weekly_full)


@shared_task(name="apps.ledger.tasks.cleanup_expired_tokens_and_exports_task")
def cleanup_expired_tokens_and_exports_task():
    tokens_deleted = cleanup_expired_refresh_tokens()
    exports_deleted = cleanup_expired_exports()
    audits_drained = drain_audit_outbox()
    return {
        "tokens_deleted": tokens_deleted,
        "exports_deleted": exports_deleted,
        "audits_drained": audits_drained,
    }
