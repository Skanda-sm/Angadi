import uuid
from decimal import Decimal

from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import F, Q
from django.utils import timezone

from apps.accounts.models import Shop, User
from apps.core.tenant import TenantManager


class Customer(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    shop = models.ForeignKey(Shop, on_delete=models.PROTECT, related_name="customers")
    name = models.CharField(max_length=120)
    phone = models.CharField(max_length=15, null=True, blank=True)
    alt_phone = models.CharField(max_length=15, blank=True, default="")
    address = models.TextField(blank=True, default="")
    notes = models.TextField(blank=True, default="")
    credit_limit = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    current_balance = models.DecimalField(
        max_digits=12, decimal_places=2, default=Decimal("0.00")
    )
    entry_count = models.IntegerField(default=0)
    last_credit_at = models.DateTimeField(null=True, blank=True)
    last_payment_at = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    deleted_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        User, on_delete=models.PROTECT, related_name="created_customers"
    )
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    updated_at = models.DateTimeField(auto_now=True)

    objects = TenantManager()
    all_tenants = models.Manager()

    class Meta:
        db_table = "customers"
        constraints = [
            models.UniqueConstraint(fields=["shop", "id"], name="uq_customers_shop_id_id"),
            models.UniqueConstraint(
                fields=["shop", "phone"],
                condition=Q(deleted_at__isnull=True, phone__isnull=False),
                name="uq_customers_shop_phone_active",
            ),
        ]
        indexes = [
            models.Index(fields=["shop", "name"], name="idx_cust_shop_name"),
            models.Index(fields=["shop", "-current_balance"], name="idx_cust_shop_bal"),
            models.Index(fields=["shop", "phone"], name="idx_cust_shop_phone"),
        ]

    def __str__(self):
        return f"{self.name} ({self.current_balance})"


class Transaction(models.Model):
    class TxnType(models.TextChoices):
        CREDIT = "CREDIT", "Credit"
        PAYMENT = "PAYMENT", "Payment"
        ADJUSTMENT = "ADJUSTMENT", "Adjustment"
        REVERSAL = "REVERSAL", "Reversal"

    class PaymentMode(models.TextChoices):
        CASH = "CASH", "Cash"
        UPI = "UPI", "UPI"
        CARD = "CARD", "Card"
        BANK = "BANK", "Bank"
        OTHER = "OTHER", "Other"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    shop = models.ForeignKey(Shop, on_delete=models.PROTECT, related_name="transactions")
    customer = models.ForeignKey(
        Customer, on_delete=models.PROTECT, related_name="transactions"
    )
    entry_no = models.IntegerField()
    txn_type = models.CharField(max_length=12, choices=TxnType.choices)
    effect = models.SmallIntegerField()
    amount = models.DecimalField(
        max_digits=12, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))]
    )
    balance_before = models.DecimalField(max_digits=12, decimal_places=2)
    balance_after = models.DecimalField(max_digits=12, decimal_places=2)
    payment_mode = models.CharField(
        max_length=10, choices=PaymentMode.choices, null=True, blank=True
    )
    reference_no = models.CharField(max_length=80, blank=True, default="")
    bill_no = models.CharField(max_length=60, blank=True, default="")
    description = models.CharField(max_length=300, blank=True, default="")
    due_date = models.DateField(null=True, blank=True)
    txn_at = models.DateTimeField(default=timezone.now)
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    created_by = models.ForeignKey(
        User, on_delete=models.PROTECT, related_name="created_transactions"
    )
    reverses_txn = models.OneToOneField(
        "self",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="reversed_by_txn",
    )
    idempotency_key = models.CharField(max_length=64)
    request_hash = models.CharField(max_length=64, blank=True, default="")

    objects = TenantManager()
    all_tenants = models.Manager()

    class Meta:
        db_table = "transactions"
        constraints = [
            models.UniqueConstraint(
                fields=["shop", "customer", "entry_no"],
                name="uq_txn_shop_customer_entry_no",
            ),
            models.UniqueConstraint(
                fields=["shop", "idempotency_key"],
                name="uq_txn_shop_idempotency_key",
            ),
            models.CheckConstraint(
                condition=Q(amount__gt=Decimal("0.00")),
                name="chk_txn_amount_positive",
            ),
            models.CheckConstraint(
                condition=Q(effect__in=[1, -1]),
                name="chk_txn_effect_valid",
            ),
        ]
        indexes = [
            models.Index(
                fields=["shop", "customer", "txn_at", "entry_no"],
                name="idx_txn_shop_cust_time",
            ),
            models.Index(fields=["shop", "txn_at"], name="idx_txn_shop_time"),
            models.Index(fields=["shop", "txn_type", "txn_at"], name="idx_txn_shop_type_time"),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise PermissionError("Ledger transactions are append-only and cannot be updated.")
        expected = (
            Decimal(str(self.balance_before))
            + Decimal(int(self.effect)) * Decimal(str(self.amount))
        ).quantize(Decimal("0.01"))
        if Decimal(str(self.balance_after)).quantize(Decimal("0.01")) != expected:
            raise ValueError("balance_after must equal balance_before + effect * amount.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise PermissionError("Ledger transactions are append-only and cannot be deleted.")


class TransactionItem(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    shop = models.ForeignKey(Shop, on_delete=models.PROTECT)
    transaction = models.ForeignKey(
        Transaction, on_delete=models.PROTECT, related_name="items"
    )
    item_name = models.CharField(max_length=120)
    quantity = models.DecimalField(
        max_digits=10, decimal_places=3, validators=[MinValueValidator(Decimal("0.001"))]
    )
    unit = models.CharField(max_length=24, default="pcs")
    unit_price = models.DecimalField(max_digits=12, decimal_places=2)
    line_total = models.DecimalField(max_digits=12, decimal_places=2)

    objects = TenantManager()
    all_tenants = models.Manager()

    class Meta:
        db_table = "transaction_items"
        indexes = [
            models.Index(fields=["shop", "transaction"], name="idx_item_shop_txn"),
        ]


class LedgerSyncQueue(models.Model):
    class Reason(models.TextChoices):
        ENTRY = "ENTRY", "Entry"
        MANUAL = "MANUAL", "Manual"

    id = models.BigAutoField(primary_key=True)
    shop = models.ForeignKey(Shop, on_delete=models.CASCADE)
    customer = models.ForeignKey(Customer, on_delete=models.CASCADE)
    reason = models.CharField(max_length=10, choices=Reason.choices, default=Reason.ENTRY)
    enqueued_at = models.DateTimeField(default=timezone.now)
    processed_at = models.DateTimeField(null=True, blank=True)

    objects = TenantManager()
    all_tenants = models.Manager()

    class Meta:
        db_table = "ledger_sync_queue"
        indexes = [
            models.Index(
                fields=["shop", "id"],
                condition=Q(processed_at__isnull=True),
                name="idx_sync_queue_pending",
            ),
        ]


class LedgerSyncRun(models.Model):
    class Trigger(models.TextChoices):
        SCHEDULED = "SCHEDULED", "Scheduled"
        RETRY = "RETRY", "Retry"
        MANUAL = "MANUAL", "Manual"

    class Status(models.TextChoices):
        RUNNING = "RUNNING", "Running"
        OK = "OK", "OK"
        PARTIAL = "PARTIAL", "Partial"
        FAILED = "FAILED", "Failed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    run_date = models.DateField()
    trigger = models.CharField(max_length=12, choices=Trigger.choices, default=Trigger.SCHEDULED)
    started_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.RUNNING)
    shops_processed = models.IntegerField(default=0)
    customers_rebuilt = models.IntegerField(default=0)
    mismatches = models.IntegerField(default=0)
    errors = models.IntegerField(default=0)
    notes = models.TextField(blank=True, default="")

    class Meta:
        db_table = "ledger_sync_runs"


class DailyShopSummary(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    shop = models.ForeignKey(Shop, on_delete=models.CASCADE, related_name="daily_summaries")
    summary_date = models.DateField()
    total_credit_given = models.DecimalField(
        max_digits=14, decimal_places=2, default=Decimal("0.00")
    )
    total_collected = models.DecimalField(
        max_digits=14, decimal_places=2, default=Decimal("0.00")
    )
    txn_count = models.IntegerField(default=0)
    new_customers = models.IntegerField(default=0)
    closing_outstanding = models.DecimalField(
        max_digits=14, decimal_places=2, default=Decimal("0.00")
    )

    objects = TenantManager()
    all_tenants = models.Manager()

    class Meta:
        db_table = "daily_shop_summary"
        constraints = [
            models.UniqueConstraint(
                fields=["shop", "summary_date"], name="uq_daily_summary_shop_date"
            ),
        ]


class AuditOutbox(models.Model):
    """Durable fallback outbox when MongoDB audit_logs is unreachable."""

    id = models.BigAutoField(primary_key=True)
    shop_id = models.UUIDField(null=True, blank=True, db_index=True)
    payload = models.JSONField()
    created_at = models.DateTimeField(default=timezone.now)
    synced_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "audit_outbox"


class ReminderLog(models.Model):
    class Channel(models.TextChoices):
        SMS = "SMS", "SMS"
        WHATSAPP = "WHATSAPP", "WhatsApp"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    shop = models.ForeignKey(Shop, on_delete=models.CASCADE, related_name="reminder_logs")
    customer = models.ForeignKey(Customer, on_delete=models.CASCADE, related_name="reminder_logs")
    channel = models.CharField(max_length=12, choices=Channel.choices, default=Channel.WHATSAPP)
    message = models.TextField()
    status = models.CharField(max_length=24, default="QUEUED")
    provider_message_id = models.CharField(max_length=120, blank=True, default="")
    created_by = models.ForeignKey(User, on_delete=models.PROTECT)
    created_at = models.DateTimeField(default=timezone.now)

    objects = TenantManager()
    all_tenants = models.Manager()

    class Meta:
        db_table = "reminder_logs"
        indexes = [
            models.Index(fields=["shop", "-created_at"], name="idx_rem_shop_created"),
            models.Index(fields=["shop", "customer", "-created_at"], name="idx_rem_shop_cust"),
        ]


class ExportJob(models.Model):
    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending"
        READY = "READY", "Ready"
        FAILED = "FAILED", "Failed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    shop = models.ForeignKey(Shop, on_delete=models.CASCADE, related_name="export_jobs")
    created_by = models.ForeignKey(User, on_delete=models.PROTECT)
    report_type = models.CharField(max_length=32)
    export_format = models.CharField(max_length=8, default="xlsx")
    filters = models.JSONField(default=dict)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING)
    file_name = models.CharField(max_length=180, blank=True, default="")
    file_path = models.CharField(max_length=300, blank=True, default="")
    error_message = models.TextField(blank=True, default="")
    expires_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    objects = TenantManager()
    all_tenants = models.Manager()

    class Meta:
        db_table = "export_jobs"
        indexes = [
            models.Index(fields=["shop", "-created_at"], name="idx_exp_shop_created"),
        ]
