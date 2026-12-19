import logging
import requests
from django.conf import settings

logger = logging.getLogger(__name__)


def dispatch_otp(phone: str, otp_code: str, purpose: str) -> dict:
    provider = getattr(settings, "OTP_PROVIDER", "console")
    if provider == "msg91":
        auth_key = getattr(settings, "MSG91_AUTH_KEY", "")
        template_id = getattr(settings, "MSG91_TEMPLATE_ID", "")
        if not auth_key or not template_id:
            raise RuntimeError("MSG91 credentials are not configured.")
        resp = requests.post(
            "https://control.msg91.com/api/v5/otp",
            headers={"authkey": auth_key, "Content-Type": "application/json"},
            json={"template_id": template_id, "mobile": phone.lstrip("+"), "otp": otp_code},
            timeout=5,
        )
        resp.raise_for_status()
        return {"provider": "msg91", "status": "SENT"}

    if provider == "twilio":
        sid = getattr(settings, "TWILIO_ACCOUNT_SID", "")
        token = getattr(settings, "TWILIO_AUTH_TOKEN", "")
        from_num = getattr(settings, "TWILIO_FROM_NUMBER", "")
        if not sid or not token or not from_num:
            raise RuntimeError("Twilio credentials are not configured.")
        resp = requests.post(
            f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json",
            auth=(sid, token),
            data={
                "To": phone,
                "From": from_num,
                "Body": f"Your Angadi Khata verification code is {otp_code}. Valid for 5 minutes.",
            },
            timeout=5,
        )
        resp.raise_for_status()
        return {"provider": "twilio", "status": "SENT"}

    if settings.DEBUG or settings.IS_TEST_RUN:
        logger.info("[DEV OTP] purpose=%s phone_tail=%s code=%s", purpose, phone[-4:], otp_code)
    else:
        logger.warning("OTP_PROVIDER=console in production mode; configure msg91 or twilio.")
    return {"provider": "console", "status": "LOGGED"}


def dispatch_reminder(phone: str, message: str, channel: str = "WHATSAPP") -> tuple[str, str]:
    """Send SMS or WhatsApp reminder via configured provider; returns (status, provider_msg_id)."""
    provider = getattr(settings, "OTP_PROVIDER", "console")
    if not phone:
        return "SKIPPED_NO_PHONE", ""

    if provider == "twilio":
        sid = getattr(settings, "TWILIO_ACCOUNT_SID", "")
        token = getattr(settings, "TWILIO_AUTH_TOKEN", "")
        from_num = getattr(settings, "TWILIO_FROM_NUMBER", "")
        if sid and token and from_num:
            to_val = f"whatsapp:{phone}" if channel == "WHATSAPP" else phone
            from_val = f"whatsapp:{from_num}" if channel == "WHATSAPP" and not from_num.startswith("whatsapp:") else from_num
            try:
                resp = requests.post(
                    f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json",
                    auth=(sid, token),
                    data={"To": to_val, "From": from_val, "Body": message},
                    timeout=5,
                )
                if resp.status_code in (200, 201):
                    return "SENT", resp.json().get("sid", "")
                return "FAILED", f"HTTP {resp.status_code}"
            except Exception as exc:
                return "FAILED", str(exc)[:120]

    if provider == "msg91" and channel == "SMS":
        auth_key = getattr(settings, "MSG91_AUTH_KEY", "")
        if auth_key:
            try:
                resp = requests.post(
                    "https://control.msg91.com/api/v5/flow/",
                    headers={"authkey": auth_key, "Content-Type": "application/json"},
                    json={"mobiles": phone.lstrip("+"), "message": message},
                    timeout=5,
                )
                if resp.status_code in (200, 201, 202):
                    return "SENT", resp.json().get("request_id", "")
                return "FAILED", f"HTTP {resp.status_code}"
            except Exception as exc:
                return "FAILED", str(exc)[:120]

    return "QUEUED", ""
