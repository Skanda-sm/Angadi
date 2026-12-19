import uuid
from decimal import Decimal

from django.contrib.auth.hashers import check_password, make_password
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone as dj_timezone


class Plan(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=50, unique=True)
    max_customers = models.IntegerField(null=True, blank=True)
    max_staff = models.IntegerField(null=True, blank=True)
    max_txn_per_month = models.IntegerField(null=True, blank=True)
    price_monthly = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0.00"))
    created_at = models.DateTimeField(default=dj_timezone.now, editable=False)

    class Meta:
        db_table = "plans"

    def __str__(self):
        return self.name


class Shop(models.Model):
    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending"
        ACTIVE = "ACTIVE", "Active"
        SUSPENDED = "SUSPENDED", "Suspended"
        CLOSED = "CLOSED", "Closed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=150)
    owner_name = models.CharField(max_length=120)
    phone = models.CharField(max_length=15, db_index=True)
    email = models.EmailField(max_length=254, null=True, blank=True)
    address = models.TextField(blank=True, default="")
    city = models.CharField(max_length=80, blank=True, default="")
    state = models.CharField(max_length=80, blank=True, default="")
    pincode = models.CharField(max_length=12, blank=True, default="")
    gstin = models.CharField(max_length=15, blank=True, default="")
    plan = models.ForeignKey(Plan, on_delete=models.PROTECT, related_name="shops")
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING)
    timezone = models.CharField(max_length=40, default="Asia/Kolkata")
    currency = models.CharField(max_length=3, default="INR")
    allow_advance_payment = models.BooleanField(default=False)
    backdate_limit_days = models.SmallIntegerField(
        default=0, validators=[MinValueValidator(0)]
    )
    default_credit_limit = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    block_over_limit = models.BooleanField(default=False)
    ledger_window_months = models.SmallIntegerField(
        default=3, validators=[MinValueValidator(1), MaxValueValidator(12)]
    )
    created_at = models.DateTimeField(default=dj_timezone.now, editable=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "shops"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(ledger_window_months__gte=1, ledger_window_months__lte=12),
                name="chk_shop_window_months_1_12",
            ),
            models.CheckConstraint(
                condition=models.Q(backdate_limit_days__gte=0),
                name="chk_shop_backdate_gte_0",
            ),
        ]

    def __str__(self):
        return f"{self.name} ({self.id})"


class User(models.Model):
    class Role(models.TextChoices):
        OWNER = "OWNER", "Owner"
        STAFF = "STAFF", "Staff"
        PLATFORM_ADMIN = "PLATFORM_ADMIN", "Platform Admin"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    shop = models.ForeignKey(
        Shop,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="primary_users",
    )
    full_name = models.CharField(max_length=120)
    phone = models.CharField(max_length=15, unique=True)
    email = models.EmailField(max_length=254, null=True, blank=True, unique=True)
    password_hash = models.CharField(max_length=255)
    role = models.CharField(max_length=16, choices=Role.choices, default=Role.OWNER)
    is_active = models.BooleanField(default=True)
    must_change_password = models.BooleanField(default=False)
    phone_verified_at = models.DateTimeField(null=True, blank=True)
    failed_login_count = models.SmallIntegerField(default=0)
    locked_until = models.DateTimeField(null=True, blank=True)
    last_login_at = models.DateTimeField(null=True, blank=True)
    password_changed_at = models.DateTimeField(default=dj_timezone.now)
    totp_secret = models.CharField(max_length=64, blank=True, default="")
    is_2fa_enabled = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=dj_timezone.now, editable=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "users"
        indexes = [
            models.Index(fields=["shop", "role"], name="idx_users_shop_role"),
        ]

    @property
    def is_authenticated(self):
        return True

    @property
    def is_anonymous(self):
        return False

    def set_password(self, raw_password: str):
        self.password_hash = make_password(raw_password)
        self.password_changed_at = dj_timezone.now()

    def check_password(self, raw_password: str) -> bool:
        return check_password(raw_password, self.password_hash)

    def __str__(self):
        return f"{self.full_name} ({self.phone})"


class ShopMembership(models.Model):
    """Enables one owner/user to operate multiple independent shops with strict per-shop role isolation."""

    class Role(models.TextChoices):
        OWNER = "OWNER", "Owner"
        STAFF = "STAFF", "Staff"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="memberships")
    shop = models.ForeignKey(Shop, on_delete=models.CASCADE, related_name="memberships")
    role = models.CharField(max_length=16, choices=Role.choices, default=Role.OWNER)
    is_default = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(default=dj_timezone.now, editable=False)

    class Meta:
        db_table = "shop_memberships"
        constraints = [
            models.UniqueConstraint(fields=["user", "shop"], name="uq_membership_user_shop"),
        ]
        indexes = [
            models.Index(fields=["user", "is_active"], name="idx_membership_user_active"),
            models.Index(fields=["shop", "role"], name="idx_membership_shop_role"),
        ]


class RefreshToken(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="refresh_tokens")
    shop = models.ForeignKey(
        Shop, on_delete=models.CASCADE, null=True, blank=True, related_name="refresh_tokens"
    )
    token_hash = models.CharField(max_length=64, unique=True)
    family_id = models.UUIDField(db_index=True)
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)
    replaced_by_id = models.UUIDField(null=True, blank=True)
    replaced_at = models.DateTimeField(null=True, blank=True)
    ip = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(default=dj_timezone.now, editable=False)

    class Meta:
        db_table = "refresh_tokens"
        indexes = [
            models.Index(fields=["user", "revoked_at"], name="idx_refresh_user_revoked"),
            models.Index(fields=["family_id"], name="idx_refresh_family"),
        ]
