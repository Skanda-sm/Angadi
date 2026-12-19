import json

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import Plan, RefreshToken, Shop, ShopMembership, User
from apps.accounts.serializers import normalize_phone, validate_strong_password
from apps.accounts.services import ensure_default_plans
from apps.core.clients import cache_get, write_audit_log
from apps.core.network import get_client_ip, get_user_agent
from apps.core.permissions import IsPlatformAdmin
from apps.ledger.models import Customer, LedgerSyncQueue, Transaction
from config.exceptions import AppError, ResourceNotFoundError


def _serialize_platform_shop(shop: Shop) -> dict:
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


def _serialize_platform_owner(owner: User) -> dict:
    memberships = (
        ShopMembership.objects.select_related("shop", "shop__plan")
        .filter(user=owner, role=ShopMembership.Role.OWNER)
        .order_by("-is_default", "created_at")
    )
    return {
        "id": str(owner.id),
        "full_name": owner.full_name,
        "phone": owner.phone,
        "email": owner.email,
        "is_active": owner.is_active,
        "is_2fa_enabled": owner.is_2fa_enabled,
        "must_change_password": owner.must_change_password,
        "last_login_at": owner.last_login_at.isoformat() if owner.last_login_at else None,
        "created_at": owner.created_at.isoformat(),
        "shops": [_serialize_platform_shop(m.shop) for m in memberships],
    }


class PlatformPlansListView(APIView):
    permission_classes = [IsPlatformAdmin]

    def get(self, request):
        ensure_default_plans()
        plans = Plan.objects.order_by("price_monthly", "name")
        return Response(
            {
                "results": [
                    {
                        "id": str(p.id),
                        "name": p.name,
                        "max_customers": p.max_customers,
                        "max_staff": p.max_staff,
                        "max_txn_per_month": p.max_txn_per_month,
                        "price_monthly": f"{p.price_monthly:.2f}",
                    }
                    for p in plans
                ]
            }
        )


class PlatformOwnersListCreateView(APIView):
    """List all shop owners and allow ONLY Platform Admin to create new owners + initial shop."""

    permission_classes = [IsPlatformAdmin]

    def get(self, request):
        qs = User.objects.filter(role=User.Role.OWNER).order_by("-created_at")
        q = (request.query_params.get("q") or "").strip()
        if q:
            qs = qs.filter(
                Q(full_name__icontains=q)
                | Q(phone__icontains=q)
                | Q(email__icontains=q)
                | Q(memberships__shop__name__icontains=q)
            ).distinct()
        is_active_param = request.query_params.get("is_active")
        if is_active_param in ("true", "false"):
            qs = qs.filter(is_active=(is_active_param == "true"))

        page = max(1, int(request.query_params.get("page", 1)))
        page_size = min(100, max(1, int(request.query_params.get("page_size", 50))))
        total = qs.count()
        items = [_serialize_platform_owner(o) for o in qs[(page - 1) * page_size : page * page_size]]
        return Response({"results": items, "count": total, "page": page, "page_size": page_size})

    def post(self, request):
        full_name = (request.data.get("owner_name") or request.data.get("full_name") or "").strip()
        shop_name = (request.data.get("shop_name") or "").strip()
        raw_phone = (request.data.get("phone") or "").strip()
        email = (request.data.get("email") or "").strip() or None
        password = request.data.get("password") or ""
        city = (request.data.get("city") or "").strip()

        if not full_name:
            raise AppError("VALIDATION_ERROR", "Owner full_name is required.", status_code=400)
        if not shop_name:
            raise AppError("VALIDATION_ERROR", "Initial shop_name is required.", status_code=400)

        try:
            phone = normalize_phone(raw_phone)
        except Exception as exc:
            raise AppError("VALIDATION_ERROR", str(exc.detail[0] if hasattr(exc, "detail") else exc), status_code=400)

        try:
            validate_strong_password(password)
        except Exception as exc:
            msgs = exc.detail if hasattr(exc, "detail") else [str(exc)]
            raise AppError("VALIDATION_ERROR", "; ".join(str(m) for m in msgs), status_code=400)

        if User.objects.filter(phone=phone).exists():
            raise AppError("PHONE_EXISTS", "A user with this phone number already exists.", status_code=409)
        if email and User.objects.filter(email__iexact=email).exists():
            raise AppError("EMAIL_EXISTS", "A user with this email already exists.", status_code=409)

        default_plan = ensure_default_plans()
        plan = default_plan
        plan_id = request.data.get("plan_id")
        plan_name = request.data.get("plan_name")
        if plan_id:
            plan = Plan.objects.filter(id=plan_id).first() or default_plan
        elif plan_name:
            plan = Plan.objects.filter(name__iexact=plan_name).first() or default_plan

        with transaction.atomic():
            shop = Shop.objects.create(
                name=shop_name[:150],
                owner_name=full_name[:120],
                phone=phone,
                email=email,
                city=city[:80],
                plan=plan,
                status=Shop.Status.ACTIVE,
            )
            owner = User(
                shop=shop,
                full_name=full_name[:120],
                phone=phone,
                email=email,
                role=User.Role.OWNER,
                phone_verified_at=timezone.now(),
                must_change_password=bool(request.data.get("must_change_password", False)),
            )
            owner.set_password(password)
            owner.save()

            ShopMembership.objects.create(
                user=owner,
                shop=shop,
                role=ShopMembership.Role.OWNER,
                is_default=True,
                is_active=True,
            )

        write_audit_log(
            shop_id=shop.id,
            user_id=request.user.id,
            role="PLATFORM_ADMIN",
            action="PLATFORM_OWNER_CREATED",
            entity_type="user",
            entity_id=owner.id,
            after={"phone": owner.phone, "shop_id": str(shop.id), "shop_name": shop.name},
            ip=get_client_ip(request),
            user_agent=get_user_agent(request),
            request_id=getattr(request, "request_id", None),
        )
        return Response(_serialize_platform_owner(owner), status=status.HTTP_201_CREATED)


def _get_owner_or_404(owner_id) -> User:
    owner = User.objects.filter(id=owner_id, role=User.Role.OWNER).first()
    if not owner:
        raise ResourceNotFoundError("NOT_FOUND", "Owner not found.")
    return owner


class PlatformOwnerDeactivateView(APIView):
    permission_classes = [IsPlatformAdmin]

    def post(self, request, owner_id):
        owner = _get_owner_or_404(owner_id)
        now = timezone.now()
        owner.is_active = False
        owner.password_changed_at = now
        owner.save(update_fields=["is_active", "password_changed_at", "updated_at"])
        RefreshToken.objects.filter(user=owner, revoked_at__isnull=True).update(revoked_at=now)
        return Response(_serialize_platform_owner(owner))


class PlatformOwnerActivateView(APIView):
    permission_classes = [IsPlatformAdmin]

    def post(self, request, owner_id):
        owner = _get_owner_or_404(owner_id)
        owner.is_active = True
        owner.save(update_fields=["is_active", "updated_at"])
        return Response(_serialize_platform_owner(owner))


class PlatformOwnerResetPasswordView(APIView):
    permission_classes = [IsPlatformAdmin]

    def post(self, request, owner_id):
        owner = _get_owner_or_404(owner_id)
        new_password = request.data.get("new_password") or ""
        try:
            validate_strong_password(new_password, user=owner)
        except Exception as exc:
            msgs = exc.detail if hasattr(exc, "detail") else [str(exc)]
            raise AppError("VALIDATION_ERROR", "; ".join(str(m) for m in msgs), status_code=400)

        now = timezone.now()
        owner.set_password(new_password)
        owner.must_change_password = True
        owner.save(update_fields=["password_hash", "password_changed_at", "must_change_password", "updated_at"])
        RefreshToken.objects.filter(user=owner, revoked_at__isnull=True).update(revoked_at=now)
        return Response(status=status.HTTP_204_NO_CONTENT)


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
                "owners_count": User.objects.filter(role=User.Role.OWNER).count(),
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
