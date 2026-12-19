import ipaddress
from django.conf import settings

_PRIVATE_NETS = [
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
]


def _is_valid_ip(raw: str) -> str | None:
    try:
        return str(ipaddress.ip_address(raw.strip()))
    except ValueError:
        return None


def _is_trusted_proxy(ip_str: str) -> bool:
    if ip_str in getattr(settings, "TRUSTED_PROXY_IPS", []):
        return True
    try:
        addr = ipaddress.ip_address(ip_str)
        return any(addr in net for net in _PRIVATE_NETS)
    except ValueError:
        return False


def get_client_ip(request) -> str | None:
    """Resolve real client IP securely without trusting client-spoofed X-Forwarded-For."""
    if request is None:
        return None
    remote_addr = request.META.get("REMOTE_ADDR")
    if not remote_addr:
        return None
    clean_remote = _is_valid_ip(remote_addr)
    if not clean_remote:
        return None

    proxy_count = int(getattr(settings, "TRUSTED_PROXY_COUNT", 0))
    if proxy_count > 0 and _is_trusted_proxy(clean_remote):
        xff = request.META.get("HTTP_X_FORWARDED_FOR")
        if xff:
            parts = [_is_valid_ip(p) for p in xff.split(",")]
            valid_ips = [p for p in parts if p]
            if valid_ips:
                # Pick from the right-hand side added by trusted proxies, ignoring spoofed left entries
                idx = max(0, len(valid_ips) - proxy_count)
                return valid_ips[idx]
        real_ip = _is_valid_ip(request.META.get("HTTP_X_REAL_IP") or "")
        if real_ip:
            return real_ip
    return clean_remote


def get_user_agent(request) -> str:
    if request is None:
        return ""
    return (request.META.get("HTTP_USER_AGENT") or "")[:500]
