from rest_framework import status
from rest_framework.exceptions import APIException
from rest_framework.response import Response
from rest_framework.views import exception_handler

from apps.core.middleware import get_request_id


class AppError(APIException):
    status_code = status.HTTP_400_BAD_REQUEST
    default_code = "BAD_REQUEST"
    default_detail = "Invalid request."

    def __init__(self, code=None, message=None, details=None, status_code=None):
        self.error_code = code or self.default_code
        self.message = message or str(self.default_detail)
        self.details = details or {}
        if status_code is not None:
            self.status_code = status_code
        super().__init__(detail=self.message, code=self.error_code)


class BusinessRuleError(AppError):
    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
    default_code = "BUSINESS_RULE_ERROR"


class ConflictError(AppError):
    status_code = status.HTTP_409_CONFLICT
    default_code = "CONFLICT"


class ResourceNotFoundError(AppError):
    status_code = status.HTTP_404_NOT_FOUND
    default_code = "NOT_FOUND"


class AccountLockedError(AppError):
    status_code = status.HTTP_423_LOCKED
    default_code = "ACCOUNT_LOCKED"


class RateLimitError(AppError):
    status_code = status.HTTP_429_TOO_MANY_REQUESTS
    default_code = "RATE_LIMITED"


def custom_exception_handler(exc, context):
    request_id = get_request_id()

    if isinstance(exc, AppError):
        return Response(
            {
                "error": {
                    "code": exc.error_code,
                    "message": exc.message,
                    "details": exc.details,
                    "request_id": request_id,
                }
            },
            status=exc.status_code,
        )

    response = exception_handler(exc, context)
    if response is None:
        return None

    status_code = response.status_code
    code_map = {
        400: "VALIDATION_ERROR",
        401: "UNAUTHORIZED",
        403: "FORBIDDEN",
        404: "NOT_FOUND",
        405: "METHOD_NOT_ALLOWED",
        409: "CONFLICT",
        429: "RATE_LIMITED",
    }
    err_code = code_map.get(status_code, "API_ERROR")
    message = "Request failed."
    details = {}

    data = response.data
    if isinstance(data, dict):
        if "detail" in data:
            message = str(data["detail"])
            if hasattr(data["detail"], "code") and data["detail"].code:
                err_code = str(data["detail"].code).upper()
        else:
            message = "Validation failed."
            details = data
    elif isinstance(data, list):
        message = "; ".join(str(x) for x in data)

    response.data = {
        "error": {
            "code": err_code,
            "message": message,
            "details": details,
            "request_id": request_id,
        }
    }
    return response
