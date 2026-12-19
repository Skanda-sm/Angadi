from django.core.management.base import BaseCommand

from apps.ledger.models import LedgerSyncRun
from apps.ledger.services.sync_service import run_nightly_sync, run_reconciliation


class Command(BaseCommand):
    help = "Run nightly PostgreSQL -> MongoDB 3-month ledger sync and reconciliation."

    def add_arguments(self, parser):
        parser.add_argument("--shop-id", default=None, help="Sync only a single shop UUID.")
        parser.add_argument("--reconcile", action="store_true", help="Also run SQL sum reconciliation.")
        parser.add_argument("--full", action="store_true", help="Run full reconciliation (instead of 1% sample).")

    def handle(self, *args, **options):
        run = run_nightly_sync(
            trigger=LedgerSyncRun.Trigger.MANUAL,
            target_shop_id=options.get("shop_id"),
        )
        self.stdout.write(
            self.style.SUCCESS(
                f"Sync {run.status}: shops={run.shops_processed}, rebuilt={run.customers_rebuilt}, "
                f"mismatches={run.mismatches}, errors={run.errors}"
            )
        )
        if options.get("reconcile"):
            rec = run_reconciliation(full=bool(options.get("full")))
            self.stdout.write(
                self.style.SUCCESS(
                    f"Reconciliation checked={rec['checked']}, mismatches={len(rec['mismatches'])}"
                )
            )
