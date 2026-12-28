"""Parse task coordinates and verify explicit route assignments against their source text."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from .draft_turn import scope_field_holds


COORD_FIELD_ORDER = (
    "start_point",
    "end_point",
    "oilfield_coordinates",
)
COORD_FIELDS = frozenset(COORD_FIELD_ORDER)

FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    "start_point": ("起始点", "开始点", "起点", "起始坐标", "开始坐标", "起始位置", "起始端"),
    "end_point": ("结束点", "终止点", "终点", "结束坐标", "终止坐标", "结束位置", "终止端"),
    "oilfield_coordinates": ("油田经纬度坐标", "油田经纬度", "油田坐标", "油田位置", "作业点坐标", "作业坐标", "作业点在"),
}
# In "change the start point to (...)" the named endpoint owns "to".
# Between two literals ("from (...) to (...)") it still labels the end.
_ENGLISH_POINT = r"(?:point|coordinates?|position)\b(?:\s+to\b)?"
ENGLISH_COORD_ANCHORS = {
    "start_point": rf"\b(?:start(?:ing)?\s+{_ENGLISH_POINT}|from\b(?=\s*[(（]))",
    "end_point": rf"\b(?:end(?:ing)?\s+{_ENGLISH_POINT}|to\b(?=\s*[(（]))",
    "oilfield_coordinates": r"\boilfield\s+(?:coordinates?|location)\b",
}

_ARABIC_NUM = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)"
_CHINESE_NUM = r"[负零〇一二两三四五六七八九十百千万点]+"
_VALUE = rf"(?:{_ARABIC_NUM}|{_CHINESE_NUM})"
# 无括号时必须有明确分隔标点（逗号、顿号、斜杠），避免将日期与时间（如 2026-08-20 15:00）误匹配为 (-20, 15)
_SEP_STRICT = r"(?:\s*[,，、/]\s*|\s*逗号\s*)"
_PAIR_RE = re.compile(
    rf"(?:[（(]\s*({_VALUE})\s*(?:{_SEP_STRICT}|\s+)\s*({_VALUE})\s*[）)]|"
    rf"({_VALUE}){_SEP_STRICT}({_VALUE}))"
)
_LAT_LON_RE = re.compile(
    rf"(?:纬度|北纬|lat(?:itude)?)\s*[:：=为是]?\s*({_VALUE})\s*度?"
    rf".{{0,30}}?"
    rf"(?:经度|东经|lon(?:gitude)?)\s*[:：=为是]?\s*({_VALUE})",
    re.IGNORECASE,
)
_LON_LAT_RE = re.compile(
    rf"(?:经度|东经|lon(?:gitude)?)\s*[:：=为是]?\s*({_VALUE})\s*度?"
    rf".{{0,30}}?"
    rf"(?:纬度|北纬|lat(?:itude)?)\s*[:：=为是]?\s*({_VALUE})",
    re.IGNORECASE,
)
_HEMISPHERE_COORD_RE = re.compile(
    rf"(?<![\w.+-])({_ARABIC_NUM})\s*°?\s*([NSEW])\s*[,，/ ]*\s*"
    rf"({_ARABIC_NUM})\s*°?\s*([NSEW])\b", re.IGNORECASE,
)

_CN_DIGITS = {
    "零": 0,
    "〇": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}
_CN_UNITS = {"十": 10, "百": 100, "千": 1000}


def is_coord_value(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    try:
        lat = float(value.get("lat"))
        lon = float(value.get("lon"))
    except (TypeError, ValueError):
        return False
    return _in_coord_range(lat, lon)


def parse_coord_value(value: Any) -> dict[str, float] | None:
    """Parse one coordinate value from a dict or a short string."""
    if isinstance(value, dict):
        return _normalize_coord(value.get("lat"), value.get("lon"))
    if not isinstance(value, str):
        return None
    return _extract_first_coord(value)


def parse_coordinate_updates(
    text: str,
    candidate_fields: set[str],
    current_state: dict[str, Any] | None = None,
    proposed_updates: dict[str, Any] | None = None,
) -> dict[str, dict[str, float]]:
    """
    Extract coordinate updates from the latest user text.

    Anchored phrases like "起始点19.8，113.5" are preferred. If there is no
    anchor and exactly one coordinate field is currently needed, a bare pair is
    assigned to that field.
    """
    # Bare coordinate pairs carry positional meaning.  Preserve the schema
    # order instead of deriving it from a hash-randomized set iteration.
    fields = [field for field in COORD_FIELD_ORDER if field in candidate_fields]
    if not text or not fields:
        return {}

    current_state = current_state or {}
    if set(fields).issubset(ROUTE_KEYS):
        edit = inspect_route(text, current_state)
        return {k: value for k, value in edit.points.items() if k in fields}
    proposed_updates = proposed_updates or {}
    results: dict[str, dict[str, float]] = {}

    for field in fields:
        parsed = parse_coord_value(proposed_updates.get(field))
        if parsed:
            results[field] = parsed

    anchors = _find_anchors(text, fields)
    for field, start, end in anchors:
        if field in results and is_coord_value(results[field]):
            continue
        segment_end = _next_anchor_start(anchors, start, default=len(text))
        coord = _extract_first_coord(text[end:segment_end])
        if coord:
            results[field] = coord

    unresolved = [
        field
        for field in fields
        if field not in results
        and not is_coord_value(proposed_updates.get(field))
        and not is_coord_value(current_state.get(field))
    ]

    if unresolved and not anchors:
        # 尝试从文本中提取所有坐标对，按顺序分配给未解决字段
        all_coords = _extract_all_coords(text)
        for field, coord in zip(unresolved, all_coords):
            results[field] = coord

    return results


def _find_anchors(text: str, fields: set[str]) -> list[tuple[str, int, int]]:
    anchors: list[tuple[str, int, int]] = []
    for field in fields:
        aliases = sorted(FIELD_ALIASES.get(field, ()), key=len, reverse=True)
        for alias in aliases:
            match = re.search(re.escape(alias), text)
            if match:
                anchors.append((field, match.start(), match.end()))
                break
        else:
            pattern = ENGLISH_COORD_ANCHORS.get(field)
            match = re.search(pattern, text, re.IGNORECASE) if pattern else None
            if match:
                anchors.append((field, match.start(), match.end()))
    anchors.sort(key=lambda item: item[1])
    return anchors


def _next_anchor_start(
    anchors: list[tuple[str, int, int]],
    current_start: int,
    default: int,
) -> int:
    for _, start, _ in anchors:
        if start > current_start:
            return start
    return default


def _extract_first_coord(text: str) -> dict[str, float] | None:
    match = _HEMISPHERE_COORD_RE.search(text)
    if match:
        first, first_dir, second, second_dir = match.groups()
        first_dir, second_dir = first_dir.upper(), second_dir.upper()
        if float(first) >= 0 and float(second) >= 0 and (first_dir in "NS") != (second_dir in "NS"):
            signed = {
                first_dir: float(first) * (-1 if first_dir in "SW" else 1),
                second_dir: float(second) * (-1 if second_dir in "SW" else 1),
            }
            lat = signed.get("N", signed.get("S"))
            lon = signed.get("E", signed.get("W"))
            return _normalize_coord(lat, lon)
        return None

    match = _LAT_LON_RE.search(text)
    if match:
        return _normalize_coord(match.group(1), match.group(2))

    match = _LON_LAT_RE.search(text)
    if match:
        return _normalize_coord(match.group(2), match.group(1))

    match = _PAIR_RE.search(text)
    if match:
        lat_val = match.group(1) or match.group(3)
        lon_val = match.group(2) or match.group(4)
        return _normalize_coord(lat_val, lon_val)

    return None


def _extract_all_coords(text: str) -> list[dict[str, float]]:
    """Extract ALL coordinate pairs from text in order of appearance."""
    coords: list[dict[str, float]] = []
    seen_spans: list[tuple[int, int]] = []

    def _overlaps(start: int, end: int) -> bool:
        return any(s < end and start < e for s, e in seen_spans)

    # 1. 优先匹配 北纬X度，东经Y度 格式（全文 findall）
    for match in _LAT_LON_RE.finditer(text):
        if not _overlaps(match.start(), match.end()):
            coord = _normalize_coord(match.group(1), match.group(2))
            if coord:
                coords.append(coord)
                seen_spans.append((match.start(), match.end()))

    # 2. 匹配 东经X度，北纬Y度 格式
    for match in _LON_LAT_RE.finditer(text):
        if not _overlaps(match.start(), match.end()):
            coord = _normalize_coord(match.group(2), match.group(1))
            if coord:
                coords.append(coord)
                seen_spans.append((match.start(), match.end()))

    # 3. 若无带标注的格式，回退到纯数字对
    if not coords:
        for match in _PAIR_RE.finditer(text):
            if not _overlaps(match.start(), match.end()):
                lat_val = match.group(1) or match.group(3)
                lon_val = match.group(2) or match.group(4)
                coord = _normalize_coord(lat_val, lon_val)
                if coord:
                    coords.append(coord)
                    seen_spans.append((match.start(), match.end()))

    # 按文本出现顺序排序
    paired = sorted(zip(seen_spans, coords), key=lambda x: x[0][0])
    return [c for _, c in paired]


def _normalize_coord(lat_raw: Any, lon_raw: Any) -> dict[str, float] | None:
    lat = _parse_number(lat_raw)
    lon = _parse_number(lon_raw)
    if lat is None or lon is None:
        return None
    if not _in_coord_range(lat, lon):
        return None
    return {"lat": lat, "lon": lon}


def _in_coord_range(lat: float, lon: float) -> bool:
    return -90 <= lat <= 90 and -180 <= lon <= 180


def _parse_number(value: Any) -> float | None:
    if isinstance(value, (int, float)):
        return float(value)
    if not isinstance(value, str):
        return None

    text = value.strip()
    if not text:
        return None

    try:
        return float(text)
    except ValueError:
        return _parse_chinese_number(text)


def _parse_chinese_number(text: str) -> float | None:
    negative = text.startswith("负")
    if negative:
        text = text[1:]
    if not text:
        return None

    if "点" in text:
        integer_text, decimal_text = text.split("点", 1)
    else:
        integer_text, decimal_text = text, ""

    integer = _parse_chinese_integer(integer_text) if integer_text else 0
    if integer is None:
        return None

    decimal = 0.0
    if decimal_text:
        factor = 0.1
        for char in decimal_text:
            digit = _CN_DIGITS.get(char)
            if digit is None:
                return None
            decimal += digit * factor
            factor /= 10

    result = integer + decimal
    return -result if negative else result


def _parse_chinese_integer(text: str) -> int | None:
    if not text:
        return 0
    if all(char in _CN_DIGITS for char in text):
        return int("".join(str(_CN_DIGITS[char]) for char in text))

    total = 0
    section = 0
    number = 0
    for char in text:
        if char in _CN_DIGITS:
            number = _CN_DIGITS[char]
        elif char in _CN_UNITS:
            unit = _CN_UNITS[char]
            section += (number or 1) * unit
            number = 0
        elif char == "万":
            total += (section + number or 1) * 10000
            section = 0
            number = 0
        else:
            return None
    return total + section + number


def format_coord_display(val: Any) -> str | None:
    """Format a coordinate value into natural language: '北纬 19.8 度，东经 113.2 度'"""
    if val is None:
        return None

    if isinstance(val, str):
        val_str = val.strip()
        if not val_str:
            return None
        if ("北纬" in val_str or "南纬" in val_str) and ("东经" in val_str or "西经" in val_str):
            return val_str
        if val_str.startswith("{") and val_str.endswith("}"):
            try:
                import json
                val = json.loads(val_str)
            except Exception:
                pass

    if isinstance(val, dict):
        lat = val.get("lat") if "lat" in val else val.get("latitude")
        lon = val.get("lon") if "lon" in val else val.get("longitude")
        if lat is not None and lon is not None:
            try:
                lat_f = float(lat)
                lon_f = float(lon)
                lat_dir = "北纬" if lat_f >= 0 else "南纬"
                lon_dir = "东经" if lon_f >= 0 else "西经"
                lat_val = int(abs(lat_f)) if abs(lat_f).is_integer() else abs(lat_f)
                lon_val = int(abs(lon_f)) if abs(lon_f).is_integer() else abs(lon_f)
                return f"{lat_dir} {lat_val} 度，{lon_dir} {lon_val} 度"
            except (ValueError, TypeError):
                pass
    elif isinstance(val, (list, tuple)) and len(val) == 2:
        try:
            lat_f = float(val[0])
            lon_f = float(val[1])
            lat_dir = "北纬" if lat_f >= 0 else "南纬"
            lon_dir = "东经" if lon_f >= 0 else "西经"
            lat_val = int(abs(lat_f)) if abs(lat_f).is_integer() else abs(lat_f)
            lon_val = int(abs(lon_f)) if abs(lon_f).is_integer() else abs(lon_f)
            return f"{lat_dir} {lat_val} 度，{lon_dir} {lon_val} 度"
        except (ValueError, TypeError):
            pass
    return None


def format_slot_display_value(key: str, val: Any) -> str:
    """Format any slot value into user-facing natural language."""
    if val is None or val == "":
        return "暂无"

    # 1. Coordinates
    coord_fmt = format_coord_display(val)
    if coord_fmt is not None:
        return coord_fmt

    # 2. Water depth / numeric fields with unit
    if key == "water_depth" or "depth" in key:
        if isinstance(val, (int, float)):
            num_val = int(val) if isinstance(val, float) and val.is_integer() else val
            return f"{num_val} 米"
        elif isinstance(val, str):
            val_str = val.strip()
            if val_str.endswith("米"):
                return val_str
            try:
                f_val = float(val_str)
                num_val = int(f_val) if f_val.is_integer() else f_val
                return f"{num_val} 米"
            except ValueError:
                return val_str

    # 3. Specification dict
    if isinstance(val, dict):
        if "display_value" in val and val["display_value"]:
            return str(val["display_value"])
        if "value" in val and "unit" in val:
            return f"{val['value']} {val['unit']}"
        import json
        return json.dumps(val, ensure_ascii=False)

    # 4. List values
    if isinstance(val, list):
        formatted_items = []
        for item in val:
            if isinstance(item, dict):
                item_fmt = format_coord_display(item)
                if item_fmt:
                    formatted_items.append(item_fmt)
                elif "display_value" in item:
                    formatted_items.append(str(item["display_value"]))
                else:
                    import json
                    formatted_items.append(json.dumps(item, ensure_ascii=False))
            else:
                formatted_items.append(str(item))
        return "、".join(formatted_items)

    return str(val)



# Route coordinates are a single edit, distinct from oilfield centre lookup.
ROUTE_KEYS = ("start_point", "end_point")
_ROUTE_LABEL = re.compile("|".join(
    f"(?P<{key}>" + "|".join((*FIELD_ALIASES[key], ENGLISH_COORD_ANCHORS[key])) + ")"
    for key in ROUTE_KEYS
), re.I)
_PREFIX = re.compile(
    r"(?:(?:请|帮我|把|将|本次|本轮|的|再|并|和|以及|同时|重新|设置|设定|填写|补充|补上|更新|修改|更改|调整|位置|坐标|经纬度|为|到|改为|(?:please\s+)?(?:change|set|update)(?:\s+the)?\b|and\b)|[，,；;：:。！!、\s])*",
    re.I,
)
_VALUE_PREFIX = re.compile(
    r"\s*(?:的)?(?:经纬度|坐标|位置)?\s*(?:确认是|修改为|更改为|调整为|设置为|设为|改成|改为|改到|为|是|to|is)?\s*[:：=]?\s*", re.I)
_AXES = re.compile(
    rf"(?:纬度|北纬|lat(?:itude)?)\s*[:：=为是]?\s*({_VALUE})\s*°?度?[,，、\s]*"
    rf"(?:经度|东经|lon(?:gitude)?)\s*[:：=为是]?\s*({_VALUE})\s*°?度?|"
    rf"(?:经度|东经|lon(?:gitude)?)\s*[:：=为是]?\s*({_VALUE})\s*°?度?[,，、\s]*"
    rf"(?:纬度|北纬|lat(?:itude)?)\s*[:：=为是]?\s*({_VALUE})\s*°?度?", re.I)
_REFERENCE_ONLY = re.compile(
    r"只查|查询|查看|请问|能否|可否|能不能|是否|可行|合理吗|可以吗|[吗？?]|如果|假如|假设|举例|示例|"
    r"原话|转述|引用|上次的记录|历史记录|稍后再|之后再|等[^。；]{0,16}(?:批准|确认|审批)|说[过：:“]|先别|先不|暂不|暂缓|不要|不用|别改|不改|仅供|等我确认|待确认|"
    r"待定|还没决定|尚未确定|不修改|不写入|不保存|[“”「」]|\b(?:if|example|don't|do not)\b", re.I)
_INVALID_ROUTE = "起止坐标未修改。请核对每个点的纬度（-90 至 90）和经度（-180 至 180），例如起点(17.6,111)。"


@dataclass(frozen=True)
class RouteEdit:
    """Parsed evidence. Only a complete, independent edit may override routing."""

    points: dict[str, dict[str, float]] = field(default_factory=dict)
    standalone: bool = False
    issue: str = ""
    reference: bool = False
    deferred: tuple[str, ...] = ()
    unassigned_point: dict[str, float] | None = None

    def reconcile(self, extraction, text):
        if not self.points:
            # Unrelated numbers and locations do not identify either endpoint.
            # Preserve legacy handling of non-numeric aliases and invalid input.
            if self.deferred or not _ROUTE_LABEL.search(text):
                extraction["slot_candidates"] = [
                    c for c in extraction.get("slot_candidates", [])
                    if not isinstance(c, dict) or c.get("canonical_key") not in ROUTE_KEYS
                ]
            return
        # A coordinate-only turn cannot authorize a change to the task, tools
        # or the other endpoint, even if the model invents extra candidates.
        if self.standalone:
            extraction.update(slot_candidates=[], list_mutations=[], unresolved=[])
        items = [c for c in extraction.get("slot_candidates", [])
                 if c.get("canonical_key") not in COORD_FIELDS]
        for key, value in self.points.items():
            items.append(dict(raw_key=key, canonical_key=key, raw_value=text, normalized_value=value,
                              confidence=1.0, resolution_method="canonical_exact"))
        extraction["slot_candidates"] = items


def _route_value(text):
    match = _AXES.match(text)
    if match:
        lat, lon, reverse_lon, reverse_lat = match.groups()
        return _normalize_coord(lat or reverse_lat, lon or reverse_lon), match.end()
    match = _HEMISPHERE_COORD_RE.match(text) or _PAIR_RE.match(text)
    if match:
        return _extract_first_coord(match[0]), match.end()
    return None, 0


def _ordered_route(text, current):
    """Two unlabelled pairs follow schema order. A single pair needs one open slot."""
    header = re.match(r"(?:设置)?(?:起止(?:点|坐标)(?:分别)?[为是：:]?|从)\s*", text)
    if header:
        text = text[header.end():]
    first, end = _route_value(text)
    if not end:
        return RouteEdit()
    tail = text[end:].strip(" ，,。；;\n")
    values = [first]
    if tail:
        tail = re.sub(r"^(?:到|至|和)\s*", "", tail)
        second, used = _route_value(tail)
        if not used or used != len(tail):
            return RouteEdit(issue=_INVALID_ROUTE) if header else RouteEdit()
        values.append(second)
    if not all(values) or (header and len(values) != 2):
        return RouteEdit(issue=_INVALID_ROUTE)
    fields = list(ROUTE_KEYS) if header else [k for k in ROUTE_KEYS if not is_coord_value(current.get(k))]
    if len(fields) != len(values):
        if len(values) == 1:
            point = values[0]
            return RouteEdit(issue=(f"我读到了纬度 {point['lat']}、经度 {point['lon']}，"
                                    "只是还不确定该填在哪一栏。这是路线的起点还是终点？"),
                             unassigned_point=point)
        return RouteEdit(issue="这两组坐标分别对应哪一端？请标明起点和终点，我再更新路线。")
    return RouteEdit(dict(zip(fields, values)), standalone=True)


def inspect_route(text, current):
    """Bind each literal to its own label. Never borrow numbers from another clause."""
    if _REFERENCE_ONLY.search(text):
        scoped, deferred = scope_field_holds(text)
        if deferred:
            # A second route label may be part of a contested pair. Never
            # validate the remaining point in isolation in that case.
            if not _ROUTE_LABEL.search(scoped) and not _REFERENCE_ONLY.search(scoped):
                return RouteEdit(reference=True, deferred=deferred)
        else:
            text = scoped
    anchors = list(_ROUTE_LABEL.finditer(text))
    if not anchors:
        return _ordered_route(text.strip(), current)

    if not re.search(r"[0-9（(]|北纬|东经|纬度|经度|NaN|不变|沿用原值|保持原样|不动|待定|还没决定|尚未确定|稍后再", text, re.I):
        return RouteEdit()
    if _REFERENCE_ONLY.search(text):
        if re.search(r"请问|能否|是否|可以吗|合理吗|可行|[？?]", text) and re.search(r"[0-9（(]", text):
            # A hypothetical pair can be parsed but has never gone through
            # the task validator. Never expose it as an authorized update.
            preview = _labelled_route(text, anchors)
            status = preview.issue or "本轮未修改起止坐标。"
            return RouteEdit(reference=True, issue=(
                status + "本轮未进行作业可行性校验。请确认要写入的坐标，补齐任务参数后查看校验结果。"
            ))
        return RouteEdit(reference=True)
    return _labelled_route(text, anchors)


# A date starts a separate field. Recognize the boundary only, leaving
# calendar validation and the original text to the time parser.
_DATE_AFTER_POINT = re.compile(
    r"(?:[，,；;。\s]+)\d{4}(?:年\d{1,2}月\d{1,2}[日号]|"
    r"-\d{1,2}-\d{1,2}(?![\d./-])|/\d{1,2}/\d{1,2}(?![\d./-]))"
)
_EXTRA_COORD = re.compile(r"[\s,，;；、。]*(?:[().（）+\d/-]|北纬|东经|纬度|经度)")


def _labelled_route(text, anchors):
    independent = bool(_PREFIX.fullmatch(text[:anchors[0].start()]))
    points = {}
    unchanged = set()
    for i, anchor in enumerate(anchors):
        key = anchor.lastgroup
        stop = anchors[i+1].start() if i+1 < len(anchors) else len(text)
        segment = _VALUE_PREFIX.sub("", text[anchor.end():stop], count=1)
        if re.fullmatch(r"(?:保持不变|不变|沿用原值|保持原样|不动)[，,；;。！!\s]*", segment):
            if key in points:
                return RouteEdit(issue="同一端点同时要求修改和保留，本轮未修改。")
            unchanged.add(key)
            continue
        if key in unchanged:
            return RouteEdit(issue="同一端点同时要求修改和保留，本轮未修改。")
        value, end = _route_value(segment)
        if not value:
            return RouteEdit(issue=_INVALID_ROUTE)
        tail = segment[end:]
        # Consume one sentence stop only after a complete literal. A
        # fractional remainder like ".2" is still competing numeric evidence.
        tail = re.sub(r"^\s*\.(?=\s|$)", "", tail, count=1)
        if not _PREFIX.fullmatch(tail):
            if _EXTRA_COORD.match(tail) and not _DATE_AFTER_POINT.match(tail):
                return RouteEdit(issue=_INVALID_ROUTE)
            independent = False
        if key in points and points[key] != value:
            return RouteEdit(issue="同一端点出现不同坐标，本轮未修改。请分别给出一个起点和一个终点。")
        points[key] = value
    return RouteEdit(points, standalone=independent) if points else RouteEdit(reference=True)
