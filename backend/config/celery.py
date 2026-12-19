import os
from celery import Celery
from celery.schedules import crontab

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

app = Celery("angadi_ledger")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()

app.conf.beat_schedule = {
    "nightly-mongo-ledger-sync": {
        "task": "apps.ledger.tasks.run_nightly_sync_task",
        "schedule": crontab(hour=0, minute=0),
    },
    "nightly-sync-retry-0100": {
        "task": "apps.ledger.tasks.retry_failed_syncs_task",
        "schedule": crontab(hour=1, minute=0),
    },
    "nightly-sync-retry-0200": {
        "task": "apps.ledger.tasks.retry_failed_syncs_task",
        "schedule": crontab(hour=2, minute=0),
    },
    "nightly-ledger-reconciliation": {
        "task": "apps.ledger.tasks.run_reconciliation_task",
        "schedule": crontab(hour=3, minute=0),
    },
    "nightly-sync-retry-0400": {
        "task": "apps.ledger.tasks.retry_failed_syncs_task",
        "schedule": crontab(hour=4, minute=0),
    },
    "nightly-token-and-export-cleanup": {
        "task": "apps.ledger.tasks.cleanup_expired_tokens_and_exports_task",
        "schedule": crontab(hour=4, minute=30),
    },
}
