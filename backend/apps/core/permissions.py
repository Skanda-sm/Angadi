from django.conf import settings
from rest_framework.permissions import BasePermission

from apps.core.network import get_client_ip
from config.exceptions import AppError


class IsShopUser(BasePermission):
    """Any authenticated OWNER or STAFF inside an active shop context."""

    def has_permission(self, request, view):
        if not (
            request.user
            and getattr(request.user, "is_authenticated", False)
            and getattr(request, "shop_id", None)
            and getattr(request, "user_role", None) in ("OWNER", "STAFF")
        ):
            return False
        if getattr(request.user, "must_change_password", False):
            raise AppError(
                "PASSWORD_CHANGE_REQUIRED",
                "You must change your temporary password before accessing shop data.",
                status_code=403,
            )
        return True


class IsShopOwner(BasePermission):
    """Only shop OWNER inside an active shop context."""

    def has_permission(self, request, view):
        if not (
            request.user
            and getattr(request.user, "is_authenticated", False)
            and getattr(request, "shop_id", None)
            and getattr(request, "user_role", None) == "OWNER"
        ):
            return False
        if getattr(request.user, "must_change_password", False):
            raise AppError(
                "PASSWORD_CHANGE_REQUIRED",
                "You must change your temporary password before accessing shop data.",
                status_code=403,
            )
        return True


class IsPlatformAdmin(BasePermission):
    """Platform-level operations only (IP allow-list + MFA enforced)."""

    def has_permission(self, request, view):
        if not (
            request.user
            and getattr(request.user, "is_authenticated", False)
            and getattr(request, "user_role", None) == "PLATFORM_ADMIN"
        ):
            return False

        allowed_ips = getattr(settings, "PLATFORM_ADMIN_ALLOWED_IPS", [])
        if allowed_ips:
            client_ip = get_client_ip(request)
            if client_ip not in allowed_ips:
                raise AppError(
                    "IP_NOT_ALLOWED",
                    "Platform admin access is restricted from this IP address.",
                    status_code=403,
                )

        if not getattr(request.user, "is_2fa_enabled", False):
            raise AppError(
                "MFA_REQUIRED",
                "Platform admin accounts must have TOTP 2FA enabled.",
                status_code=403,
            )
        return True
