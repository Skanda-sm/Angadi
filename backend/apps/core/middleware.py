import contextvars
import uuid

from apps.core.tenant import clear_current_shop_id

_request_id_var = contextvars.ContextVar("angadi_request_id", default="")


def get_request_id():
    return _request_id_var.get() or ""


class RequestIDAndSecurityHeadersMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        req_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        token = _request_id_var.set(req_id)
        request.request_id = req_id
        try:
            response = self.get_response(request)
        finally:
            _request_id_var.reset(token)

        response["X-Request-ID"] = req_id
        response["X-Content-Type-Options"] = "nosniff"
        response["Referrer-Policy"] = "strict-origin-when-cross-origin"
        if request.path.startswith("/api/"):
            response["Cache-Control"] = "no-store"
        else:
            response.setdefault(
                "Content-Security-Policy",
                "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; "
                "script-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'",
            )
        return response


class TenantContextMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        clear_current_shop_id()
        try:
            return self.get_response(request)
        finally:
            clear_current_shop_id()
