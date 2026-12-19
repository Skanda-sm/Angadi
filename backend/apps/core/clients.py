import hashlib
import json
import logging
import threading
import time
from datetime import datetime, timezone

from django.conf import settings

logger = logging.getLogger(__name__)

_RETRY_COOLDOWN_SECONDS = 15.0


class _MemoryTTLStore:
    """Thread-safe local fallback store when Redis is unavailable."""

    def __init__(self):
        self._lock = threading.Lock()
        self._data = {}

    def _purge_expired(self, key):
        entry = self._data.get(key)
        if entry and entry[1] is not None and time.monotonic() > entry[1]:
            del self._data[key]
            return None
        return entry

    def get(self, key):
        with self._lock:
            entry = self._purge_expired(key)
            return entry[0] if entry else None

    def set(self, key, value, ex=None, nx=False):
        with self._lock:
            existing = self._purge_expired(key)
            if nx and existing is not None:
                return False
            exp = time.monotonic() + ex if ex else None
            self._data[key] = (value, exp)
            return True

    def delete(self, key):
        with self._lock:
            return 1 if self._data.pop(key, None) is not None else 0

    def incr(self, key, ex=None):
        with self._lock:
            entry = self._purge_expired(key)
            if entry is None:
                val = 1
                exp = time.monotonic() + ex if ex else None
            else:
                val = int(entry[0]) + 1
                exp = entry[1]
            self._data[key] = (str(val), exp)
            return val


_mem_store = _MemoryTTLStore()
_conn_lock = threading.Lock()
_redis_client = None
_redis_retry_after = 0.0
_mongo_db = None
_mongo_retry_after = 0.0


def get_redis():
    global _redis_client, _redis_retry_after
    if not settings.REDIS_URL:
        return None
    now = time.monotonic()
    if _redis_client is not None:
        return _redis_client
    if now < _redis_retry_after:
        return None

    with _conn_lock:
        if _redis_client is not None:
            return _redis_client
        if time.monotonic() < _redis_retry_after:
            return None
        try:
            import redis

            client = redis.Redis.from_url(
                settings.REDIS_URL,
                decode_responses=True,
                socket_connect_timeout=1.5,
                socket_timeout=1.5,
            )
            client.ping()
            _redis_client = client
            _redis_retry_after = 0.0
            return _redis_client
        except Exception as exc:
            logger.warning("Redis unavailable, falling back for %.0fs: %s", _RETRY_COOLDOWN_SECONDS, exc)
            _redis_client = None
            _redis_retry_after = time.monotonic() + _RETRY_COOLDOWN_SECONDS
            return None


def _invalidate_redis():
    global _redis_client, _redis_retry_after
    with _conn_lock:
        _redis_client = None
        _redis_retry_after = time.monotonic() + _RETRY_COOLDOWN_SECONDS


def reset_client_caches():
    global _redis_client, _redis_retry_after, _mongo_db, _mongo_retry_after
    _redis_client = None
    _redis_retry_after = 0.0
    _mongo_db = None
    _mongo_retry_after = 0.0
    with _mem_store._lock:
        _mem_store._data.clear()


def cache_get(key):
    r = get_redis()
    if r is not None:
        try:
            return r.get(key)
        except Exception:
            _invalidate_redis()
    return _mem_store.get(key)


def cache_set(key, value, ttl_seconds=60, nx=False):
    r = get_redis()
    if r is not None:
        try:
            return bool(r.set(key, value, ex=ttl_seconds, nx=nx))
        except Exception:
            _invalidate_redis()
    return _mem_store.set(key, value, ex=ttl_seconds, nx=nx)


def cache_delete(key):
    r = get_redis()
    if r is not None:
        try:
            r.delete(key)
            return
        except Exception:
            _invalidate_redis()
    _mem_store.delete(key)


def cache_incr(key, ttl_seconds=60):
    r = get_redis()
    if r is not None:
        try:
            pipe = r.pipeline()
            pipe.incr(key)
            pipe.expire(key, ttl_seconds, nx=True)
            res = pipe.execute()
            return int(res[0])
        except Exception:
            _invalidate_redis()
    return _mem_store.incr(key, ex=ttl_seconds)


def deny_jti(jti: str, ttl_seconds: int):
    if ttl_seconds > 0:
        cache_set(f"deny:jti:{jti}", "1", ttl_seconds=ttl_seconds)


def is_jti_denied(jti: str) -> bool:
    return cache_get(f"deny:jti:{jti}") is not None


def check_rate_limit(scope: str, identifier: str, limit: int, window_seconds: int) -> bool:
    key = f"rl:{scope}:{identifier}"
    count = cache_incr(key, ttl_seconds=window_seconds)
    return count <= limit


def store_otp(purpose: str, phone: str, otp_code: str, ttl_seconds: int = 300):
    payload = {
        "hash": hashlib.sha256(f"{purpose}:{phone}:{otp_code}".encode()).hexdigest(),
        "attempts": 0,
    }
    cache_set(f"otp:{purpose}:{phone}", json.dumps(payload), ttl_seconds=ttl_seconds)


def verify_otp_code(purpose: str, phone: str, otp_code: str, max_attempts: int = 5):
    key = f"otp:{purpose}:{phone}"
    raw = cache_get(key)
    if not raw:
        return False, "OTP_EXPIRED"
    data = json.loads(raw)
    if data.get("attempts", 0) >= max_attempts:
        cache_delete(key)
        return False, "OTP_MAX_ATTEMPTS"
    expected = hashlib.sha256(f"{purpose}:{phone}:{otp_code}".encode()).hexdigest()
    if data.get("hash") == expected:
        cache_delete(key)
        return True, "OK"
    data["attempts"] = data.get("attempts", 0) + 1
    cache_set(key, json.dumps(data), ttl_seconds=300)
    return False, "OTP_INVALID"


def get_mongo_db():
    global _mongo_db, _mongo_retry_after
    if not settings.MONGO_URI:
        return None
    if _mongo_db is not None:
        return _mongo_db
    if time.monotonic() < _mongo_retry_after:
        return None

    with _conn_lock:
        if _mongo_db is not None:
            return _mongo_db
        if time.monotonic() < _mongo_retry_after:
            return None
        try:
            from pymongo import MongoClient

            client = MongoClient(settings.MONGO_URI, serverSelectionTimeoutMS=1500)
            client.admin.command("ping")
            db = client[settings.MONGO_DB]
            db.customer_ledger_view.create_index([("shop_id", 1), ("customer_id", 1)], unique=True)
            db.customer_ledger_view.create_index(
                [("shop_id", 1), ("unpaid_in_window", 1), ("carried_forward.amount", -1)]
            )
            db.customer_ledger_view.create_index([("shop_id", 1), ("window.from_date", 1)])
            db.audit_logs.create_index([("shop_id", 1), ("ts", -1)])
            db.audit_logs.create_index([("ts", 1)], expireAfterSeconds=730 * 86400)
            db.notification_logs.create_index([("shop_id", 1), ("customer_id", 1), ("ts", -1)])
            db.notification_logs.create_index([("ts", 1)], expireAfterSeconds=365 * 86400)
            db.login_events.create_index([("user_id", 1), ("ts", -1)])
            db.login_events.create_index([("ts", 1)], expireAfterSeconds=180 * 86400)
            db.shop_settings.create_index([("shop_id", 1)], unique=True)
            _mongo_db = db
            _mongo_retry_after = 0.0
            return _mongo_db
        except Exception as exc:
            logger.warning("MongoDB unavailable, SQL fallback active for %.0fs: %s", _RETRY_COOLDOWN_SECONDS, exc)
            _mongo_db = None
            _mongo_retry_after = time.monotonic() + _RETRY_COOLDOWN_SECONDS
            return None


def invalidate_mongo():
    global _mongo_db, _mongo_retry_after
    with _conn_lock:
        _mongo_db = None
        _mongo_retry_after = time.monotonic() + _RETRY_COOLDOWN_SECONDS


def raise_ops_alert(code: str, message: str, details: dict | None = None):
    payload = {
        "code": code,
        "message": message,
        "details": details or {},
        "ts": datetime.now(timezone.utc).isoformat(),
    }
    logger.error("OPS_ALERT %s", json.dumps(payload))
    recent_raw = cache_get("ops:alerts:recent")
    recent = json.loads(recent_raw) if recent_raw else []
    recent.insert(0, payload)
    cache_set("ops:alerts:recent", json.dumps(recent[:50]), ttl_seconds=86400)
    try:
        import sentry_sdk

        if sentry_sdk.Hub.current.client is not None:
            sentry_sdk.capture_message(f"[{code}] {message}", level="error")
    except Exception:
        pass


def write_audit_log(
    shop_id,
    user_id,
    role,
    action,
    entity_type,
    entity_id,
    before=None,
    after=None,
    ip=None,
    user_agent=None,
    request_id=None,
):
    """Write audit log to MongoDB, falling back durably to SQL AuditOutbox if MongoDB is unreachable."""
    doc = {
        "shop_id": str(shop_id) if shop_id else None,
        "user_id": str(user_id) if user_id else None,
        "role": role,
        "action": action,
        "entity_type": entity_type,
        "entity_id": str(entity_id) if entity_id else None,
        "before": before,
        "after": after,
        "ip": ip,
        "user_agent": user_agent,
        "request_id": request_id,
        "ts": datetime.now(timezone.utc).isoformat(),
    }
    db = get_mongo_db()
    if db is not None:
        try:
            mongo_doc = {**doc, "ts": datetime.now(timezone.utc)}
            db.audit_logs.insert_one(mongo_doc)
            return True
        except Exception as exc:
            invalidate_mongo()
            logger.warning("Failed to write audit log to MongoDB, queuing in SQL outbox: %s", exc)

    try:
        from apps.ledger.models import AuditOutbox

        AuditOutbox.objects.create(shop_id=shop_id, payload=doc)
        return True
    except Exception as exc:
        logger.error("Audit outbox fallback failed: %s", exc)
        return False


def drain_audit_outbox(limit: int = 500) -> int:
    db = get_mongo_db()
    if db is None:
        return 0
    from apps.ledger.models import AuditOutbox

    pending = list(AuditOutbox.objects.filter(synced_at__isnull=True).order_by("id")[:limit])
    if not pending:
        return 0
    docs = []
    for row in pending:
        d = dict(row.payload)
        if isinstance(d.get("ts"), str):
            try:
                d["ts"] = datetime.fromisoformat(d["ts"])
            except ValueError:
                d["ts"] = datetime.now(timezone.utc)
        docs.append(d)
    try:
        db.audit_logs.insert_many(docs, ordered=False)
        AuditOutbox.objects.filter(id__in=[r.id for r in pending]).update(synced_at=datetime.now(timezone.utc))
        return len(pending)
    except Exception:
        invalidate_mongo()
        return 0
