import logging
import secrets
from datetime import timedelta

import pyotp
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import RefreshToken, Shop, ShopMembership, User
from apps.accounts.serializers import (
    ChangePasswordSerializer,
    CreateAdditionalShopSerializer,
    ForgotPasswordSerializer,
    LoginSerializer,
    RegisterShopSerializer,
    ResendOTPSerializer,
    ResetPasswordSerializer,
    ShopSerializer,
    StaffCreateSerializer,
    StaffResetPasswordSerializer,
    StaffUpdateSerializer,
    SwitchShopSerializer,
    UserSummarySerializer,
    VerifyOTPSerializer,
    normalize_phone,
    validate_strong_password,
)
from apps.accounts.services import (
    build_auth_response_payload,
    clear_refresh_cookie,
    create_refresh_token_record,
    ensure_default_plans,
    get_shop_cosmetic_settings,
    get_user_shops_payload,
    hash_refresh_token,
    issue_access_token,
    permissions_for_role,
    revoke_current_access_token,
    rotate_refresh_token,
    set_refresh_cookie,
    update_shop_cosmetic_settings,
)
from apps.core.clients import check_rate_limit, get_mongo_db, invalidate_mongo, store_otp, verify_otp_code, write_audit_log
from apps.core.network import get_client_ip, get_user_agent
from apps.core.otp_providers import dispatch_otp
from apps.core.permissions import IsShopOwner, IsShopUser
from config.exceptions import AccountLockedError, AppError, BusinessRuleError, RateLimitError, ResourceNotFoundError

logger = logging.getLogger(__name__)


def _generate_otp() -> str:
    return f"{secrets.randbelow(900000) + 100000}"


def _log_login_event(user_id, shop_id, success: bool, reason: str, request):
    db = get_mongo_db()
    if db is None:
        return
    try:
        db.login_events.insert_one(
            {
                "user_id": str(user_id) if user_id else None,
                "shop_id": str(shop_id) if shop_id else None,
                "success": success,
                "reason": reason,
                "ip": get_client_ip(request),
                "user_agent": get_user_agent(request),
                "ts": timezone.now(),
            }
        )
    except Exception:
        invalidate_mongo()


class AdminSetupStatusView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request):
        has_admin = User.objects.filter(role=User.Role.PLATFORM_ADMIN).exists()
        return Response({"needs_setup": not has_admin})


class AdminInitialSetupView(APIView):
    """One-time creation of the first PLATFORM_ADMIN when zero platform admins exist."""

    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        with transaction.atomic():
            if User.objects.filter(role=User.Role.PLATFORM_ADMIN).exists():
                raise AppError(
                    "ADMIN_ALREADY_EXISTS",
                    "Platform Admin already exists. Please sign in.",
                    status_code=403,
                )

            full_name = (request.data.get("full_name") or "Platform Admin").strip()
            raw_phone = (request.data.get("phone") or "").strip()
            password = request.data.get("password") or ""

            try:
                phone = normalize_phone(raw_phone)
            except Exception as exc:
                msg = exc.detail[0] if hasattr(exc, "detail") else exc
                raise AppError("VALIDATION_ERROR", str(msg), status_code=400)

            try:
                validate_strong_password(password)
            except Exception as exc:
                msgs = exc.detail if hasattr(exc, "detail") else [str(exc)]
                raise AppError("VALIDATION_ERROR", "; ".join(str(m) for m in msgs), status_code=400)

            if User.objects.filter(phone=phone).exists():
                raise AppError("PHONE_EXISTS", "This phone number is already used by another account.", status_code=409)

            secret = pyotp.random_base32()
            admin = User(
                shop=None,
                full_name=full_name[:120],
                phone=phone,
                role=User.Role.PLATFORM_ADMIN,
                phone_verified_at=timezone.now(),
                totp_secret=secret,
                is_2fa_enabled=False,
            )
            admin.set_password(password)
            admin.save()

        access_token, expires_in, _ = issue_access_token(admin, None, "PLATFORM_ADMIN")
        raw_refresh, _ = create_refresh_token_record(admin, None, request)
        payload = build_auth_response_payload(admin, None, "PLATFORM_ADMIN", access_token, expires_in)
        payload["totp_setup"] = {
            "secret": secret,
            "provisioning_uri": pyotp.TOTP(secret).provisioning_uri(
                name=admin.phone, issuer_name="Angadi Platform Admin"
            ),
        }
        response = Response(payload, status=status.HTTP_201_CREATED)
        set_refresh_cookie(response, raw_refresh)
        return response


class RegisterShopView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        if not getattr(settings, "ALLOW_PUBLIC_REGISTRATION", False):
            raise AppError(
                "REGISTRATION_DISABLED",
                "Only the Platform Admin can create new shop owner accounts.",
                status_code=403,
            )

        ip = get_client_ip(request) or "unknown"
        if not check_rate_limit("register_ip", ip, limit=20, window_seconds=60):
            raise RateLimitError("RATE_LIMITED", "Too many registration attempts. Please try later.")

        ser = RegisterShopSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        data = ser.validated_data
        phone = data["phone"]
        email = data.get("email") or None

        existing_user = User.objects.filter(phone=phone).first()
        if existing_user:
            # Allow reclaiming/refreshing an unverified PENDING shop registration instead of holding phone forever
            if existing_user.phone_verified_at is None:
                with transaction.atomic():
                    existing_user.full_name = data["owner_name"].strip()
                    existing_user.set_password(data["password"])
                    existing_user.save()
                    if existing_user.shop and existing_user.shop.status == Shop.Status.PENDING:
                        existing_user.shop.name = data["shop_name"].strip()
                        existing_user.shop.owner_name = data["owner_name"].strip()
                        existing_user.shop.city = data.get("city", "").strip()
                        existing_user.shop.save()
                otp_code = _generate_otp()
                store_otp("register", phone, otp_code, ttl_seconds=300)
                dispatch_otp(phone, otp_code, "register")
                resp = {
                    "shop_id": str(existing_user.shop_id) if existing_user.shop_id else None,
                    "message": "Verification OTP sent to your phone.",
                }
                if settings.OTP_DEV_ECHO:
                    resp["dev_otp"] = otp_code
                return Response(resp, status=status.HTTP_201_CREATED)

            # Anti-enumeration: do not reveal whether a verified phone exists
            return Response(
                {"message": "If this phone is eligible, verification instructions have been sent."},
                status=status.HTTP_202_ACCEPTED,
            )

        if email and User.objects.filter(email=email).exists():
            return Response(
                {"message": "If this phone is eligible, verification instructions have been sent."},
                status=status.HTTP_202_ACCEPTED,
            )

        with transaction.atomic():
            plan = ensure_default_plans()
            shop = Shop.objects.create(
                name=data["shop_name"].strip(),
                owner_name=data["owner_name"].strip(),
                phone=phone,
                email=email,
                city=data.get("city", "").strip(),
                plan=plan,
                status=Shop.Status.PENDING,
            )
            user = User(
                shop=shop,
                full_name=data["owner_name"].strip(),
                phone=phone,
                email=email,
                role=User.Role.OWNER,
            )
            user.set_password(data["password"])
            user.save()

            ShopMembership.objects.create(
                user=user,
                shop=shop,
                role=ShopMembership.Role.OWNER,
                is_default=True,
                is_active=True,
            )

        otp_code = _generate_otp()
        store_otp("register", phone, otp_code, ttl_seconds=300)
        dispatch_otp(phone, otp_code, "register")

        resp = {
            "shop_id": str(shop.id),
            "message": "OTP sent to your phone. Verify to activate your shop.",
        }
        if settings.OTP_DEV_ECHO:
            resp["dev_otp"] = otp_code
        return Response(resp, status=status.HTTP_201_CREATED)


class VerifyOTPView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        ip = get_client_ip(request) or "unknown"
        if not check_rate_limit("otp_verify_ip", ip, limit=20, window_seconds=60):
            raise RateLimitError("RATE_LIMITED", "Too many verification attempts.")

        ser = VerifyOTPSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        phone = ser.validated_data["phone"]
        otp = ser.validated_data["otp"]

        ok, code = verify_otp_code("register", phone, otp)
        if not ok:
            raise AppError(code, "Invalid or expired OTP.", status_code=400)

        user = User.objects.filter(phone=phone).first()
        if not user:
            raise AppError("OTP_INVALID", "Invalid or expired OTP.", status_code=400)

        now = timezone.now()
        user.phone_verified_at = now
        user.last_login_at = now
        user.save(update_fields=["phone_verified_at", "last_login_at", "updated_at"])

        membership = ShopMembership.objects.select_related("shop").filter(user=user, is_active=True).first()
        shop = membership.shop if membership else user.shop
        if shop and shop.status == Shop.Status.PENDING:
            shop.status = Shop.Status.ACTIVE
            shop.save(update_fields=["status", "updated_at"])

        role = membership.role if membership else user.role
        access_token, expires_in, _ = issue_access_token(user, shop, role)
        raw_refresh, _ = create_refresh_token_record(user, shop, request)
        payload = build_auth_response_payload(user, shop, role, access_token, expires_in)
        response = Response(payload, status=status.HTTP_200_OK)
        set_refresh_cookie(response, raw_refresh)
        return response


class ResendOTPView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        ip = get_client_ip(request) or "unknown"
        if not check_rate_limit("otp_resend_ip", ip, limit=20, window_seconds=60):
            raise RateLimitError("RATE_LIMITED", "Too many requests.")

        ser = ResendOTPSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        phone = ser.validated_data["phone"]

        if not check_rate_limit("otp_resend_phone", phone, limit=3, window_seconds=3600):
            raise RateLimitError("RATE_LIMITED", "OTP resend limit reached (max 3 per hour).")

        resp = {"message": "If this phone is pending verification, a new OTP has been sent."}
        user = User.objects.filter(phone=phone, phone_verified_at__isnull=True).first()
        if user:
            otp_code = _generate_otp()
            store_otp("register", phone, otp_code, ttl_seconds=300)
            dispatch_otp(phone, otp_code, "register")
            if settings.OTP_DEV_ECHO:
                resp["dev_otp"] = otp_code
        return Response(resp, status=status.HTTP_202_ACCEPTED)


class LoginView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        ip = get_client_ip(request) or "unknown"
        if not check_rate_limit("login_ip", ip, limit=20, window_seconds=60):
            raise RateLimitError("RATE_LIMITED", "Too many login requests. Please wait a minute.")

        ser = LoginSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        identifier = ser.validated_data["phone"].strip()
        password = ser.validated_data["password"]
        requested_shop_id = ser.validated_data.get("shop_id")
        totp_code = (ser.validated_data.get("totp_code") or "").strip()

        user = None
        if "@" in identifier:
            user = User.objects.filter(email__iexact=identifier).first()
        else:
            try:
                norm = normalize_phone(identifier)
                user = User.objects.filter(phone=norm).first()
            except Exception:
                user = None

        rl_key = user.phone if user else identifier
        if not check_rate_limit("login_phone", rl_key, limit=10, window_seconds=900):
            raise RateLimitError("RATE_LIMITED", "Too many login attempts. Please wait 15 minutes.")

        now = timezone.now()
        if user and user.locked_until and user.locked_until > now:
            _log_login_event(user.id, user.shop_id, False, "LOCKED", request)
            raise AccountLockedError(
                "ACCOUNT_LOCKED",
                "Account temporarily locked due to repeated failed attempts. Try again in 15 minutes.",
                details={"locked_until": user.locked_until.isoformat()},
            )

        if not user or not user.check_password(password):
            if user:
                user.failed_login_count = (user.failed_login_count or 0) + 1
                update_fields = ["failed_login_count", "updated_at"]
                if user.failed_login_count >= 5:
                    user.locked_until = now + timedelta(minutes=15)
                    user.failed_login_count = 0
                    update_fields.append("locked_until")
                user.save(update_fields=update_fields)
                _log_login_event(user.id, user.shop_id, False, "BAD_PASSWORD", request)
                if user.locked_until and user.locked_until > now:
                    raise AccountLockedError(
                        "ACCOUNT_LOCKED",
                        "Account temporarily locked due to repeated failed attempts. Try again in 15 minutes.",
                        details={"locked_until": user.locked_until.isoformat()},
                    )
            else:
                User().set_password("dummy-timing-equalizer-password")
            raise AppError("INVALID_CREDENTIALS", "Invalid phone or password.", status_code=401)

        if not user.is_active:
            raise AppError("INVALID_CREDENTIALS", "Invalid phone or password.", status_code=401)

        # Enforce TOTP 2FA if enabled (mandatory for PLATFORM_ADMIN)
        if user.is_2fa_enabled:
            if not totp_code:
                raise AppError("TOTP_REQUIRED", "Enter your 6-digit authenticator code.", status_code=401)
            if not user.totp_secret or not pyotp.TOTP(user.totp_secret).verify(totp_code, valid_window=1):
                raise AppError("INVALID_TOTP", "Invalid authenticator code.", status_code=401)

        user.failed_login_count = 0
        user.locked_until = None
        user.last_login_at = now
        user.save(update_fields=["failed_login_count", "locked_until", "last_login_at", "updated_at"])

        if user.role == User.Role.PLATFORM_ADMIN:
            allowed_ips = getattr(settings, "PLATFORM_ADMIN_ALLOWED_IPS", [])
            if allowed_ips and ip not in allowed_ips:
                raise AppError("IP_NOT_ALLOWED", "Admin login is restricted from this IP.", status_code=403)
            access_token, expires_in, _ = issue_access_token(user, None, "PLATFORM_ADMIN")
            raw_refresh, _ = create_refresh_token_record(user, None, request)
            payload = build_auth_response_payload(user, None, "PLATFORM_ADMIN", access_token, expires_in)
            response = Response(payload, status=status.HTTP_200_OK)
            set_refresh_cookie(response, raw_refresh)
            return response

        membership_qs = ShopMembership.objects.select_related("shop", "shop__plan").filter(
            user=user, is_active=True
        )
        if requested_shop_id:
            membership = membership_qs.filter(shop_id=requested_shop_id).first()
        else:
            membership = (
                membership_qs.filter(shop__status=Shop.Status.ACTIVE)
                .order_by("-is_default", "created_at")
                .first()
            )
            if not membership:
                membership = membership_qs.order_by("-is_default", "created_at").first()

        if not membership:
            raise AppError("SHOP_ACCESS_REVOKED", "No shop assigned to this account.", status_code=403)

        shop = membership.shop
        if shop.status == Shop.Status.PENDING:
            raise AppError(
                "SHOP_PENDING_OTP",
                "Please verify your phone OTP to activate this shop.",
                status_code=403,
            )
        if shop.status != Shop.Status.ACTIVE:
            raise AppError("SHOP_SUSPENDED", f"This shop is currently {shop.status.lower()}.", status_code=403)

        access_token, expires_in, _ = issue_access_token(user, shop, membership.role)
        raw_refresh, _ = create_refresh_token_record(user, shop, request)
        _log_login_event(user.id, shop.id, True, "OK", request)

        payload = build_auth_response_payload(user, shop, membership.role, access_token, expires_in)
        response = Response(payload, status=status.HTTP_200_OK)
        set_refresh_cookie(response, raw_refresh)
        return response


class TwoFASetupView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        user = request.user
        if user.is_2fa_enabled:
            raise AppError("ALREADY_ENABLED", "2FA is already enabled on this account.", status_code=400)
        secret = pyotp.random_base32()
        user.totp_secret = secret
        user.save(update_fields=["totp_secret", "updated_at"])
        uri = pyotp.TOTP(secret).provisioning_uri(name=user.phone, issuer_name="Angadi Khata")
        return Response({"secret": secret, "provisioning_uri": uri})


class TwoFAVerifyView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        code = (request.data.get("totp_code") or "").strip()
        user = request.user
        if not user.totp_secret:
            raise AppError("NO_2FA_SECRET", "Start 2FA setup first.", status_code=400)
        if not pyotp.TOTP(user.totp_secret).verify(code, valid_window=1):
            raise AppError("INVALID_TOTP", "Invalid authenticator code.", status_code=400)
        user.is_2fa_enabled = True
        user.save(update_fields=["is_2fa_enabled", "updated_at"])
        return Response({"is_2fa_enabled": True})


class TwoFADisableView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        user = request.user
        if user.role == User.Role.PLATFORM_ADMIN:
            raise AppError("FORBIDDEN", "2FA is mandatory for platform admins.", status_code=403)
        password = request.data.get("password") or ""
        if not user.check_password(password):
            raise AppError("INVALID_PASSWORD", "Invalid password.", status_code=400)
        user.is_2fa_enabled = False
        user.totp_secret = ""
        user.save(update_fields=["is_2fa_enabled", "totp_secret", "updated_at"])
        return Response({"is_2fa_enabled": False})


class RefreshTokenView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        if request.headers.get("X-Requested-With") not in ("XMLHttpRequest", "AngadiSPA"):
            raise AppError("CSRF_HEADER_REQUIRED", "Missing X-Requested-With header.", status_code=403)

        raw_token = request.COOKIES.get("angadi_refresh")
        new_raw, _user, _shop, _role, payload = rotate_refresh_token(raw_token, request)
        response = Response(payload, status=status.HTTP_200_OK)
        set_refresh_cookie(response, new_raw)
        return response


class LogoutView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        raw_token = request.COOKIES.get("angadi_refresh")
        if raw_token:
            RefreshToken.objects.filter(token_hash=hash_refresh_token(raw_token), revoked_at__isnull=True).update(
                revoked_at=timezone.now()
            )
        revoke_current_access_token(request)
        response = Response(status=status.HTTP_204_NO_CONTENT)
        clear_refresh_cookie(response)
        return response


class LogoutAllView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        now = timezone.now()
        RefreshToken.objects.filter(user=request.user, revoked_at__isnull=True).update(revoked_at=now)
        request.user.password_changed_at = now
        request.user.save(update_fields=["password_changed_at", "updated_at"])
        revoke_current_access_token(request)
        response = Response(status=status.HTTP_204_NO_CONTENT)
        clear_refresh_cookie(response)
        return response


class ChangePasswordView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        ser = ChangePasswordSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        user = request.user
        if not user.check_password(ser.validated_data["old_password"]):
            raise AppError("INVALID_PASSWORD", "Current password is incorrect.", status_code=400)

        now = timezone.now()
        user.set_password(ser.validated_data["new_password"])
        user.must_change_password = False
        user.save(update_fields=["password_hash", "password_changed_at", "must_change_password", "updated_at"])

        RefreshToken.objects.filter(user=user, revoked_at__isnull=True).update(revoked_at=now)
        revoke_current_access_token(request)
        response = Response(status=status.HTTP_204_NO_CONTENT)
        clear_refresh_cookie(response)
        return response


class ForgotPasswordView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        ip = get_client_ip(request) or "unknown"
        if not check_rate_limit("forgot_ip", ip, limit=20, window_seconds=60):
            raise RateLimitError("RATE_LIMITED", "Too many requests.")

        ser = ForgotPasswordSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        phone = ser.validated_data["phone"]
        resp = {"message": "If an account exists for this phone, a reset OTP has been sent."}
        user = User.objects.filter(phone=phone, is_active=True).first()
        if user:
            otp_code = _generate_otp()
            store_otp("reset", phone, otp_code, ttl_seconds=300)
            dispatch_otp(phone, otp_code, "reset")
            if settings.OTP_DEV_ECHO:
                resp["dev_otp"] = otp_code
        return Response(resp, status=status.HTTP_202_ACCEPTED)


class ResetPasswordView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        ser = ResetPasswordSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        phone = ser.validated_data["phone"]
        ok, code = verify_otp_code("reset", phone, ser.validated_data["otp"])
        if not ok:
            raise AppError(code, "Invalid or expired OTP.", status_code=400)

        user = User.objects.filter(phone=phone, is_active=True).first()
        if not user:
            raise AppError("OTP_INVALID", "Invalid or expired OTP.", status_code=400)

        now = timezone.now()
        user.set_password(ser.validated_data["new_password"])
        user.failed_login_count = 0
        user.locked_until = None
        user.must_change_password = False
        user.save(
            update_fields=[
                "password_hash",
                "password_changed_at",
                "failed_login_count",
                "locked_until",
                "must_change_password",
                "updated_at",
            ]
        )
        RefreshToken.objects.filter(user=user, revoked_at__isnull=True).update(revoked_at=now)
        return Response(status=status.HTTP_204_NO_CONTENT)


class MeView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        shop = getattr(request, "shop", None)
        role = getattr(request, "user_role", request.user.role)
        return Response(
            {
                "user": {**UserSummarySerializer(request.user).data, "role": role},
                "shop": ShopSerializer(shop).data if shop else None,
                "shops": get_user_shops_payload(request.user, shop.id if shop else None),
                "permissions": permissions_for_role(role),
            }
        )


class SessionsView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        raw_token = request.COOKIES.get("angadi_refresh")
        current_hash = hash_refresh_token(raw_token) if raw_token else None
        tokens = RefreshToken.objects.filter(
            user=request.user,
            revoked_at__isnull=True,
            replaced_at__isnull=True,
            expires_at__gt=timezone.now(),
        ).order_by("-created_at")
        return Response(
            [
                {
                    "id": str(t.id),
                    "shop_id": str(t.shop_id) if t.shop_id else None,
                    "ip": t.ip,
                    "user_agent": t.user_agent,
                    "created_at": t.created_at.isoformat(),
                    "current": t.token_hash == current_hash,
                }
                for t in tokens
            ]
        )


class SessionDetailView(APIView):
    permission_classes = [IsAuthenticated]

    def delete(self, request, session_id):
        rt = RefreshToken.objects.filter(id=session_id, user=request.user, revoked_at__isnull=True).first()
        if not rt:
            raise ResourceNotFoundError("NOT_FOUND", "Session not found.")
        rt.revoked_at = timezone.now()
        rt.save(update_fields=["revoked_at"])
        return Response(status=status.HTTP_204_NO_CONTENT)


class MyShopsView(APIView):
    permission_classes = [IsShopUser]

    def get(self, request):
        from django.db.models import Count, Sum
        from apps.ledger.models import Customer

        memberships = (
            ShopMembership.objects.select_related("shop", "shop__plan")
            .filter(user=request.user, is_active=True, shop__status=Shop.Status.ACTIVE)
            .order_by("-is_default", "created_at")
        )
        results = []
        for m in memberships:
            agg = Customer.all_tenants.filter(
                shop_id=m.shop_id, deleted_at__isnull=True, is_active=True
            ).aggregate(total_outstanding=Sum("current_balance"), customer_count=Count("id"))
            results.append(
                {
                    "id": str(m.shop.id),
                    "name": m.shop.name,
                    "city": m.shop.city,
                    "phone": m.shop.phone,
                    "role": m.role,
                    "is_default": m.is_default,
                    "is_current": str(m.shop_id) == str(request.shop_id),
                    "ledger_window_months": m.shop.ledger_window_months,
                    "customer_count": agg["customer_count"] or 0,
                    "total_outstanding": f"{(agg['total_outstanding'] or 0):.2f}",
                }
            )
        return Response({"shops": results})

    def post(self, request):
        if request.user_role != "OWNER":
            raise AppError("FORBIDDEN", "Only an owner can create additional shops.", status_code=403)
        ser = CreateAdditionalShopSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        data = ser.validated_data

        with transaction.atomic():
            plan = ensure_default_plans()
            new_shop = Shop.objects.create(
                name=data["name"].strip(),
                owner_name=request.user.full_name,
                phone=data.get("phone") or request.user.phone,
                email=request.user.email,
                address=data.get("address", "").strip(),
                city=data.get("city", "").strip(),
                state=data.get("state", "").strip(),
                pincode=data.get("pincode", "").strip(),
                gstin=data.get("gstin", "").strip(),
                ledger_window_months=data.get("ledger_window_months", 3),
                plan=plan,
                status=Shop.Status.ACTIVE,
            )
            ShopMembership.objects.create(
                user=request.user,
                shop=new_shop,
                role=ShopMembership.Role.OWNER,
                is_default=False,
                is_active=True,
            )

        write_audit_log(
            shop_id=new_shop.id,
            user_id=request.user.id,
            role="OWNER",
            action="ADDITIONAL_SHOP_CREATED",
            entity_type="shop",
            entity_id=new_shop.id,
            after={"name": new_shop.name},
            ip=get_client_ip(request),
            user_agent=get_user_agent(request),
            request_id=getattr(request, "request_id", None),
        )
        return Response(
            {
                "shop": ShopSerializer(new_shop).data,
                "shops": get_user_shops_payload(request.user, request.shop_id),
            },
            status=status.HTTP_201_CREATED,
        )


class SwitchShopView(APIView):
    permission_classes = [IsShopUser]

    def post(self, request):
        ser = SwitchShopSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        target_shop_id = ser.validated_data["shop_id"]

        membership = (
            ShopMembership.objects.select_related("shop", "shop__plan")
            .filter(
                user=request.user,
                shop_id=target_shop_id,
                is_active=True,
                shop__status=Shop.Status.ACTIVE,
            )
            .first()
        )
        if not membership:
            raise ResourceNotFoundError("NOT_FOUND", "Shop not found or access denied.")

        raw_token = request.COOKIES.get("angadi_refresh")
        if raw_token:
            RefreshToken.objects.filter(
                token_hash=hash_refresh_token(raw_token), revoked_at__isnull=True
            ).update(revoked_at=timezone.now())
        revoke_current_access_token(request)

        new_shop = membership.shop
        access_token, expires_in, _ = issue_access_token(request.user, new_shop, membership.role)
        new_refresh, _ = create_refresh_token_record(request.user, new_shop, request)
        payload = build_auth_response_payload(
            request.user, new_shop, membership.role, access_token, expires_in
        )
        response = Response(payload, status=status.HTTP_200_OK)
        set_refresh_cookie(response, new_refresh)
        return response


class ShopProfileView(APIView):
    def get_permissions(self):
        if self.request.method == "PATCH":
            return [IsShopOwner()]
        return [IsShopUser()]

    def get(self, request):
        return Response(ShopSerializer(request.shop).data)

    def patch(self, request):
        shop = request.shop
        old_window = shop.ledger_window_months
        before = ShopSerializer(shop).data
        ser = ShopSerializer(shop, data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        ser.save()

        if shop.ledger_window_months != old_window:
            from apps.ledger.models import Customer, LedgerSyncQueue

            customer_ids = list(
                Customer.objects.filter(shop_id=shop.id, deleted_at__isnull=True).values_list("id", flat=True)
            )
            LedgerSyncQueue.objects.bulk_create(
                [
                    LedgerSyncQueue(
                        shop_id=shop.id,
                        customer_id=cid,
                        reason=LedgerSyncQueue.Reason.MANUAL,
                    )
                    for cid in customer_ids
                ]
            )

        after = ShopSerializer(shop).data
        write_audit_log(
            shop_id=shop.id,
            user_id=request.user.id,
            role=request.user_role,
            action="SHOP_UPDATED",
            entity_type="shop",
            entity_id=shop.id,
            before=before,
            after=after,
            ip=get_client_ip(request),
            user_agent=get_user_agent(request),
            request_id=getattr(request, "request_id", None),
        )
        return Response(after)


class ShopSettingsView(APIView):
    def get_permissions(self):
        if self.request.method == "PATCH":
            return [IsShopOwner()]
        return [IsShopUser()]

    def get(self, request):
        return Response(get_shop_cosmetic_settings(request.shop_id))

    def patch(self, request):
        updated = update_shop_cosmetic_settings(request.shop_id, request.data, request.user, request)
        return Response(updated)


class StaffListCreateView(APIView):
    permission_classes = [IsShopOwner]

    def get(self, request):
        qs = (
            ShopMembership.objects.select_related("user")
            .filter(shop_id=request.shop_id, role=ShopMembership.Role.STAFF)
            .order_by("-created_at")
        )
        is_active_param = request.query_params.get("is_active")
        if is_active_param in ("true", "false"):
            qs = qs.filter(is_active=(is_active_param == "true"))
        items = [
            {
                "id": str(m.user.id),
                "full_name": m.user.full_name,
                "phone": m.user.phone,
                "email": m.user.email,
                "role": m.role,
                "is_active": m.is_active and m.user.is_active,
                "last_login_at": m.user.last_login_at.isoformat() if m.user.last_login_at else None,
                "created_at": m.created_at.isoformat(),
            }
            for m in qs
        ]
        return Response({"results": items, "count": len(items)})

    def post(self, request):
        plan = request.shop.plan
        if plan.max_staff is not None:
            current_staff = ShopMembership.objects.filter(
                shop_id=request.shop_id, role=ShopMembership.Role.STAFF, is_active=True
            ).count()
            if current_staff >= plan.max_staff:
                raise BusinessRuleError(
                    "PLAN_LIMIT_REACHED",
                    f"Your {plan.name} plan allows up to {plan.max_staff} active staff accounts.",
                )

        ser = StaffCreateSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        data = ser.validated_data
        phone = data["phone"]

        if User.objects.filter(phone=phone).exists():
            raise AppError("PHONE_EXISTS", "A user with this phone already exists.", status_code=409)

        with transaction.atomic():
            staff_user = User(
                shop=request.shop,
                full_name=data["full_name"].strip(),
                phone=phone,
                email=data.get("email") or None,
                role=User.Role.STAFF,
                phone_verified_at=timezone.now(),
            )
            staff_user.set_password(data["password"])
            staff_user.save()

            ShopMembership.objects.create(
                user=staff_user,
                shop=request.shop,
                role=ShopMembership.Role.STAFF,
                is_default=True,
                is_active=True,
            )

        write_audit_log(
            shop_id=request.shop_id,
            user_id=request.user.id,
            role=request.user_role,
            action="STAFF_CREATED",
            entity_type="user",
            entity_id=staff_user.id,
            after={"full_name": staff_user.full_name, "phone": staff_user.phone},
            ip=get_client_ip(request),
            user_agent=get_user_agent(request),
            request_id=getattr(request, "request_id", None),
        )
        return Response(
            {
                "id": str(staff_user.id),
                "full_name": staff_user.full_name,
                "phone": staff_user.phone,
                "email": staff_user.email,
                "role": "STAFF",
                "is_active": True,
            },
            status=status.HTTP_201_CREATED,
        )


def _get_staff_membership(shop_id, staff_id):
    membership = (
        ShopMembership.objects.select_related("user")
        .filter(shop_id=shop_id, user_id=staff_id, role=ShopMembership.Role.STAFF)
        .first()
    )
    if not membership:
        raise ResourceNotFoundError("NOT_FOUND", "Staff member not found.")
    return membership


class StaffDetailView(APIView):
    permission_classes = [IsShopOwner]

    def get(self, request, staff_id):
        m = _get_staff_membership(request.shop_id, staff_id)
        return Response(
            {
                "id": str(m.user.id),
                "full_name": m.user.full_name,
                "phone": m.user.phone,
                "email": m.user.email,
                "role": m.role,
                "is_active": m.is_active and m.user.is_active,
                "last_login_at": m.user.last_login_at.isoformat() if m.user.last_login_at else None,
            }
        )

    def patch(self, request, staff_id):
        m = _get_staff_membership(request.shop_id, staff_id)
        ser = StaffUpdateSerializer(data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        if "full_name" in ser.validated_data:
            m.user.full_name = ser.validated_data["full_name"].strip()
        if "email" in ser.validated_data:
            m.user.email = ser.validated_data["email"] or None
        m.user.save()
        return Response(
            {
                "id": str(m.user.id),
                "full_name": m.user.full_name,
                "phone": m.user.phone,
                "email": m.user.email,
                "role": m.role,
                "is_active": m.is_active and m.user.is_active,
            }
        )


class StaffDeactivateView(APIView):
    permission_classes = [IsShopOwner]

    def post(self, request, staff_id):
        m = _get_staff_membership(request.shop_id, staff_id)
        now = timezone.now()
        m.is_active = False
        m.save(update_fields=["is_active"])
        RefreshToken.objects.filter(user=m.user, shop_id=request.shop_id, revoked_at__isnull=True).update(
            revoked_at=now
        )
        m.user.password_changed_at = now
        m.user.save(update_fields=["password_changed_at", "updated_at"])
        return Response({"id": str(m.user.id), "is_active": False})


class StaffActivateView(APIView):
    permission_classes = [IsShopOwner]

    def post(self, request, staff_id):
        m = _get_staff_membership(request.shop_id, staff_id)
        m.is_active = True
        m.save(update_fields=["is_active"])
        if not m.user.is_active:
            m.user.is_active = True
            m.user.save(update_fields=["is_active", "updated_at"])
        return Response({"id": str(m.user.id), "is_active": True})


class StaffResetPasswordView(APIView):
    permission_classes = [IsShopOwner]

    def post(self, request, staff_id):
        m = _get_staff_membership(request.shop_id, staff_id)
        ser = StaffResetPasswordSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        m.user.set_password(ser.validated_data["new_password"])
        m.user.must_change_password = True
        m.user.save(update_fields=["password_hash", "password_changed_at", "must_change_password", "updated_at"])
        RefreshToken.objects.filter(user=m.user, revoked_at__isnull=True).update(revoked_at=timezone.now())
        return Response(status=status.HTTP_204_NO_CONTENT)
