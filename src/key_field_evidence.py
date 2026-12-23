"""Reconcile explicit assignments with untrusted proposals inside a scoped WRITE."""
from dataclasses import dataclass
import re

from . import decision_trace
from .draft_turn import stated_in_draft_text
from .depth_measurement import DEPTH as _DEPTH, depth_value, measurements
from .normalizer import FieldNormalizer

LABELS = {"water_depth": "水深", "cable_type": "管缆类型", "wellhead_id": "井口编号"}
REVIEW = "key_field_review"
_SPLIT = re.compile(r"[,，;；。！!\n]")
_PREFIX = r"(?:请)?(?:把|将)?"
_SET = r"\s*(?:(?:修改|调整|改|设定|设置|设)[成为]|为|是|[:：])?\s*"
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


# A correction may supply the value in the immediately following clause.
# Keep the source text for provenance and never link across a sentence or field.
_CORRECTION = re.compile(
    r"(?:请)?(?:把|将)?(?:作业)?水深\s*"
    r"(?:(?:我)?(?:刚才|之前|刚刚)?(?:报错了?|说错了?|填错了?|写错了?|有误)"
    r"|(?:\d+(?:\.\d+)?)\s*(?:米|m)(?:说错了?|报错了?|不对))?"
    r"\s*[,，]\s*(?:请)?(?:重新)?(?:改成|改为|修改为|调整为|设置为|应该是|实际是|正确的是)\s*(.+)", re.I,
)
_OTHER_LENGTH = re.compile(
    r"(?:管线|管缆|电缆|海缆|管道|线路|航线|作业|巡检|安全|水平|垂直|离底)?"
    r"(?:长度|距离|管径|直径|宽度|高度|距海底|离海底|航程|里程|间距)"
    r"|\b(?:distance|length|width|height|diameter|spacing)\b", re.I,
)
_KEEP_REST = re.compile(r"(?:其他|其它|其余)(?:参数|条件|设置)?(?:保持不变|不变|照旧|按原来(?:的记|的|办)?)")


def _other_measurement(clause):
    label = _OTHER_LENGTH.match(clause)
    if not label:
        return False
    token = re.sub(r"^(?:为|是|[:：]|is\b)\s*", "", clause[label.end():].strip(), flags=re.I)
    return bool(_DEPTH.fullmatch(token))


def depth_clauses(text):
    """Return only whole, locally bound assignments. Unmatched clauses stay visible to vetoes."""
    clauses = []
    for sentence in re.split(r"[;；。！!\n]", text):
        parts = [p.strip() for p in re.split(r"[,，]", sentence)]
        i = 0
        while i < len(parts):
            if i + 1 < len(parts):
                pair = _CORRECTION.fullmatch(parts[i] + "，" + parts[i+1])
                if pair and _DEPTH.fullmatch(pair[1]):
                    clauses.append("水深改为" + pair[1])
                    i += 2
                    continue
            if parts[i]:
                clauses.append(parts[i])
            i += 1
    return clauses


def depth_only_edit(text):
    """May promote a planner miss only when all remaining clauses are accounted for."""
    parts = [part for part in depth_clauses(text)
             if not _other_measurement(part) and not _KEEP_REST.fullmatch(part)]
    return len(parts) == 1 and _assignment("water_depth", parts[0], {}) is not None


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


def _scoped_depth(text):
    """Bind a model proposal only to one complete measurement in its own clause.

    Keep the actual user span for strict downstream evidence checks. This path
    never creates a write when the model omitted the field.
    """
    if _OTHER_LENGTH.search(text):
        return None
    spans = list(measurements(text))
    if len(spans) != 1:
        return None
    span = spans[0]
    prefix = _SPLIT.split(text[:span.start])[-1]
    if not re.search(r"(?:水深|深度|\bdepth\b|下潜)" + _SET + r"(?:(?:is|to)\s+)?$", prefix, re.I):
        return None
    if not re.match(r"\s*(?:$|[,，;；。！!\n]|吧|就行)", text[span.end:]):
        return None
    return Evidence(span.raw, span.metres)


def _supported(key, text, candidate, catalog):
    """Allow contextual answers, but not an arbitrary field from e.g. a robot ID."""
    value = str(candidate.get("normalized_value", "")).strip()
    raw = str(candidate.get("raw_value", "")).strip()
    if key == "water_depth":
        # Never borrow a number from another measurement. Explicit depth
        # assignments have already taken the verified path above this fallback.
        if _OTHER_LENGTH.search(text):
            return False
        labelled = [c for c in _SPLIT.split(text) if re.search(r"深度|水深|\bdepth\b|下潜", c, re.I)]
        if labelled:
            # Preserve the established invalid-input conflict/cancel path.
            # A non-numeric proposal for an explicit attempted edit must reach
            # the normalizer, but cannot authorize a new numeric value.
            if raw and raw in text and not _DEPTH.search(value) and not re.search(
                r"[-+]?\d+(?:\.\d+)?\s*(?:m|米|公尺)?$", value, re.I
            ) and re.search(r"水深(?:改为|改成|修改为|调整为)", text):
                return True
            spans = [span for clause in labelled for span in measurements(clause)]
            if spans:
                return len(spans) == 1 and _matches(key, candidate, Evidence(spans[0].raw, spans[0].metres), catalog)
            if _DEPTH.fullmatch(raw):
                return False
            return any(re.search(r"\d|[一二两三四五六七八九十百千零]|\b(?:one|two|three|hundred|thousand)\b",
                                 c, re.I) for c in labelled)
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
              allow_implicit_cable=True, strict_scope=False, excluded_depths=frozenset()):
    """Return canonical candidates, fields needing review and verified keys.

    Compare every proposal before the extractor collapses duplicate keys.
    Only a unique, syntactically complete assignment can repair an omission.
    """
    fields = {f["key"]: f for f in required if f.get("key") in LABELS}
    catalog = _catalog(fields.get("cable_type", {}))
    original = [c.strip() for c in _SPLIT.split(text) if c.strip()]
    result = list(candidates)
    blocked, verified = set(), {}
    for key in fields:
        clauses = depth_clauses(text) if key == "water_depth" else original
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
            if found and any(_DEPTH.search(c) and not _other_measurement(c)
                             for c in clauses if c not in related):
                denied = True
            if denied and related:
                decision_trace.depth("held")
        if denied:
            result = [c for c in result if c not in proposals]
            continue
        ambiguous = len({e.value for e in found}) > 1 or (len(related) > 1 and len(found) < len(related))
        if key == "water_depth" and proposals and not found and not ambiguous:
            scoped = _scoped_depth(text)
            if scoped:
                found = [scoped]
                # Mixed turns may contain a matching proposal and a copied
                # measurement from discarded background. Never ignore a
                # conflicting candidate based on the scoped text alone.
                if strict_scope and excluded_depths and any(
                    _matches(key, item, scoped, catalog) for item in proposals
                ):
                    result = [c for c in result if c not in proposals]
                    proposals = [
                        item for item in proposals
                        if not any(_echoes_saved_depth(item, value) for value in excluded_depths)
                    ]
        if not found and not ambiguous:
            if proposals:
                result = [c for c in result if c not in proposals or (
                    _supported(key, text, c, catalog)
                    and (not strict_scope or stated_in_draft_text(c.get("raw_value"), text))
                )]
                if key == "water_depth":
                    decision_trace.depth("context" if any(c in result for c in proposals) else "unbound")
            continue
        result = [c for c in result if c not in proposals]
        # A single explicit assignment can supersede a stale model echo.
        # Keep every other candidate subject to the usual agreement check.
        if (key == "water_depth" and len(related) == 1 and len(found) == 1
                and found[0].value != current_depth and _assignment(key, related[0], catalog) == found[0]):
            original_count = len(proposals)
            proposals = [p for p in proposals if not _echoes_saved_depth(p, current_depth)]
            decision_trace.depth("echo" if len(proposals) < original_count else
                                 "matched" if proposals else "omitted")
        if ambiguous or found[0].value is None or not all(_matches(key, p, found[0], catalog) for p in proposals):
            if key == "water_depth":
                decision_trace.depth("ambiguous" if ambiguous else "disagreement")
            blocked.add(key)
            continue
        evidence = found[0]
        verified[key] = evidence.value
        result.append(dict(canonical_key=key, raw_key=key, raw_value=evidence.raw,
                           normalized_value=evidence.value, confidence=1.0, resolution_method="rule_parser"))
    return result, sorted(blocked), verified


def message(key):
    if key == "water_depth":
        return "水深数值或单位存在冲突，未修改。请重新确认水深，单独给出一个数值和单位。"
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
