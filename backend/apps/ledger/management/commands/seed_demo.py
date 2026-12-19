from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import Shop, ShopMembership, User
from apps.accounts.services import ensure_default_plans
from apps.core.tenant import shop_tenant_context
from apps.ledger.models import Customer, LedgerSyncQueue, Transaction


def _insert_historical_txn(shop, customer, user, txn_type, effect, amount_str, days_ago, mode=None, desc=""):
    amt = Decimal(amount_str).quantize(Decimal("0.01"))
    before = customer.current_balance
    after = (before + Decimal(effect) * amt).quantize(Decimal("0.01"))
    entry_no = customer.entry_count + 1
    txn_dt = timezone.now() - timedelta(days=days_ago)

    Transaction.objects.create(
        shop=shop,
        customer=customer,
        entry_no=entry_no,
        txn_type=txn_type,
        effect=effect,
        amount=amt,
        balance_before=before,
        balance_after=after,
        payment_mode=mode,
        description=desc,
        txn_at=txn_dt,
        created_by=user,
        idempotency_key=f"seed-{customer.id.hex[:24]}-{entry_no}",
        request_hash="seed",
    )
    customer.current_balance = after
    customer.entry_count = entry_no
    if txn_type == Transaction.TxnType.CREDIT:
        customer.last_credit_at = txn_dt
    elif txn_type == Transaction.TxnType.PAYMENT:
        customer.last_payment_at = txn_dt
    customer.save(update_fields=["current_balance", "entry_count", "last_credit_at", "last_payment_at", "updated_at"])
    LedgerSyncQueue.objects.create(shop=shop, customer=customer, reason=LedgerSyncQueue.Reason.ENTRY)


class Command(BaseCommand):
    help = "Seed demo plans, multi-shop owner, isolated third shop, and worked ledger examples."

    def add_arguments(self, parser):
        parser.add_argument("--force", action="store_true", help="Allow seeding when DEBUG=False.")

    def handle(self, *args, **options):
        if not settings.DEBUG and not options.get("force"):
            raise CommandError("Refusing to seed demo users when DEBUG=False. Pass --force only in staging.")
        with transaction.atomic():
            plan = ensure_default_plans()

            owner, created = User.objects.get_or_create(
                phone="+919876543210",
                defaults={
                    "full_name": "Prakash Shetty",
                    "role": User.Role.OWNER,
                    "phone_verified_at": timezone.now(),
                },
            )
            if created:
                owner.set_password("AngadiDemo@2026")
                owner.save()

            shop1, s1_new = Shop.objects.get_or_create(
                name="Sri Lakshmi Kirana Store",
                defaults={
                    "owner_name": "Prakash Shetty",
                    "phone": "+919876543210",
                    "city": "Bengaluru",
                    "plan": plan,
                    "status": Shop.Status.ACTIVE,
                },
            )
            if owner.shop is None:
                owner.shop = shop1
                owner.save(update_fields=["shop"])

            ShopMembership.objects.get_or_create(
                user=owner,
                shop=shop1,
                defaults={"role": ShopMembership.Role.OWNER, "is_default": True, "is_active": True},
            )

            shop2, s2_new = Shop.objects.get_or_create(
                name="Nandi Hardware & Agro",
                defaults={
                    "owner_name": "Prakash Shetty",
                    "phone": "+919876543210",
                    "city": "Mysuru",
                    "plan": plan,
                    "status": Shop.Status.ACTIVE,
                },
            )
            ShopMembership.objects.get_or_create(
                user=owner,
                shop=shop2,
                defaults={"role": ShopMembership.Role.OWNER, "is_default": False, "is_active": True},
            )

            if s1_new:
                with shop_tenant_context(shop1.id):
                    # 1. Exact 18_Ledger_Example (8,858 credit - 5,690 paid = 3,168 remaining)
                    ramesh = Customer.objects.create(
                        shop=shop1, name="Ramesh Kumar", phone="+919900112233", created_by=owner
                    )
                    _insert_historical_txn(shop1, ramesh, owner, "CREDIT", 1, "1200.00", 12, desc="Groceries")
                    _insert_historical_txn(shop1, ramesh, owner, "CREDIT", 1, "2658.00", 10, desc="Monthly provisions")
                    _insert_historical_txn(shop1, ramesh, owner, "CREDIT", 1, "3000.00", 6, desc="Rice + oil")
                    _insert_historical_txn(shop1, ramesh, owner, "CREDIT", 1, "2000.00", 3, desc="Festival items")
                    _insert_historical_txn(shop1, ramesh, owner, "PAYMENT", -1, "5690.00", 1, mode="UPI", desc="Partial payment (UPI)")

                    # 2. Exact 17_3M_Example (Previous balance 7,000 + 5 entries inside 3-month window = 9,150)
                    suresh = Customer.objects.create(
                        shop=shop1, name="Suresh Gowda", phone="+919900112244", created_by=owner
                    )
                    _insert_historical_txn(shop1, suresh, owner, "CREDIT", 1, "4000.00", 185, desc="Older credit 1")
                    _insert_historical_txn(shop1, suresh, owner, "PAYMENT", -1, "1500.00", 170, mode="CASH", desc="Older cash")
                    _insert_historical_txn(shop1, suresh, owner, "CREDIT", 1, "2500.00", 150, desc="Older credit 2")
                    _insert_historical_txn(shop1, suresh, owner, "CREDIT", 1, "1800.00", 130, desc="Older credit 3")
                    _insert_historical_txn(shop1, suresh, owner, "PAYMENT", -1, "500.00", 110, mode="CASH", desc="Older part pay")
                    _insert_historical_txn(shop1, suresh, owner, "CREDIT", 1, "700.00", 98, desc="Older credit 4")
                    _insert_historical_txn(shop1, suresh, owner, "CREDIT", 1, "1200.00", 75, desc="Provisions")
                    _insert_historical_txn(shop1, suresh, owner, "CREDIT", 1, "900.00", 50, desc="Cooking oil")
                    _insert_historical_txn(shop1, suresh, owner, "PAYMENT", -1, "1000.00", 35, mode="UPI", desc="GPay")
                    _insert_historical_txn(shop1, suresh, owner, "CREDIT", 1, "650.00", 15, desc="Sugar & dal")
                    _insert_historical_txn(shop1, suresh, owner, "CREDIT", 1, "400.00", 2, desc="Dairy & snacks")

                    # 3. Overdue customer ('No payment in 3 months' red badge)
                    anitha = Customer.objects.create(
                        shop=shop1, name="Anitha Devi", phone="+919900112255", created_by=owner
                    )
                    _insert_historical_txn(shop1, anitha, owner, "CREDIT", 1, "4500.00", 125, desc="Bulk groceries")

                    # 4. Recent customer
                    kiran = Customer.objects.create(
                        shop=shop1, name="Kiran Traders", phone="+919900112266", created_by=owner
                    )
                    _insert_historical_txn(shop1, kiran, owner, "CREDIT", 1, "1850.00", 4, desc="Tea & biscuits")

            if s2_new:
                with shop_tenant_context(shop2.id):
                    mahesh = Customer.objects.create(
                        shop=shop2, name="Mahesh Electricals", phone="+919880011223", created_by=owner
                    )
                    _insert_historical_txn(shop2, mahesh, owner, "CREDIT", 1, "12400.00", 18, desc="PVC pipes & wiring")
                    _insert_historical_txn(shop2, mahesh, owner, "PAYMENT", -1, "5000.00", 5, mode="BANK", desc="NEFT")

                    basava = Customer.objects.create(
                        shop=shop2, name="Basava Farms", phone="+919880011224", created_by=owner
                    )
                    _insert_historical_txn(shop2, basava, owner, "CREDIT", 1, "6800.00", 115, desc="Fertilizer bags")

            # Independent third shop (to verify multi-tenant isolation)
            other_owner, o_new = User.objects.get_or_create(
                phone="+919111222333",
                defaults={
                    "full_name": "Deepak Rao",
                    "role": User.Role.OWNER,
                    "phone_verified_at": timezone.now(),
                },
            )
            if o_new:
                other_owner.set_password("MetroDemo@2026")
                other_owner.save()
            shop3, s3_new = Shop.objects.get_or_create(
                name="Metro Medicals",
                defaults={
                    "owner_name": "Deepak Rao",
                    "phone": "+919111222333",
                    "city": "Hubballi",
                    "plan": plan,
                    "status": Shop.Status.ACTIVE,
                },
            )
            if other_owner.shop is None:
                other_owner.shop = shop3
                other_owner.save(update_fields=["shop"])
            ShopMembership.objects.get_or_create(
                user=other_owner,
                shop=shop3,
                defaults={"role": ShopMembership.Role.OWNER, "is_default": True, "is_active": True},
            )
            if s3_new:
                with shop_tenant_context(shop3.id):
                    c3 = Customer.objects.create(
                        shop=shop3, name="Private Patient A", phone="+919777666555", created_by=other_owner
                    )
                    _insert_historical_txn(shop3, c3, other_owner, "CREDIT", 1, "950.00", 2, desc="Medicines")

        self.stdout.write(self.style.SUCCESS("Seeded multi-shop demo data successfully."))
