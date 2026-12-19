import contextvars
from contextlib import contextmanager
from uuid import UUID

from django.db import connection, models

_current_shop_id = contextvars.ContextVar("angadi_current_shop_id", default=None)
_strict_tenant_mode = contextvars.ContextVar("angadi_strict_tenant_mode", default=False)


def get_current_shop_id():
    return _current_shop_id.get()


def set_current_shop_id(shop_id):
    if shop_id is None:
        _current_shop_id.set(None)
        return None
    val = str(UUID(str(shop_id)))
    _current_shop_id.set(val)
    return val


def clear_current_shop_id():
    _current_shop_id.set(None)
    _strict_tenant_mode.set(False)


def set_strict_tenant_mode(enabled: bool):
    _strict_tenant_mode.set(bool(enabled))


def set_pg_local_shop(shop_id):
    """Set PostgreSQL transaction-local tenant variable for RLS policies."""
    if connection.vendor != "postgresql" or shop_id is None:
        return
    clean_id = str(UUID(str(shop_id)))
    with connection.cursor() as cursor:
        cursor.execute("SELECT set_config('app.current_shop', %s, true)", [clean_id])


@contextmanager
def shop_tenant_context(shop_id, strict=True):
    """Context manager for scoped per-shop execution (requests & background jobs)."""
    prev_shop = _current_shop_id.get()
    prev_strict = _strict_tenant_mode.get()
    try:
        clean_id = set_current_shop_id(shop_id)
        _strict_tenant_mode.set(strict)
        set_pg_local_shop(clean_id)
        yield clean_id
    finally:
        _current_shop_id.set(prev_shop)
        _strict_tenant_mode.set(prev_strict)
        if connection.vendor == "postgresql" and prev_shop is not None:
            set_pg_local_shop(prev_shop)


class TenantQuerySet(models.QuerySet):
    pass


class TenantManager(models.Manager):
    """Default manager that automatically scopes queries to the active tenant shop_id."""

    def get_queryset(self):
        qs = super().get_queryset()
        shop_id = get_current_shop_id()
        if shop_id is not None:
            return qs.filter(shop_id=shop_id)
        if _strict_tenant_mode.get():
            return qs.none()
        return qs
