import json
from datetime import timedelta

from django.db import connection
from django.utils import timezone
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.clients import cache_get, get_mongo_db, get_redis
from apps.ledger.models import LedgerSyncQueue


class HealthView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request):
        return Response({"status": "ok"})


class ReadyView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request):
        db_ok = False
        pending_queue = 0
        stale_queue = False
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
                db_ok = True
            pending_qs = LedgerSyncQueue.all_tenants.filter(processed_at__isnull=True)
            pending_queue = pending_qs.count()
            stale_queue = pending_qs.filter(
                enqueued_at__lt=timezone.now() - timedelta(hours=24)
            ).exists()
        except Exception:
            db_ok = False

        redis_ok = get_redis() is not None
        mongo_ok = get_mongo_db() is not None
        recent_raw = cache_get("ops:alerts:recent")
        alerts_count = len(json.loads(recent_raw)) if recent_raw else 0

        status_code = 200 if db_ok else 503
        return Response(
            {
                "status": "ready" if db_ok else "unavailable",
                "db": connection.vendor if db_ok else "down",
                "redis": "ok" if redis_ok else "fallback",
                "mongo": "ok" if mongo_ok else "fallback",
                "sync_queue_pending": pending_queue,
                "sync_queue_stale_24h": stale_queue,
                "recent_alerts_count": alerts_count,
            },
            status=status_code,
        )
