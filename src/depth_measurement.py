"""Whole depth tokens and their offsets in the original input. No write decisions."""
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import re

from .duration_parser import parse_chinese_number

DEPTH = re.compile(r"(?P<number>[0-9]{1,7}(?:\.[0-9]+)?|[一二两三四五六七八九十百千零]{1,12})\s*"
                    r"(?P<unit>千米|公里|km|米|m|英尺|ft|feet)", re.I)
_FACTORS = {"千米": "1000", "公里": "1000", "km": "1000", "英尺": "0.3048", "feet": "0.3048", "ft": "0.3048"}


@dataclass(frozen=True)
class Measurement:
    raw: str
    start: int
    end: int
    metres: float


def depth_value(text):
    """Parse the entire token. A bare normalized number is always in metres."""
    match = DEPTH.fullmatch(text)
    amount = match["number"] if match else text
    try:
        if match and not amount[0].isdigit():
            if re.search(r"[一二两三四五六七八九]{2}", amount):
                return None
            amount = str(parse_chinese_number(amount))
        if not re.fullmatch(r"[0-9]{1,7}(?:\.[0-9]+)?", amount):
            return None
        unit = match["unit"].lower() if match else ""
        number = Decimal(amount) * Decimal(_FACTORS.get(unit, "1"))
        if unit in ("英尺", "ft", "feet"):
            number = number.quantize(Decimal("0.01"))
        return float(number)
    except (InvalidOperation, ValueError, OverflowError):
        return None


# Avoid treating suffixes of larger numbers, millimetres or speeds as metres.
_TOKEN = re.compile(
    r"(?<![A-Za-z0-9_.+一二两三四五六七八九十百千零点万负-])"
    + DEPTH.pattern + r"(?![A-Za-z0-9/²³]|每|秒)", re.I,
)


def measurements(text):
    for match in _TOKEN.finditer(text):
        metres = depth_value(match[0])
        if metres is not None:
            yield Measurement(match[0], match.start(), match.end(), metres)


def background_depths(original, actionable):
    """Only values absent from all retained text can be background echoes."""
    return ({m.metres for m in measurements(original)}
            - {m.metres for m in measurements(actionable)})
