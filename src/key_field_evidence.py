"""Reconcile explicit assignments with untrusted proposals inside a scoped WRITE."""
from dataclasses import dataclass
import re

from . import decision_trace
from .draft_turn import stated_in_draft_text
from . import depth_decision
from .normalizer import FieldNormalizer

LABELS = {"water_depth": "水深", "cable_type": "管缆类型", "wellhead_id": "井口编号"}
REVIEW = "key_field_review"
_SPLIT = re.compile(r"[,，;；。！!\n]")
_PREFIX = r"(?:请)?(?:把|将)?"
_SET = r"\s*(?:(?:修改|调整|改|设定|设置|设)[成为]|为|是|[:：])?\s*"
_ASSIGN = {
    "cable_type": re.compile(_PREFIX + r"(?:修改|设置|调整)?(?:管缆|电缆|管道)类型" + _SET + r"(.+)"),
    "wellhead_id": re.compile(_PREFIX + r"(?:(?:修改|设置|调整)|[一-龥A-Za-z0-9-]{1,25}(?:气田|油田))?井口(?:编号)?" + _SET + r"(.+)"),
}
_WELL = re.compile(r"[A-Za-z]{1,5}-?\d{1,6}(?:-[A-Za-z0-9]{1,6})?|[0-9]{1,6}号井口")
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


def wellhead_id(raw):
    return raw.upper() if _WELL.fullmatch(raw) else None


def _parse(key, raw, catalog):
    if key == "wellhead_id":
        return wellhead_id(raw)
    return catalog.get(FieldNormalizer.make_match_key(raw))


def _assignment(key, clause, catalog):
    if key == "water_depth":
        return depth_decision.assignment(clause)
    match = _ASSIGN[key].fullmatch(clause)
    if not match:
        return None
    raw = match[1].strip()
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
    r"(?:请\s*)?(?:准备|安排|发起|开展|创建|新建)\s*(?:一条|一项|一次)?\s*"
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
    original = _parse(key, raw, catalog)
    return original is None or original == evidence.value


def _supported(key, text, candidate, catalog):
    """Allow contextual answers, but not an arbitrary field from e.g. a robot ID."""
    value = str(candidate.get("normalized_value", "")).strip()
    raw = str(candidate.get("raw_value", "")).strip()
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
              allow_implicit_cable=True, strict_scope=False, excluded_depths=frozenset(), depth_binding=None,
              depth_limit=None, input_errors=None):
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
        clauses = original
        proposals = [c for c in result if isinstance(c, dict) and str(c.get("canonical_key")).strip() == key]
        if key == "water_depth":
            depth = depth_limit or depth_decision.decide(
                text, proposals, saved=current_depth, bound=depth_binding,
                strict=strict_scope, excluded=excluded_depths if strict_scope else (),
                literal=literal_depth, uncertain=uncertain,
            )
            result = [c for c in result if c not in proposals]
            if depth.binding or proposals or depth.status != "unrelated":
                decision_trace.depth(depth.reason)
            if depth.status in {"conflict", "ambiguous"}:
                blocked.add(key)
            elif depth.binding:
                verified[key] = depth.binding.value
                result.append(dict(canonical_key=key, raw_key=key, raw_value=depth.binding.raw,
                                   normalized_value=depth.binding.value, confidence=1.0, resolution_method="rule_parser"))
            else:
                result.extend(depth.contextual)
            continue
        related = [c for c in clauses if (LABELS[key] in c or
                   (key == "wellhead_id" and "井口" in c) or (key == "cable_type" and re.search(r"(电缆|管道)类型", c)))]
        found = [e for c in related if (e := _assignment(key, c, catalog))]
        if key == "cable_type" and (allow_implicit_cable or found):
            found.extend(_implicit_cables(text, catalog))
        denied = any(_HOLD.search(c) or _ALTERNATIVES.search(c) for c in related)
        if related and re.search(r"[,，;；]\s*(?:先别改|暂不修改|(?:先)?不要(?:修改|改)|或(?:者)?|还是|可以吗|合适吗)"
                                 r"|比如|假如|假设|如果|例如|示例", text):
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
        if ambiguous and related and input_errors is not None and key in {"cable_type", "wellhead_id"}:
            input_errors[key] = key + "_ambiguous"
        if ambiguous or found[0].value is None or not all(_matches(key, p, found[0], catalog) for p in proposals):
            blocked.add(key)
            continue
        evidence = found[0]
        verified[key] = evidence.value
        result.append(dict(canonical_key=key, raw_key=key, raw_value=evidence.raw,
                           normalized_value=evidence.value, confidence=1.0, resolution_method="rule_parser"))
    return result, sorted(blocked), verified


def message(key):
    if key == "water_depth":
        return "水深数值或单位存在冲突，未修改。请明确给出一个数值和单位，重新确认水深。"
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
