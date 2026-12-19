import calendar
from datetime import date, datetime, time, timezone
from zoneinfo import ZoneInfo


def get_shop_tz(shop) -> ZoneInfo:
    try:
        return ZoneInfo(shop.timezone or "Asia/Kolkata")
    except Exception:
        return ZoneInfo("Asia/Kolkata")


def get_shop_today(shop, now_utc: datetime | None = None) -> date:
    now = now_utc or datetime.now(timezone.utc)
    return now.astimezone(get_shop_tz(shop)).date()


def subtract_calendar_months(anchor_date: date, months: int) -> date:
    """Subtract N calendar months with month-end clipping (Rule R1)."""
    total_months = anchor_date.year * 12 + (anchor_date.month - 1) - months
    year, month_zero = divmod(total_months, 12)
    month = month_zero + 1
    max_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(anchor_date.day, max_day))


def compute_ledger_window(shop, window_months: int | None = None, as_of_date: date | None = None):
    """Return (months, today_local_date, window_from_local_date, window_from_utc_dt)."""
    months = window_months if window_months is not None else shop.ledger_window_months
    tz = get_shop_tz(shop)
    today_local = as_of_date or get_shop_today(shop)
    from_date = subtract_calendar_months(today_local, months)
    local_midnight = datetime.combine(from_date, time.min, tzinfo=tz)
    return months, today_local, from_date, local_midnight.astimezone(timezone.utc)
