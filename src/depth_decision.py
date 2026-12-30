"""Associate depths before projection and reconcile every proposal before writing."""
from dataclasses import dataclass
import re

from .depth_measurement import DEPTH as _DEPTH, depth_value, measurements
from .draft_turn import stated_in_draft_text
from .turn_decisions import independent_of_depth

_SPLIT = re.compile(r"[,，;；。！!\n]")
_PREFIX = r"(?:请)?(?:把|将)?"
_SET = r"\s*(?:(?:明确\s*)?(?:修改|调整|改|设定|设置|设)[成为]|为|是|[:：])?\s*"
_OTHER_LENGTH = re.compile(
    r"(?:管线|管缆|电缆|海缆|管道|线路|航线|作业|巡检|安全|水平|垂直|离底)?"
    r"(?:长度|距离|管缆长|管线长|管径|直径|宽度|高度|距海底|离海底|航程|里程|间距)"
    r"|\b(?:distance|length|width|height|diameter|spacing)\b", re.I,
)
_KEEP_REST = re.compile(r"(?:其他|其它|其余)(?:参数|条件|设置|字段|信息|内容|项)?(?:保持不变|保持原值|不变|照旧|按原来(?:的记|的|办)?)")


def keeps_other_fields(clause):
    return bool(_KEEP_REST.fullmatch(clause))


def _other_measurement(clause):
    label = _OTHER_LENGTH.match(clause)
    if not label:
        return False
    token = re.sub(r"^(?:为|是|[:：]|is\b)\s*", "", clause[label.end():].strip(), flags=re.I)
    return bool(_DEPTH.fullmatch(token))


# Only an explicit, standalone assignment in this WRITE turn can fill an
# omission. In particular, a distance, an example or a range is not evidence.
_DEPTH_METRES = r"(?:[0-9]{1,7}(?:\.[0-9]+)?|[一二两三四五六七八九十百千零]{1,12})\s*[米mM]"
_DEPTH_ASSIGNMENT = re.compile(
    rf"(?:请)?(?:把|将)?(?:作业)?水深\s*"
    rf"(?:(?:从\s*{_DEPTH_METRES}\s*)?(?:修改|调整|改|设定|设置|设)[成为]|为|是|[:：])?"
    rf"\s*(?P<value>{_DEPTH_METRES})"
)


def _depth_context(message: str) -> str:
    return "".join(part for part in re.split(r"([,，;；。！!\n])", message)
                   if not independent_of_depth(part.strip()))


def explicit_depth_metres(message: str) -> str | None:
    message = _depth_context(message)
    if message.count("水深") != 1 or re.search(
        r"[?？“”‘’\"'否不没别勿吗么或]|如果|假设|比如|例如|举例|能否|请问|还是|取消|示例|参考|假如", message
    ):
        return None
    clauses = re.split(r"[,，;；。！!\n]", message)
    if any(re.search(_DEPTH_METRES, part) for part in clauses if "水深" not in part):
        return None
    for clause in clauses:
        match = _DEPTH_ASSIGNMENT.fullmatch(clause.strip())
        if match:
            value = match["value"]
            if not re.search(r"[一二两三四五六七八九]{2}", value):
                return value
    return None


def repeats_current_depth(message: str, current) -> bool:
    """“水深还是300米” can preserve an existing value, never establish a new one."""
    if (not isinstance(current, (int, float)) or message.count("水深") != 1
            or message.count("还是") != 1 or re.search(r"或者|假如|如果|假设|[?？]", message)):
        return False
    match = re.search(
        r"(?:^|[,，;；。！!\n])\s*(?:作业)?水深\s*还是\s*([0-9]+(?:\.[0-9]+)?)\s*[米mM]"
        r"\s*(?=$|[,，;；。！!\n])", message,
    )
    return bool(match and float(match[1]) == current and len(re.findall(_DEPTH_METRES, message)) == 1)


def uncertain_depth(message: str) -> bool:
    """Avoid turning alternatives, negative instructions and ranges into a chosen depth."""
    if "水深" not in message:
        return False
    message = _depth_context(message)
    if re.search(r"(?:请勿|不要|不用|无需|别|不修改|禁止|先不)[^，。；]{0,12}水深|"
                 r"水深.{0,24}(?:先别改|不修改|可能|或者|还是|也许|合适吗|[？?])|"
                 r"(?:例如|举例|假如|假设|如果|同事说).{0,30}水深", message):
        return True
    return bool(re.search(
        rf"水深\s*(?:为|是)?\s*(?:[一二两三四五六七八九]{{2}}[百千]米|"
        rf"{_DEPTH_METRES}\s*(?:到|至|或|和|、|[-~～]|[，,]\s*)\s*{_DEPTH_METRES})", message
    ))


@dataclass(frozen=True)
class Binding:
    raw: str
    value: float
    explicit: bool = True


@dataclass(frozen=True)
class DepthDecision:
    status: str
    reason: str
    binding: Binding | None = None
    contextual: tuple = ()


_LABEL = r"(?:作业)?(?:水深(?:深度)?|深度)"
# An explicit edit can refer to the open order. Do not strip references
# from questions, reported values or instructions about another order.
_ORDER_EDIT = re.compile(
    _PREFIX + r"(?:这单|这张工单|这项任务|当前工单|当前任务)的?\s*"
    + _LABEL + r"\s*(?:修改|调整|改|设定|设置|设)[成为]\s*(.+)"
)
_DIRECT = re.compile(
    _PREFIX + r"(?:(?:当前|现有|这张)草稿的?)?(?:只)?(?:修改|设置|调整|改)?"
    + r"(?:" + _LABEL + r"|(?:water\s+)?depth)" + _SET + r"(?:is\s+|to\s+)?(.+)", re.I,
)
_TOPIC = re.compile(_PREFIX + _LABEL + r"(?:的话|呢|嘛|这个参数|这项|别太大|别太深)?")
_CORRECTION = re.compile(
    _PREFIX + _LABEL + r"\s*(?:(?:我)?(?:刚才|之前|刚刚)?(?:报错了?|说错了?|填错了?|写错了?|有误)"
    r"|(?:\d+(?:\.\d+)?)\s*(?:米|m)(?:说错了?|报错了?|不对))", re.I,
)
_REJECTED = re.compile(r"(?:不要|别|请勿)(?:把|将)?" + _LABEL + r"(?:设为|设置成|改成|改为|设置为)(.+)")
_ACTION = r"(?:改成|改为|修改为|调整为|设置为|设为|定为|应该是|实际是|正确的是|填入|填)"
_RESPONSE = re.compile(r"(?:请)?(?:先|就)?(?:重新)?(?:实际(?=改))?(?P<verb>" + _ACTION + r"|按|用)?\s*"
                       r"(?P<amount>.+?)(?:就可以了|就够了|就行|就好|吧|来)?")
_BOUNDARY = re.compile(r"([,，;；。！!\n])")
_GUARD = re.compile(
    r"先别|暂不|暂时不|别改|不改|不要|不动|不用|不修改|不变|不写|不确定|待定|暂缓|不超过|不少于|最多|至少"
    r"|别把|别将|假如|如果|比如|举例|例如|假设|示例|参考|转述|同事说|[？?“”‘]|或者|还是|可以吗|合适吗"
)


def _binding(token, explicit=True):
    token = token.strip()
    value = depth_value(token) if _DEPTH.fullmatch(token) else None
    return Binding(token, value, explicit) if value is not None else None


def assignment(text):
    match = _DIRECT.fullmatch(text) or _ORDER_EDIT.fullmatch(text)
    return _binding(match[1]) if match else None


def _response(topic, value):
    correction = _CORRECTION.fullmatch(topic)
    if not correction and not _TOPIC.fullmatch(topic):
        return None
    match = _RESPONSE.fullmatch(value)
    if not match or (correction and not match["verb"]):
        return None
    return _binding(match["amount"], bool(match["verb"]))


def _positive(parts):
    """Only a complete action can supersede an explicit rejection of a different value."""
    rejected = _REJECTED.fullmatch(parts[0])
    if not rejected or len(parts) != 3:
        return None
    old = _binding(rejected[1])
    new = assignment(parts[2])
    if not new and parts[1] in {"，", ","}:
        new = _response("水深", parts[2])
    if old and new and new.explicit and old.value != new.value:
        return new
    return None


def instruction(text):
    """Recognize a complete, standalone draft edit. Never bridge another field or sentence."""
    parts = [s.strip() for s in _BOUNDARY.split(text.strip().rstrip("。！!"))]
    if not parts[0] or "?" in text or "？" in text:
        return None
    if len(parts) >= 3 and keeps_other_fields(parts[-1]):
        parts = parts[:-2]
    if len(parts) == 3 and (value := _positive(parts)):
        return value
    core = [i for i in range(0, len(parts), 2) if not _other_measurement(parts[i])]
    if len(core) == 1:
        clause = parts[core[0]]
        value = assignment(clause)
        if value:
            return value
        if match := _DEPTH_ASSIGNMENT.fullmatch(clause):
            return _binding(match["value"])
        inline = re.fullmatch(r"(" + _LABEL + r")(先按.+|就按.+)", clause)
        return _response(*inline.groups()) if inline else None
    if len(core) == 2 and core[1] == core[0]+2 and parts[core[0]+1] in {"，", ","}:
        return _response(parts[core[0]], parts[core[1]])
    return None


_DENY = r"(?:先|暂时|现在)?(?:不要|不用|无需|别|暂不|不|请勿|禁止)(?:再)?(?:改动|修改|调整|更新|设置|改|动|写入|填)"
_DEPTH_HOLD = re.compile(_DENY + r"(?:一下)?" + _LABEL
                         + r"|" + _LABEL + r"\s*(?:" + _DENY + r"|保持原值|照旧|还没想好|稍后提供)")
_ALTERNATIVE = re.compile(r"(?:或(?:者)?|还是|、|到|至|和|[-~～])\s*(?:" + _LABEL + r")?" + _SET)


def restriction(clauses, depth_answers):
    """Negative evidence belongs to the whole turn, even if extraction sees one clause.

    Count depth assignments and their alternatives only. A labelled pipeline
    length, a device ID or a time cannot resolve or create a depth conflict.
    """
    values = set()
    for index, part in clauses.items():
        if _DEPTH_HOLD.search(part) or _REJECTED.fullmatch(part):
            return DepthDecision("hold", "held")
        if fact := assignment(part):
            values.add(fact.value)
        elif index in depth_answers and (value := depth_value(part)) is not None:
            values.add(value)
        elif values and (prefix := _ALTERNATIVE.match(part)):
            # An omitted unit can invalidate a choice, never supply a write.
            match = _RESPONSE.fullmatch(part[prefix.end():])
            if match and (value := depth_value(match["amount"].strip())) is not None:
                values.add(value)
        elif re.search(_LABEL, part):
            spans = list(measurements(part))
            for first, second in zip(spans, spans[1:]):
                if _ALTERNATIVE.fullmatch(part[first.end:second.start].strip()):
                    values.update((first.metres, second.metres))
            if len(values) < 2 and _GUARD.search(part):
                return DepthDecision("hold", "held")
        elif index - 1 in clauses and (answer := _response(clauses[index - 1], part)):
            values.add(answer.value)
        elif values and (other := _binding(part)):
            values.add(other.value)
    if len(values) > 1:
        return DepthDecision("ambiguous", "ambiguous")
    return None


def guarded(text):
    """A planner selecting only the number cannot erase a pause or a different length."""
    if not re.search(_LABEL, text):
        return False
    if re.search(r"管缆类型|井口|设备|机号|机器人|工具|时间|作业时长|坐标|起点|终点|还缺|创建|新建", text):
        return False
    clauses = [c.strip() for c in _SPLIT.split(text) if c.strip()]
    if any(assignment(c) for c in clauses) and any(
        independent_of_depth(c) or re.match(r"顺便(?:说|查|问|看看)", c) for c in clauses
    ):
        return False
    return bool(_GUARD.search(text) or _OTHER_LENGTH.search(text)
                or (re.search(r"大概|大约|左右", text) and _DEPTH.search(text))
                or len(list(measurements(text))) > 1
                or any(_TOPIC.fullmatch(c) for c in clauses) and len(clauses) > 1)


def _matches(proposal, metres):
    value = proposal.get("normalized_value")
    if isinstance(value, bool) or not isinstance(value, (str, float, int)):
        return False
    if depth_value(str(value).strip()) != metres:
        return False
    raw = str(proposal.get("raw_value", "")).strip()
    if _DEPTH.fullmatch(raw):
        return depth_value(raw) == metres
    return all(span.metres == metres for span in measurements(raw))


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
    return Binding(span.raw, span.metres)


def _supported(text, candidate):
    value = str(candidate.get("normalized_value", "")).strip()
    raw = str(candidate.get("raw_value", "")).strip()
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
            return len(spans) == 1 and _matches(candidate, spans[0].metres)
        if _DEPTH.fullmatch(raw):
            return False
        return any(re.search(r"\d|[一二两三四五六七八九十百千零]|\b(?:one|two|three|hundred|thousand)\b",
                             c, re.I) for c in labelled)
    return bool(re.search(r"(?:\d|[一二两三四五六七八九十百千])\s*(?:米|公里|英尺|km\b|m\b|ft\b|feet\b|met(?:er|re)s?\b)", text, re.I)
                or re.fullmatch(r"\s*\d+(?:\.\d+)?[。！!]?\s*", text))


def _verify(bound, proposals, saved, excluded):
    """A sole, explicit assignment can repair omissions. Conversational values need corroboration."""
    matched = any(_matches(p, bound.value) for p in proposals)
    remaining = [p for p in proposals if not (
        saved != bound.value and _echoes_saved_depth(p, saved)
        or matched and any(_echoes_saved_depth(p, value) for value in excluded)
    )]
    if not all(_matches(p, bound.value) for p in remaining):
        return DepthDecision("conflict", "disagreement")
    if not bound.explicit and not matched:
        return DepthDecision("ambiguous", "unbound")
    reason = "echo" if len(remaining) < len(proposals) else "matched" if remaining else "omitted"
    return DepthDecision("unchanged" if saved == bound.value else "accept", reason, bound)


def decide(text, proposals, *, saved=None, bound=None, strict=False, excluded=frozenset(),
           literal=None, uncertain=False):
    """Resolve one field; authorization and transactional validation stay with the caller."""
    if bound:
        return _verify(bound, proposals, saved, excluded)
    parts = [p.strip() for p in _SPLIT.split(text) if p.strip()]
    related = [p for p in parts if re.search(r"水深|深度|\bdepth\b", p, re.I)]
    if uncertain or (related and (any(_GUARD.search(p) or ("左右" in p and _DEPTH.search(p)) or re.search(
        r"禁止|不设置|不是|大于|小于|取消|也许|可能|是否|能否|不填|稍后提供|还没想好|或|[、~～]", p
    ) for p in related) or re.search(
        r"[,，;；]\s*(?:先别改|暂不修改|(?:先)?不要(?:修改|改)|或(?:者)?|还是|可以吗|合适吗)"
        r"|比如|假如|假设|如果|例如|示例", text
    ))):
        return DepthDecision("hold", "held")
    facts = [a for p in related if (a := assignment(p))]
    if literal and (explicit := _binding(literal)):
        facts = [explicit]
    if facts and any(_DEPTH.search(c) and not _other_measurement(c) for c in parts if c not in related):
        return DepthDecision("hold", "held")
    if len({a.value for a in facts}) > 1 or len(related) > 1 and len(facts) < len(related):
        return DepthDecision("ambiguous", "ambiguous")
    if facts:
        return _verify(facts[0], proposals, saved, excluded)
    if proposals and (scoped := _scoped_depth(text)):
        return _verify(scoped, proposals, saved, excluded)
    retained = tuple(p for p in proposals if _supported(text, p)
                     and (not strict or stated_in_draft_text(p.get("raw_value"), text)))
    return DepthDecision("context" if retained else "unrelated", "context" if retained else "unbound",
                         contextual=retained)
