"""Timestamp conventions shared by work-order validation and execution."""

from datetime import datetime, timezone
import unicodedata
from zoneinfo import ZoneInfo

BEIJING_TZ = ZoneInfo("Asia/Shanghai")


def parse_task_datetime(value: str | datetime) -> datetime:
    """Read ISO values while retaining any offset supplied by the caller."""
    if isinstance(value, datetime):
        return value
    text = unicodedata.normalize("NFKC", value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    return datetime.fromisoformat(text)


def task_instant(value: str | datetime, default_zone=BEIJING_TZ) -> datetime:
    """Interpret legacy unqualified wall times in the business zone."""
    parsed = parse_task_datetime(value)
    if parsed.utcoffset() is None:
        parsed = parsed.replace(tzinfo=default_zone)
    try:
        return parsed.astimezone(timezone.utc)
    except OverflowError as exc:
        raise ValueError("task timestamp is out of range in UTC") from exc
