import hashlib
import json
import secrets
import uuid
from datetime import timedelta

import jwt
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import Plan, RefreshToken, Shop, ShopMembership, User
from apps.core.clients import cache_get, cache_set, deny_jti, get_mongo_db, invalidate_mongo, write_audit_log
from apps.core.network import get_client_ip, get_user_agent
from config.exceptions import AppError

DEFAULT_COSMETIC_SETTINGS = {
    "language": "en",
    "receipt_header": "",
    "receipt_footer": "Thank you for your business!",
    "voice_tts_enabled": True,
    "voice_lang": "en-IN",
    "inactivity_timeout_minutes": 30,
}


def hash_refresh_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def ensure_default_plans():
    defaults = [
        {"name": "Free", "max_customers": 500, "max_staff": 3, "max_txn_per_month": 5000, "price_monthly": "0.00"},
        {"name": "Basic", "max_customers": 2500, "max_staff": 10, "max_txn_per_month": 25000, "price_monthly": "299.00"},
        {"name": "Pro", "max_customers": None, "max_staff": None, "max_txn_per_month": None, "price_monthly": "799.00"},
    ]
    for item in defaults:
        Plan.objects.get_or_create(name=item["name"], defaults=item)
    return Plan.objects.get(name="Free")


def issue_access_token(user: User, shop: Shop | None, role: str) -> tuple[str, int, str]:
    now = timezone.now()
    jti = str(uuid.uuid4())
    ttl = settings.ACCESS_TOKEN_LIFETIME_SECONDS
    payload = {
        "sub": str(user.id),
        "shop_id": str(shop.id) if shop else None,
        "role": role,
        "jti": jti,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=ttl)).timestamp()),
        "iss": settings.JWT_ISSUER,
        "aud": settings.JWT_AUDIENCE,
    }
    token = jwt.encode(payload, settings.JWT_SIGNING_KEY, algorithm=settings.JWT_ALGORITHM)
    return token, ttl, jti


def create_refresh_token_record(user: User, shop: Shop | None, request, family_id=None) -> tuple[str, RefreshToken]:
    raw_token = secrets.token_urlsafe(40)
    token_hash = hash_refresh_token(raw_token)
    rt = RefreshToken.objects.create(
        user=user,
        shop=shop,
        token_hash=token_hash,
        family_id=family_id or uuid.uuid4(),
        expires_at=timezone.now() + timedelta(days=settings.REFRESH_TOKEN_LIFETIME_DAYS),
        ip=get_client_ip(request),
        user_agent=get_user_agent(request),
    )
    return raw_token, rt


def set_refresh_cookie(response, raw_token: str):
    response.set_cookie(
        key="angadi_refresh",
        value=raw_token,
        max_age=settings.REFRESH_TOKEN_LIFETIME_DAYS * 86400,
        httponly=True,
        secure=settings.COOKIE_SECURE,
        samesite="Strict",
        path="/api/v1/auth",
    )


def clear_refresh_cookie(response):
    response.delete_cookie(key="angadi_refresh", path="/api/v1/auth", samesite="Strict")


def permissions_for_role(role: str) -> list[str]:
    if role == "OWNER":
        return [
            "customers:read",
            "customers:write",
            "customers:archive",
            "ledger:credit",
            "ledger:payment",
            "ledger:adjustment",
            "ledger:reverse",
            "reports:basic",
            "reports:owner",
            "staff:manage",
            "shop:manage",
            "shops:multi",
        ]
    if role == "STAFF":
        return [
            "customers:read",
            "customers:write",
            "ledger:credit",
            "ledger:payment",
            "reports:basic",
        ]
    return ["platform:admin"]


def get_user_shops_payload(user: User, active_shop_id=None):
    memberships = (
        ShopMembership.objects.select_related("shop", "shop__plan")
        .filter(user=user, is_active=True, shop__status=Shop.Status.ACTIVE)
        .order_by("-is_default", "created_at")
    )
    return [
        {
            "id": str(m.shop.id),
            "name": m.shop.name,
            "city": m.shop.city,
            "role": m.role,
            "is_default": m.is_default,
            "is_current": str(m.shop.id) == str(active_shop_id) if active_shop_id else False,
            "ledger_window_months": m.shop.ledger_window_months,
        }
        for m in memberships
    ]


def build_auth_response_payload(user: User, shop: Shop | None, role: str, access_token: str, expires_in: int):
    from apps.accounts.serializers import ShopSerializer, UserSummarySerializer

    return {
        "access_token": access_token,
        "expires_in": expires_in,
        "user": {
            **UserSummarySerializer(user).data,
            "role": role,
        },
        "shop": ShopSerializer(shop).data if shop else None,
        "shops": get_user_shops_payload(user, shop.id if shop else None),
        "permissions": permissions_for_role(role),
    }


def rotate_refresh_token(raw_token: str, request):
    if not raw_token:
        raise AppError("UNAUTHORIZED", "Refresh token missing.", status_code=401)

    token_hash = hash_refresh_token(raw_token)
    with transaction.atomic():
        # No nullable outer joins inside select_for_update() (PostgreSQL compatibility)
        rt = RefreshToken.objects.select_for_update().filter(token_hash=token_hash).first()
        if not rt:
            raise AppError("INVALID_TOKEN", "Invalid refresh token.", status_code=401)

        user = User.objects.filter(id=rt.user_id).first()
        if not user or not user.is_active:
            raise AppError("ACCOUNT_DISABLED", "Account disabled.", status_code=401)

        shop = Shop.objects.select_related("plan").filter(id=rt.shop_id).first() if rt.shop_id else None

        now = timezone.now()
        if rt.revoked_at is not None or rt.expires_at <= now:
            raise AppError("TOKEN_EXPIRED", "Session expired. Please log in again.", status_code=401)

        if rt.replaced_at is not None:
            elapsed = (now - rt.replaced_at).total_seconds()
            same_client = (rt.ip == get_client_ip(request)) and (
                rt.user_agent == get_user_agent(request)
            )
            grace_raw = cache_get(f"grace:rt:{rt.id}")
            if elapsed <= settings.REFRESH_GRACE_SECONDS and same_client and grace_raw:
                cached = json.loads(grace_raw)
                return cached["new_raw"], user, shop, cached["role"], cached["payload"]

            RefreshToken.objects.filter(family_id=rt.family_id, revoked_at__isnull=True).update(
                revoked_at=now
            )
            raise AppError(
                "TOKEN_REUSE_DETECTED",
                "Session invalidated for security. Please log in again.",
                status_code=401,
            )

        if shop is None and user.role != User.Role.PLATFORM_ADMIN:
            membership = (
                ShopMembership.objects.select_related("shop", "shop__plan")
                .filter(user=user, is_active=True, shop__status=Shop.Status.ACTIVE)
                .order_by("-is_default", "created_at")
                .first()
            )
            shop = membership.shop if membership else None

        role = user.role
        if shop is not None:
            membership = ShopMembership.objects.filter(
                user=user, shop=shop, is_active=True
            ).first()
            if not membership or shop.status != Shop.Status.ACTIVE:
                raise AppError("SHOP_ACCESS_REVOKED", "Shop access revoked.", status_code=401)
            role = membership.role

        new_raw, new_rt = create_refresh_token_record(user, shop, request, family_id=rt.family_id)
        rt.replaced_at = now
        rt.replaced_by_id = new_rt.id
        rt.save(update_fields=["replaced_at", "replaced_by_id"])

        access_token, expires_in, _ = issue_access_token(user, shop, role)
        payload = build_auth_response_payload(user, shop, role, access_token, expires_in)

        cache_set(
            f"grace:rt:{rt.id}",
            json.dumps({"new_raw": new_raw, "role": role, "payload": payload}),
            ttl_seconds=settings.REFRESH_GRACE_SECONDS,
        )
        return new_raw, user, shop, role, payload


def revoke_current_access_token(request):
    jwt_payload = getattr(request, "jwt_payload", None)
    if jwt_payload and jwt_payload.get("jti") and jwt_payload.get("exp"):
        remaining = int(jwt_payload["exp"] - timezone.now().timestamp())
        if remaining > 0:
            deny_jti(jwt_payload["jti"], remaining)


def cleanup_expired_refresh_tokens() -> int:
    cutoff = timezone.now() - timedelta(days=30)
    deleted_count, _ = RefreshToken.objects.filter(expires_at__lt=cutoff).delete()
    return deleted_count


def get_shop_cosmetic_settings(shop_id: str) -> dict:
    db = get_mongo_db()
    if db is not None:
        try:
            doc = db.shop_settings.find_one({"shop_id": str(shop_id)}, {"_id": 0, "shop_id": 0})
            if doc:
                return {**DEFAULT_COSMETIC_SETTINGS, **doc}
        except Exception:
            invalidate_mongo()
    cached = cache_get(f"shop:{shop_id}:cosmetic_settings")
    if cached:
        return {**DEFAULT_COSMETIC_SETTINGS, **json.loads(cached)}
    return dict(DEFAULT_COSMETIC_SETTINGS)


def update_shop_cosmetic_settings(shop_id: str, updates: dict, user, request) -> dict:
    current = get_shop_cosmetic_settings(shop_id)
    allowed_keys = set(DEFAULT_COSMETIC_SETTINGS.keys()) | {"custom_customer_fields", "reminder_templates"}
    clean_updates = {k: v for k, v in updates.items() if k in allowed_keys}
    merged = {**current, **clean_updates}

    db = get_mongo_db()
    if db is not None:
        try:
            db.shop_settings.update_one(
                {"shop_id": str(shop_id)},
                {"$set": {"shop_id": str(shop_id), **merged}},
                upsert=True,
            )
        except Exception:
            invalidate_mongo()
    cache_set(f"shop:{shop_id}:cosmetic_settings", json.dumps(merged), ttl_seconds=86400 * 30)
    write_audit_log(
        shop_id=shop_id,
        user_id=user.id,
        role=getattr(request, "user_role", user.role),
        action="SHOP_SETTINGS_UPDATED",
        entity_type="shop_settings",
        entity_id=shop_id,
        before=current,
        after=merged,
        ip=get_client_ip(request),
        user_agent=get_user_agent(request),
        request_id=getattr(request, "request_id", None),
    )
    return merged
