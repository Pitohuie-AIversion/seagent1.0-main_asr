"""Read explicit Gregorian dates and clock ranges in English operation requests."""
import re
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

_MONTHS = "January February March April May June July August September October November December".split()
_MONTH_NUMBER = {name.casefold(): n for n, full in enumerate(_MONTHS, 1) for name in (full, full[:3])}
_MONTH = "(?:" + "|".join(sorted(_MONTH_NUMBER, key=len, reverse=True)) + ")"
_DAY = r"\d{1,2}(?:st|nd|rd|th)?"
_DATE = rf"(?:\d{{4}}-\d{{2}}-\d{{2}}|{_DAY}\s+{_MONTH}\s+\d{{4}}|{_MONTH}\s+{_DAY},?\s+\d{{4}})"
_CLOCK = r"(?:\d{1,2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?(?:\s*[ap]m)?|\d{1,2}\s*[ap]m)"
_OFFSET = r"[+-](?:\d{1,2}:\d{2}|\d{4}|\d{1,2})"
# Capture timezone-like tokens before validating them. Otherwise a failed
# optional zone can turn "12:00 (UTC)" into a perfectly valid local "12:00".
_ZONE = (r"(?:(?:UTC|GMT)(?:\s*[+-][\d:]+)?|Zulu|Z|[+-][\d:]+|"
         r"[A-Za-z_]+(?:/[A-Za-z0-9_+-]+)+|[A-Za-z]+(?:\s+local)?\s+time|"
         r"BST|IST|[CEPM][DS]T|CEST|CET|(?!(?:TO|AND|UNTIL|THROUGH)\b)(?-i:[A-Z]{2,5}))")
_ZONE_TOKEN = rf"(?:\(\s*{_ZONE}\s*\)|{_ZONE})"
_SEP = r"(?:T|\s*,?\s+(?:(?:starting\s+at|ending\s+at|from|at)\s+)?)"
_TRAILING_DATE = rf"(?:{_DATE}|(?:the\s+)?same\s+day)"
_POINT = (rf"(?:(?P<date>{_DATE}){_SEP})?(?P<clock>{_CLOCK})(?:\s*(?P<zone>{_ZONE_TOKEN}))?"
          rf"(?:\s+on\s+(?P<end_date>{_TRAILING_DATE})(?:\s*(?P<end_zone>{_ZONE_TOKEN}))?)?")
_POINT_RE = re.compile(_POINT, re.I)
_WINDOW = re.compile(
    rf"(?<!\w)(?P<start>{_DATE}{_SEP}{_CLOCK}(?:\s*{_ZONE_TOKEN})?)\s*"
    rf"(?:to|until|through|and\s+ending\s+at|[-–—])\s*"
    rf"(?P<end>(?:{_DATE}{_SEP})?{_CLOCK}(?:\s*{_ZONE_TOKEN})?"
    rf"(?:\s+on\s+{_TRAILING_DATE}(?:\s*{_ZONE_TOKEN})?)?)(?![\w:+-])", re.I,
)
# These introduce an explicit time qualification, even if its spelling isn't supported.
_TRAILING_QUALIFIER = re.compile(
    r"^\s*,?\s*(?:\(\s*(?:[A-Za-z]{1,5}\s*\)|(?:UTC|GMT)\b)|"
    r"(?:UTC|GMT)\b|[A-Za-z_]+/|(?:the\s+)?(?:next|same)\s+day\b|"
    r"on\s+(?:\d|the\s+|(?:Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)day\b)|"
    r"(?:in\s+)?[A-Za-z]+\s+(?:local\s+)?time\b)", re.I,
)


def local_wall_time(value: datetime, zone: ZoneInfo) -> datetime:
    """Slots store naive business-local times, including for offset-aware inputs."""
    return value.astimezone(zone).replace(tzinfo=None) if value.tzinfo is not None else value


def _date(text: str) -> date:
    if "-" in text:
        return date.fromisoformat(text)
    a, b, year = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", text.lower()).replace(",", "").split()
    month, day = (b, a) if a.isdigit() else (a, b)
    return date(int(year), _MONTH_NUMBER[month], int(day))


def _clock(text: str) -> time:
    value = "".join(text.lower().split())
    if value.endswith(("am", "pm")):
        hour, sep, rest = value[:-2].partition(":")
        if not 1 <= int(hour) <= 12:
            raise ValueError("Invalid 12-hour clock")
        hour = int(hour) % 12 + 12 * (value.endswith("pm"))
        value = f"{hour:02}:{rest if sep else '00'}"
    hour, rest = value.split(":", 1)
    return time.fromisoformat(f"{int(hour):02}:{rest}")


def _zone(label: str | None, local_zone: ZoneInfo) -> tzinfo:
    if not label:
        return local_zone
    label = label.strip("() ").strip()
    if "/" in label:
        try:
            return ZoneInfo(label)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("Unknown time zone") from exc
    value = label.upper()
    if value in ("Z", "ZULU", "GMT", "UTC"):
        return timezone.utc
    if value == "SHANGHAI TIME":
        return ZoneInfo("Asia/Shanghai")
    offset = value.removeprefix("GMT").removeprefix("UTC").strip()
    if not re.fullmatch(_OFFSET, offset):
        raise ValueError("Unclear time zone")
    digits = offset[1:]
    if ":" in digits:
        hours, minute_text = digits.split(":")
    else:
        hours, minute_text = (digits[:2], digits[2:]) if len(digits) == 4 else (digits, "0")
    minutes = int(minute_text)
    if minutes >= 60:
        raise ValueError("Invalid UTC offset")
    return timezone((1 if offset[0] == "+" else -1) * timedelta(hours=int(hours), minutes=minutes))


def english_window_points(
    start_text: str, end_text: str, local_zone: ZoneInfo,
) -> tuple[datetime, datetime] | None:
    """Return both local endpoints, or None when the inputs use another grammar.

    A shared timezone and an omitted end date belong to the source clocks.
    Convert only after applying that context, including across midnight.
    """
    start = _POINT_RE.fullmatch(start_text.strip())
    end = _POINT_RE.fullmatch(end_text.strip())
    if not (start and start['date']):
        return None
    if end is None:
        if _TRAILING_QUALIFIER.search(re.sub(r"^\s*" + _CLOCK, "", end_text, flags=re.I)):
            raise ValueError("Unrecognized end time qualification")
        return None
    end_zone = end['end_zone'] or end['zone']
    if end['end_zone'] and end['zone'] or end['date'] and end['end_date']:
        raise ValueError("Conflicting end time qualifications")
    if '-' in start['date'] and not (start['zone'] or end_zone or end['end_date']):
        return None  # Leave timezone-free ISO values and their provenance to the range engine.
    first_zone = _zone(start['zone'] or end_zone, local_zone)
    last_zone = _zone(end_zone or start['zone'], local_zone)
    first = datetime.combine(_date(start['date']), _clock(start['clock']), first_zone)
    end_date = end['date'] or end['end_date']
    same_day = end_date and end_date.lower().endswith("same day")
    last_date = _date(end_date) if end_date and not same_day else first.astimezone(last_zone).date()
    last = datetime.combine(last_date, _clock(end['clock']), last_zone)
    if not end_date and last.astimezone(timezone.utc) < first.astimezone(timezone.utc):
        last += timedelta(days=1)
    if any(dt.utcoffset() != dt.replace(fold=1).utcoffset() for dt in (first, last)):
        raise ValueError("Ambiguous or nonexistent local clock; specify the UTC offset")
    if last.astimezone(timezone.utc) <= first.astimezone(timezone.utc):
        raise ValueError("End time must follow start time")
    return local_wall_time(first, local_zone), local_wall_time(last, local_zone)


def find_english_windows(message: str):
    """Yield raw field spans and flag any unconsumed explicit time qualifier."""
    for match in _WINDOW.finditer(message):
        yield match, bool(_TRAILING_QUALIFIER.match(message[match.end():]))


def extract_english_window(message: str, local_zone: ZoneInfo) -> tuple[re.Match, tuple[datetime, datetime] | None] | None:
    """Identify a requested window, keeping invalid evidence separate from no window."""
    windows = []
    for match, incomplete in find_english_windows(message):
        before = re.split(r"[!?;\n]|\.\s+", message[:match.start()])[-1]
        after = re.split(r"[!;\n]|\.\s+", message[match.end():], maxsplit=1)[0]
        if re.search(r"\b(?:if|previous(?:ly)?|hypothetical|instead of|do not|don't|not from)\b", before, re.I) or "?" in after:
            continue
        windows.append((match, incomplete))
    if not windows:
        return None
    match, incomplete = windows[-1]
    if len(windows) != 1 or incomplete:
        return match, None
    try:
        points = english_window_points(match['start'], match['end'], local_zone)
    except ValueError:
        points = None
    if points is None and re.fullmatch(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d(?::\d\d)?", match['start']) and not re.search(r"[A-Za-z]", match['end']):
        # The legacy parser owns timezone-free ISO input.
        return None
    return match, points
