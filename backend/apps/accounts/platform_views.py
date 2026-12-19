import json
from datetime import timedelta

from django.db.models import Q
from django.utils import timezone
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import Plan, RefreshToken, Shop, ShopMembership, User
from apps.core.clients import cache_get, write_audit_log
from apps.core.network import get_client_ip, get_user_agent
from apps.core.permissions import IsPlatformAdmin
from apps.ledger.models import Customer, LedgerSyncQueue, Transaction
from config.exceptions import ResourceNotFoundError


def _serialize_platform_shop(shop: Shop) -> dict:
    # Counts only — zero customer PII or money figures
    customer_count = Customer.all_tenants.filter(shop_id=shop.id, deleted_at__isnull=True).count()
    staff_count = ShopMembership.objects.filter(
        shop_id=shop.id, role=ShopMembership.Role.STAFF, is_active=True
    ).count()
    return {
        "id": str(shop.id),
        "name": shop.name,
        "city": shop.city,
        "status": shop.status,
        "plan_id": str(shop.plan_id),
        "plan_name": shop.plan.name,
        "customer_count": customer_count,
        "staff_count": staff_count,
        "ledger_window_months": shop.ledger_window_months,
        "created_at": shop.created_at.isoformat(),
    }


class PlatformShopsListView(APIView):
    permission_classes = [IsPlatformAdmin]

    def get(self, request):
        qs = Shop.objects.select_related("plan").order_by("-created_at")
        if request.query_params.get("status"):
            qs = qs.filter(status=request.query_params["status"].upper())
        q = (request.query_params.get("q") or "").strip()
        if q:
            qs = qs.filter(Q(name__icontains=q) | Q(city__icontains=q))
        page = max(1, int(request.query_params.get("page", 1)))
        page_size = min(100, max(1, int(request.query_params.get("page_size", 25))))
        total = qs.count()
        items = [_serialize_platform_shop(s) for s in qs[(page - 1) * page_size : page * page_size]]
        return Response({"results": items, "count": total, "page": page, "page_size": page_size})


class PlatformShopDetailView(APIView):
    permission_classes = [IsPlatformAdmin]

    def get(self, request, shop_id):
        shop = Shop.objects.select_related("plan").filter(id=shop_id).first()
        if not shop:
            raise ResourceNotFoundError("NOT_FOUND", "Shop not found.")
        return Response(_serialize_platform_shop(shop))


class PlatformShopSuspendView(APIView):
    permission_classes = [IsPlatformAdmin]

    def post(self, request, shop_id):
        shop = Shop.objects.select_related("plan").filter(id=shop_id).first()
        if not shop:
            raise ResourceNotFoundError("NOT_FOUND", "Shop not found.")
        shop.status = Shop.Status.SUSPENDED
        shop.save(update_fields=["status", "updated_at"])
        RefreshToken.objects.filter(shop_id=shop.id, revoked_at__isnull=True).update(
            revoked_at=timezone.now()
        )
        write_audit_log(
            shop_id=shop.id,
            user_id=request.user.id,
            role="PLATFORM_ADMIN",
            action="PLATFORM_SHOP_SUSPENDED",
            entity_type="shop",
            entity_id=shop.id,
            after={"reason": request.data.get("reason", "")},
            ip=get_client_ip(request),
            user_agent=get_user_agent(request),
            request_id=getattr(request, "request_id", None),
        )
        return Response(_serialize_platform_shop(shop))


class PlatformShopActivateView(APIView):
    permission_classes = [IsPlatformAdmin]

    def post(self, request, shop_id):
        shop = Shop.objects.select_related("plan").filter(id=shop_id).first()
        if not shop:
            raise ResourceNotFoundError("NOT_FOUND", "Shop not found.")
        shop.status = Shop.Status.ACTIVE
        shop.save(update_fields=["status", "updated_at"])
        return Response(_serialize_platform_shop(shop))


class PlatformShopPlanView(APIView):
    permission_classes = [IsPlatformAdmin]

    def patch(self, request, shop_id):
        shop = Shop.objects.select_related("plan").filter(id=shop_id).first()
        if not shop:
            raise ResourceNotFoundError("NOT_FOUND", "Shop not found.")
        plan_id = request.data.get("plan_id")
        plan = Plan.objects.filter(id=plan_id).first()
        if not plan:
            raise ResourceNotFoundError("NOT_FOUND", "Plan not found.")
        shop.plan = plan
        shop.save(update_fields=["plan", "updated_at"])
        return Response(_serialize_platform_shop(shop))


class PlatformMetricsView(APIView):
    permission_classes = [IsPlatformAdmin]

    def get(self, request):
        today_start = timezone.now().replace(hour=0, minute=0, second=0, microsecond=0)
        recent_raw = cache_get("ops:alerts:recent")
        alerts = json.loads(recent_raw) if recent_raw else []
        return Response(
            {
                "shops": Shop.objects.count(),
                "active_shops": Shop.objects.filter(status=Shop.Status.ACTIVE).count(),
                "active_users": User.objects.filter(is_active=True).count(),
                "txns_today": Transaction.all_tenants.filter(created_at__gte=today_start).count(),
                "sync_queue_pending": LedgerSyncQueue.all_tenants.filter(processed_at__isnull=True).count(),
                "recent_alerts": alerts[:20],
            }
        )


class PlatformShopLedgerRebuildView(APIView):
    permission_classes = [IsPlatformAdmin]

    def post(self, request, shop_id):
        shop = Shop.objects.filter(id=shop_id).first()
        if not shop:
            raise ResourceNotFoundError("NOT_FOUND", "Shop not found.")
        cust_ids = list(
            Customer.all_tenants.filter(shop_id=shop.id, deleted_at__isnull=True).values_list("id", flat=True)
        )
        LedgerSyncQueue.all_tenants.bulk_create(
            [
                LedgerSyncQueue(
                    shop_id=shop.id,
                    customer_id=cid,
                    reason=LedgerSyncQueue.Reason.MANUAL,
                )
                for cid in cust_ids
            ]
        )
        return Response({"shop_id": str(shop.id), "queued_customers": len(cust_ids)}, status=status.HTTP_202_ACCEPTED)
