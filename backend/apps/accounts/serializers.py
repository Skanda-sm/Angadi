import re
from decimal import Decimal

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers

from apps.accounts.models import Plan, Shop, ShopMembership, User

PHONE_RE = re.compile(r"^\+[1-9]\d{7,14}$")


def normalize_phone(raw_phone: str) -> str:
    if not raw_phone:
        raise serializers.ValidationError("Phone number is required.")
    cleaned = re.sub(r"[\s\-()]", "", raw_phone.strip())
    if cleaned.startswith("0") and len(cleaned) == 11 and cleaned[1:].isdigit():
        cleaned = "+91" + cleaned[1:]
    elif len(cleaned) == 10 and cleaned.isdigit():
        cleaned = "+91" + cleaned
    elif cleaned.startswith("91") and len(cleaned) == 12 and cleaned.isdigit():
        cleaned = "+" + cleaned
    if not PHONE_RE.match(cleaned):
        raise serializers.ValidationError("Enter a valid phone number (e.g. 9876543210 or +919876543210).")
    return cleaned


def validate_strong_password(value: str, user=None):
    try:
        validate_password(value, user=user)
    except DjangoValidationError as exc:
        raise serializers.ValidationError(list(exc.messages))
    return value


class RegisterShopSerializer(serializers.Serializer):
    shop_name = serializers.CharField(max_length=150)
    owner_name = serializers.CharField(max_length=120)
    phone = serializers.CharField(max_length=20)
    email = serializers.EmailField(required=False, allow_blank=True, allow_null=True)
    password = serializers.CharField(write_only=True, min_length=8, max_length=128)
    city = serializers.CharField(max_length=80, required=False, allow_blank=True, default="")
    accept_terms = serializers.BooleanField(default=True)

    def validate_phone(self, val):
        return normalize_phone(val)

    def validate_password(self, val):
        return validate_strong_password(val)

    def validate_accept_terms(self, val):
        if not val:
            raise serializers.ValidationError("Terms must be accepted.")
        return val


class VerifyOTPSerializer(serializers.Serializer):
    phone = serializers.CharField(max_length=20)
    otp = serializers.CharField(min_length=6, max_length=6)

    def validate_phone(self, val):
        return normalize_phone(val)


class ResendOTPSerializer(serializers.Serializer):
    phone = serializers.CharField(max_length=20)

    def validate_phone(self, val):
        return normalize_phone(val)


class LoginSerializer(serializers.Serializer):
    phone = serializers.CharField(max_length=254)
    password = serializers.CharField(write_only=True)
    shop_id = serializers.UUIDField(required=False, allow_null=True)
    totp_code = serializers.CharField(required=False, allow_blank=True, max_length=10)


class ForgotPasswordSerializer(serializers.Serializer):
    phone = serializers.CharField(max_length=20)

    def validate_phone(self, val):
        return normalize_phone(val)


class ResetPasswordSerializer(serializers.Serializer):
    phone = serializers.CharField(max_length=20)
    otp = serializers.CharField(min_length=6, max_length=6)
    new_password = serializers.CharField(write_only=True, min_length=8, max_length=128)

    def validate_phone(self, val):
        return normalize_phone(val)

    def validate_new_password(self, val):
        return validate_strong_password(val)


class ChangePasswordSerializer(serializers.Serializer):
    old_password = serializers.CharField(write_only=True)
    new_password = serializers.CharField(write_only=True, min_length=8, max_length=128)

    def validate_new_password(self, val):
        return validate_strong_password(val)


class SwitchShopSerializer(serializers.Serializer):
    shop_id = serializers.UUIDField()


class CreateAdditionalShopSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=150)
    phone = serializers.CharField(max_length=20, required=False, allow_blank=True)
    address = serializers.CharField(required=False, allow_blank=True, default="")
    city = serializers.CharField(max_length=80, required=False, allow_blank=True, default="")
    state = serializers.CharField(max_length=80, required=False, allow_blank=True, default="")
    pincode = serializers.CharField(max_length=12, required=False, allow_blank=True, default="")
    gstin = serializers.CharField(max_length=15, required=False, allow_blank=True, default="")
    ledger_window_months = serializers.IntegerField(min_value=1, max_value=12, default=3)

    def validate_phone(self, val):
        if not val:
            return ""
        return normalize_phone(val)


class ShopSerializer(serializers.ModelSerializer):
    plan_name = serializers.CharField(source="plan.name", read_only=True)
    default_credit_limit = serializers.DecimalField(
        max_digits=12, decimal_places=2, required=False, allow_null=True, min_value=Decimal("0.00")
    )

    class Meta:
        model = Shop
        fields = [
            "id",
            "name",
            "owner_name",
            "phone",
            "email",
            "address",
            "city",
            "state",
            "pincode",
            "gstin",
            "plan_name",
            "status",
            "timezone",
            "currency",
            "allow_advance_payment",
            "backdate_limit_days",
            "default_credit_limit",
            "block_over_limit",
            "ledger_window_months",
            "created_at",
        ]
        read_only_fields = ["id", "plan_name", "status", "currency", "created_at"]


class StaffCreateSerializer(serializers.Serializer):
    full_name = serializers.CharField(max_length=120)
    phone = serializers.CharField(max_length=20)
    email = serializers.EmailField(required=False, allow_blank=True, allow_null=True)
    password = serializers.CharField(write_only=True, min_length=8, max_length=128)

    def validate_phone(self, val):
        return normalize_phone(val)

    def validate_password(self, val):
        return validate_strong_password(val)


class StaffUpdateSerializer(serializers.Serializer):
    full_name = serializers.CharField(max_length=120, required=False)
    email = serializers.EmailField(required=False, allow_blank=True, allow_null=True)


class StaffResetPasswordSerializer(serializers.Serializer):
    new_password = serializers.CharField(write_only=True, min_length=8, max_length=128)

    def validate_new_password(self, val):
        return validate_strong_password(val)


class UserSummarySerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = [
            "id",
            "full_name",
            "phone",
            "email",
            "role",
            "must_change_password",
            "is_2fa_enabled",
            "last_login_at",
        ]
