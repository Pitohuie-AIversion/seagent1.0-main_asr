"""Reconcile explicit assignments with untrusted proposals inside a scoped WRITE."""
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import re

from .draft_turn import stated_in_draft_text
from .duration_parser import parse_chinese_number
from .normalizer import FieldNormalizer

LABELS = {"water_depth": "水深", "cable_type": "管缆类型", "wellhead_id": "井口编号"}
REVIEW = "key_field_review"
_SPLIT = re.compile(r"[,，;；。！!\n]")
_PREFIX = r"(?:请)?(?:把|将)?"
_SET = r"\s*(?:(?:修改|调整|改|设定|设置|设)[成为]|为|是|[:：])?\s*"
_DEPTH = re.compile(r"(?P<number>[0-9]{1,7}(?:\.[0-9]+)?|[一二两三四五六七八九十百千零]{1,12})\s*"
                    r"(?P<unit>千米|公里|km|米|m|英尺|ft|feet)", re.I)
_FACTORS = {"千米": "1000", "公里": "1000", "km": "1000", "英尺": "0.3048", "feet": "0.3048", "ft": "0.3048"}
_ASSIGN = {
    "water_depth": re.compile(_PREFIX + r"(?:(?:修改|设置|调整)?(?:作业)?水深(?:深度)?|(?:water\s+)?depth)"
                              + _SET + r"(?:is\s+|to\s+)?(.+)", re.I),
    "cable_type": re.compile(_PREFIX + r"(?:修改|设置|调整)?(?:管缆|电缆|管道)类型" + _SET + r"(.+)"),
    "wellhead_id": re.compile(_PREFIX + r"(?:(?:修改|设置|调整)|[一-龥A-Za-z0-9-]{1,25}(?:气田|油田))?井口(?:编号)?" + _SET + r"(.+)"),
}
_WELL = re.compile(r"[A-Za-z]{1,5}-?\d{1,6}(?:-[A-Za-z0-9]{1,6})?")
_HOLD = re.compile(r"不要|别改|先别|暂不|暂缓|不改|不用|无需|不写|不设置|不是|不确定|不超过|不少于|大于|小于|至少|最多|禁止|保持不变|取消|"
                   r"假如|比如|如果|例如|假设|示例|转述|原话|[？?“”‘]|或者|还是|也许|可能|待定|能否|是否|不填|不变|参考原值|稍后提供|还没想好")
_ALTERNATIVES = re.compile(r"或|还是|[、~～]|(?:至|到|和)(?=\s*[A-Za-z0-9])")


@dataclass(frozen=True)
class Evidence:
    raw: str
    value: object


def depth_value(text):
    """Parse the entire token. A bare normalized number is always in metres."""
    match = _DEPTH.fullmatch(text)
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


def _catalog(field):
    allowed = field.get("allowed_values") or []
    aliases = {**{v: v for v in allowed}, **(field.get("alias_mappings") or {})}
    return {FieldNormalizer.make_match_key(k): v for k, v in aliases.items() if v in allowed}


def _parse(key, raw, catalog):
    if key == "water_depth":
        return depth_value(raw)
    if key == "wellhead_id":
        return raw.upper() if _WELL.fullmatch(raw) else None
    return catalog.get(FieldNormalizer.make_match_key(raw))


def _assignment(key, clause, catalog):
    match = _ASSIGN[key].fullmatch(clause)
    if not match:
        return None
    raw = match[1].strip()
    if key == "water_depth" and not _DEPTH.fullmatch(raw):
        return None
    value = _parse(key, raw, catalog)
    if value is not None:
        return Evidence(raw, value)
    return None


def assignment_fact(clause, schema):
    """Share exact value and unit parsing with the pre-write intake decision."""
    for key in LABELS:
        if key in schema and (fact := _assignment(key, clause, _catalog(schema[key]))):
            return key, fact.value
    return None


_CABLE_REQUEST = re.compile(
    r"(?:请\s*)?(?:准备|安排|发起|开展|创建)\s*(?:一条|一项|一次)?\s*"
    r"([^，,；;。.!！\n]+?)\s*(巡检|埋设)(?:任务|作业)?"
)


def cable_request(clause):
    """Parse one complete action clause. Callers verify the type against the catalog."""
    match = _CABLE_REQUEST.fullmatch(clause.strip())
    if match:
        return match[1].strip(), "管缆" + match[2]
    return None


def _implicit_cables(message, catalog):
    if re.search(
        r"[?？]|如果|假如|假设|能否|是否|不要|不是|取消|\b(?:if|maybe|do not|don't|without|instead of|rather than)\b",
        message, re.I,
    ):
        return []
    phrases = re.findall(
        r"(?:^|[,;.!]\s*)\s*(?:use\s+(?:an?\s+|the\s+)?|"
        r"(?:set\s+the\s+)?(?:cable|pipeline)\s+type\s*(?::|is\b|to\b)\s*)([^,;.!?\n]+)",
        message, re.I,
    )
    phrases.extend(request[0] for part in re.split(r"[，,；;。.!！\n]", message)
                   if (request := cable_request(part)))

    return [Evidence(phrase.strip(), catalog[key]) for phrase in phrases
            if (key := FieldNormalizer.make_match_key(phrase)) in catalog]


def _matches(key, proposal, evidence, catalog):
    value = proposal.get("normalized_value")
    if isinstance(value, bool) or not isinstance(value, (str, float, int)):
        return False
    normalized = _parse(key, str(value).strip(), catalog)
    if normalized != evidence.value:
        return False
    raw = str(proposal.get("raw_value", "")).strip()
    # A model may return a bare magnitude or a canonical value as its raw span.
    if key == "water_depth" and not _DEPTH.fullmatch(raw):
        return True
    original = _parse(key, raw, catalog)
    return original is None or original == evidence.value


def _echoes_saved_depth(proposal, saved):
    """Only discard a complete copy of the prior depth, never a unit conflict."""
    if saved is None or isinstance(saved, bool):
        return False
    value = proposal.get("normalized_value")
    raw = proposal.get("raw_value")
    return (depth_value(str(value).strip()) == saved
            and (raw is None or depth_value(str(raw).strip()) == saved))


def _supported(key, text, candidate, catalog):
    """Allow contextual answers, but not an arbitrary field from e.g. a robot ID."""
    value = str(candidate.get("normalized_value", "")).strip()
    raw = str(candidate.get("raw_value", "")).strip()
    if key == "water_depth":
        if not re.search(r"水深|下潜|\bdepth\b", text, re.I) and re.search(
            r"长度|距离|管径|直径|宽度|高度|距海底|离海底|航程|里程|\b(?:distance|length|width|height|diameter)\b", text, re.I
        ):
            return False
        depth_clauses = [c for c in _SPLIT.split(text) if re.search(r"深度|水深|\bdepth\b|下潜", c, re.I)]
        if depth_clauses:
            # Preserve the established invalid-input conflict/cancel path.
            # A non-numeric proposal for an explicit attempted edit must reach
            # the normalizer, but cannot authorize a new numeric value.
            if raw and raw in text and not _DEPTH.search(value) and not re.search(
                r"[-+]?\d+(?:\.\d+)?\s*(?:m|米|公尺)?$", value, re.I
            ) and re.search(r"水深(?:改为|改成|修改为|调整为)", text):
                return True
            if raw and raw in text and _DEPTH.fullmatch(raw) and depth_value(raw) == depth_value(value):
                return True
            return any(re.search(r"\d|[一二两三四五六七八九十百千零]|\b(?:one|two|three|hundred|thousand)\b",
                                 c, re.I) for c in depth_clauses)
        return bool(re.search(r"(?:\d|[一二两三四五六七八九十百千])\s*(?:米|公里|英尺|km\b|m\b|ft\b|feet\b|met(?:er|re)s?\b)", text, re.I)
                    or re.fullmatch(r"\s*\d+(?:\.\d+)?[。！!]?\s*", text))
    if key == "wellhead_id":
        return bool(value and re.search(r"(?<![A-Za-z0-9-])" + re.escape(value) + r"(?![A-Za-z0-9-])", text, re.I))
    if raw and raw in text and re.fullmatch(r"第?[一二三四五六七八九十0-9]+(?:个|项)?", raw):
        # Only the downstream visible-options resolver may accept an ordinal.
        return True
    if raw and raw in text and len(raw) >= 2 and {v for v in catalog.values() if raw in v} == {value}:
        return True
    return bool((value and value in text) or (raw and raw in text and (
        catalog.get(FieldNormalizer.make_match_key(raw)) == value or re.search(r"[a-zA-Z]", raw)
    )) or re.fullmatch(r"(?:第)?[一二三123](?:个|项)?[。!]?", text))


def reconcile(text, required, candidates, *, literal_depth=None, current_depth=None, uncertain=False,
              allow_implicit_cable=True, strict_scope=False):
    """Return canonical candidates, fields needing review and verified keys.

    Compare every proposal before the extractor collapses duplicate keys.
    Only a unique, syntactically complete assignment can repair an omission.
    """
    fields = {f["key"]: f for f in required if f.get("key") in LABELS}
    catalog = _catalog(fields.get("cable_type", {}))
    clauses = [c.strip() for c in _SPLIT.split(text) if c.strip()]
    result = list(candidates)
    blocked, verified = set(), {}
    for key in fields:
        proposals = [c for c in result if isinstance(c, dict) and str(c.get("canonical_key")).strip() == key]
        related = [c for c in clauses if (LABELS[key] in c or
                   (key == "water_depth" and re.search(r"\bdepth\b", c, re.I)) or
                   (key == "wellhead_id" and "井口" in c) or (key == "cable_type" and re.search(r"(电缆|管道)类型", c)))]
        found = [e for c in related if (e := _assignment(key, c, catalog))]
        if key == "cable_type" and (allow_implicit_cable or found):
            found.extend(_implicit_cables(text, catalog))
        if key == "water_depth" and literal_depth:
            found = [Evidence(literal_depth, depth_value(literal_depth))]
        denied = any(_HOLD.search(c) or _ALTERNATIVES.search(c) for c in related)
        if related and re.search(r"[,，;；]\s*(?:先别改|暂不修改|(?:先)?不要(?:修改|改)|或(?:者)?|还是|可以吗|合适吗)"
                                 r"|比如|假如|假设|如果|例如|示例", text):
            denied = True
        if key == "water_depth":
            denied |= uncertain
            if found and any(
                _DEPTH.search(c) for c in clauses if c not in related
            ):
                denied = True
        if denied:
            result = [c for c in result if c not in proposals]
            continue
        ambiguous = len({e.value for e in found}) > 1 or (len(related) > 1 and len(found) < len(related))
        if not found and not ambiguous:
            if proposals:
                result = [c for c in result if c not in proposals or (
                    _supported(key, text, c, catalog)
                    and (not strict_scope or stated_in_draft_text(c.get("raw_value"), text))
                )]
            continue
        result = [c for c in result if c not in proposals]
        # A single explicit assignment can supersede a stale model echo.
        # Keep every other candidate subject to the usual agreement check.
        if (key == "water_depth" and len(related) == 1 and len(found) == 1
                and found[0].value != current_depth and _assignment(key, related[0], catalog) == found[0]):
            proposals = [p for p in proposals if not _echoes_saved_depth(p, current_depth)]
        if ambiguous or found[0].value is None or not all(_matches(key, p, found[0], catalog) for p in proposals):
            blocked.add(key)
            continue
        evidence = found[0]
        verified[key] = evidence.value
        result.append(dict(canonical_key=key, raw_key=key, raw_value=evidence.raw,
                           normalized_value=evidence.value, confidence=1.0, resolution_method="rule_parser"))
    return result, sorted(blocked), verified


def message(key):
    return f"{LABELS[key]}与原文不一致或有多个值，未修改，请重新确认{LABELS[key]}"


def pending(items):
    return {x["field"] for x in items if isinstance(x, dict) and x.get("kind") == REVIEW
            and x.get("field") in LABELS}


def reviews(previous, blocked, verified, slots):
    waiting = set(previous) | set(blocked)
    for key, value in verified.items():
        slot = slots.get(key)
        if slot and slot.status == "valid" and slot.value == value:
            waiting.discard(key)
        else:
            waiting.add(key)
    return [{"kind": REVIEW, "field": key, "message": message(key)} for key in sorted(waiting)]
