from datetime import datetime, timezone

import jwt
from django.conf import settings
from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import AuthenticationFailed

from apps.core.clients import is_jti_denied
from apps.core.tenant import set_current_shop_id, set_pg_local_shop, set_strict_tenant_mode


class AngadiJWTAuthentication(BaseAuthentication):
    keyword = "Bearer"

    def authenticate(self, request):
        auth_header = request.headers.get("Authorization")
        if not auth_header:
            return None

        parts = auth_header.split()
        if len(parts) != 2 or parts[0] != self.keyword:
            raise AuthenticationFailed("Invalid authorization header.", code="INVALID_TOKEN")

        raw_token = parts[1]
        try:
            # Verify header alg explicitly so 'none' or mismatched algorithms are always rejected
            unverified_header = jwt.get_unverified_header(raw_token)
            if unverified_header.get("alg") != settings.JWT_ALGORITHM:
                raise AuthenticationFailed("Unsupported token algorithm.", code="INVALID_TOKEN")

            payload = jwt.decode(
                raw_token,
                settings.JWT_SIGNING_KEY,
                algorithms=[settings.JWT_ALGORITHM],
                audience=settings.JWT_AUDIENCE,
                issuer=settings.JWT_ISSUER,
                options={"require": ["sub", "jti", "exp", "iat", "iss", "aud", "role"]},
            )
        except jwt.ExpiredSignatureError:
            raise AuthenticationFailed("Access token expired.", code="TOKEN_EXPIRED")
        except jwt.InvalidTokenError:
            raise AuthenticationFailed("Invalid access token.", code="INVALID_TOKEN")

        jti = payload.get("jti")
        if not jti or is_jti_denied(jti):
            raise AuthenticationFailed("Token has been revoked.", code="TOKEN_REVOKED")

        from apps.accounts.models import Shop, ShopMembership, User

        try:
            user = User.objects.get(id=payload["sub"])
        except (User.DoesNotExist, ValueError):
            raise AuthenticationFailed("User not found.", code="INVALID_TOKEN")

        if not user.is_active:
            raise AuthenticationFailed("User account is disabled.", code="ACCOUNT_DISABLED")

        # Reject tokens issued before password change
        iat_dt = datetime.fromtimestamp(int(payload["iat"]), tz=timezone.utc)
        if user.password_changed_at and iat_dt < user.password_changed_at.replace(microsecond=0):
            raise AuthenticationFailed("Token invalidated by password change.", code="TOKEN_REVOKED")

        role = payload.get("role")
        shop_id = payload.get("shop_id")

        if role == "PLATFORM_ADMIN":
            if user.role != "PLATFORM_ADMIN":
                raise AuthenticationFailed("Invalid admin token.", code="INVALID_TOKEN")
            request.shop_id = None
            request.shop = None
            request.user_role = "PLATFORM_ADMIN"
            request.jwt_payload = payload
            return (user, payload)

        if not shop_id:
            raise AuthenticationFailed("Missing shop scope in token.", code="INVALID_TOKEN")

        membership = (
            ShopMembership.objects.select_related("shop")
            .filter(user_id=user.id, shop_id=shop_id, is_active=True)
            .first()
        )
        if not membership:
            raise AuthenticationFailed("No active access to this shop.", code="SHOP_ACCESS_REVOKED")

        shop = membership.shop
        if shop.status != Shop.Status.ACTIVE:
            raise AuthenticationFailed(f"Shop is {shop.status.lower()}.", code="SHOP_INACTIVE")

        request.shop_id = str(shop.id)
        request.shop = shop
        request.user_role = membership.role
        request.jwt_payload = payload

        set_current_shop_id(shop.id)
        set_strict_tenant_mode(True)
        set_pg_local_shop(shop.id)
        return (user, payload)

    def authenticate_header(self, request):
        return self.keyword
