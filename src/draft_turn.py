"""Keep quoted, reported and out-of-domain text outside draft updates."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass


_QUOTED = re.compile(r'“[^”]*”|‘[^’]*’|「[^」]*」|『[^』]*』|"[^"]*"')
_SENTENCE_END = re.compile(r"[。！？!?；;\n]|\.(?=\s|$)")
_CLAUSE_END = re.compile(
    r"(?<!\d)[，,]|[，,](?!\d)"
    r"|(?<=\S)(?=现在(?:我(?:只)?(?:想|要)|请|帮我)|真正要做的是)"
    r"|(?<=\S)(?=(?:顺便|另外|然后|再|并)(?:请|帮我|给我)*(?:讲|编|写|说))"
)
_OFF_TOPIC = re.compile(
    r"(?:讲|说|编|写|来|念)(?:一个|个|一首|一段|首|段|一下|关于|有关|[ \t])*"
    r"[^，,。！？!?；;]{0,26}(?:笑话|段子|睡前故事|童话|诗歌|打油诗|七言绝句)"
    r"|(?:^|[，,])\s*(?:给我|帮我|请|顺便|再)*\s*(?:写(?:一首)?诗|讲(?:个)?故事|做饭|查星座|算命|买杯咖啡)"
    r"|^(?:请|帮我|给我|替我|再|顺便|我想|我要)*\s*(?:"
    r"(?:预订|订|买|购买)[^，,。！？!?；;]{0,24}(?:机票|车票|高铁票|火车票|酒店|宾馆)"
    r"|(?:创建|新建|安排|做|拍)(?:一项|一个|个)?(?:水下|海底)?"
    r"(?:婚纱(?:照|摄影|拍摄)|写真|旅拍|婚礼|旅游|摄影|采矿|海洋测绘)(?:任务|作业)?)\s*[，,。！!；;]*$"
    r"|\b(?:tell|write|make up|invent|compose)(?:\s+\w+){0,8}\s+(?:joke|poem|bedtime story)\b",
    re.I,
)
_REPORTED = re.compile(
    r"^(?:我)?(?:只(?:是)?|请)?(?:在)?(?:转述|复述|引用|引述)|(?:只是|仅是)(?:在)?(?:转述|引用|举例)"
    r"|^以下是.{0,10}(?:台词|原话|示例)"
    r"|(?:老板|领导|客户|主管|同事|对方|他|她)(?:刚才|昨天|以前|曾)?(?:的原话|说(?:过)?|提到|要求|让|发了|转发了)"
    r"|(?:故事|小说|剧本|演示|示例|例子)(?:中|里|里的)"
    r"|^(?:假设|假如|倘若|如果|比如|例如|举个例|以.+为例|复盘|回顾)"
    r"|(?:会议纪要|聊天记录|复盘记录)(?:里|中)?(?:写|提到|记了)"
    r"|\b(?:boss|manager|colleague|client)\s+(?:said|asked|wrote)\b"
    r"|^(?:just quoting|hypothetically|suppose|for example|in (?:a|the) story|if)\b",
    re.I,
)
_BACKGROUND_END = re.compile(
    r"^(?:(?:是|只是|仅是|我只是)(?:老板的原话|领导的原话|转述(?:的会议意见)?|复述|引用|引述|示例)"
    r"|(?:我)?(?:刚才|前面|以上)?(?:在)?转述(?:的)?(?:背景|前情)|以上(?:只是|仅是|是)背景)"
    r"\s*[，,。！？!?；;]?$"
)
_PREVIOUS_SENTENCE_REPORT = re.compile(
    r"^(?:(?:刚才的?|前面(?:那)?|前一|上一)(?:那)?(?:一)?句|刚才那段|前半句)"
    r"\s*(?:只是|仅是|是)(?:在)?(?:转述|复述|引用|引述|示例|(?:老板|领导)的原话)"
    r"\s*[，,。！？!?；;]?$"
)
_REPORTED_VALUE = re.compile(
    r"^(?:老板|领导|客户|主管|同事|对方|他|她)(?:刚才|昨天|以前|曾)?"
    r"(?:的原话(?:是)?|说(?:过)?|提到|要求)\s*[：:]?\s*"
)
_ADOPT = re.compile(
    r"^(?:(?:请|现在|那就|就|这次|帮我|给我|我决定)\s*)*"
    r"(?:按|照)(?:他|她|老板|领导|客户|主管|同事|对方)(?:刚才)?说的"
    r"(?:来)?(?P<action>(?:更新|修改|改|填|写入|建|安排|执行|应用).*)",
)
_ACTION = re.compile(
    r"^(?:(?:但是|不过|另外|接下来|实际(?:上)?|真正要做的是|我(?:只|现在)?(?:想|要)|"
    r"另请|请|麻烦|现在|先|再|也|顺便|帮我|给我|替我|我(?:现在|明确)*要求[：:]?)\s*)*"
    r"(?:(?:按|以)(?:普通|常规|正常|加急|紧急)(?:模式|流程|方式|优先级)?\s*)?"
    r"(?:(?:给|为)[^，,。；;]{1,24}?(?=(?:准备|新建|创建|建|安排)))?"
    r"(?:把|将|新建|创建|建|开(?:成)?|安排|准备|收集|改(?:成|为)?|修改|调整|更新|"
    r"设置|补充|填(?:入|上)?|选(?:择)?用?|采用|用|换(?:成|用)|加急|恢复)"
    r"|^(?:(?:please|now|actually|also)\s+)*(?:create|draft|update|change|set|select|use|switch|expedite)\b",
    re.I,
)
_INDEPENDENT_ACTION = re.compile(
    r"^(?:但是|不过|另外|接下来|现在|实际(?:上)?|真正要做的是|我(?:现在)?要|"
    r"另请|请|帮我|给我|把当前|把这单|我(?:现在|明确)*要求|(?:but|now|actually|also|please)\b)",
    re.I,
)

_OWN_DIRECTIVE_INTRO = re.compile(
    r"^(?:(?:另外|此外|接下来|现在)\s*)?我(?:现在|明确)*要求\s*[：:]\s*"
)
_ADVICE = re.compile(
    r"(?:哪(?:一)?(?:个|台|款|种)|哪类).{0,16}(?:合适|好|适用|建议|可用)"
    r"|(?:合适|适用|可用|能用).{0,30}还是.{0,25}(?:好|合适|适用|可用)"
    r"|(?:怎么选|如何选|哪个好|有什么区别|有何区别|是否合适|合适吗|作业能力怎么样)"
    r"|\bwhich\b.{0,70}\b(?:better|suitable|recommend)\b",
    re.I,
)
_FIELD_UPDATE = re.compile(
    r"^(?:当前|这单|本单)?(?:作业水深|水深|开始时间|结束时间|优先级|设备|机器人|载荷)"
    r"\s*(?:请)?(?:改成|改为|调整为|设为|换成|修改为)"
)

_DEPTH_QUESTION = re.compile(
    r"(?:(?:请问)?(?:当前草稿的)?(?:作业)?水深(?:是|有)?多少(?:米)?[？?]"
    r"|(?:请提供|请填写|请告诉我)(?:本次)?(?:作业)?水深(?:[（(]米[）)])?[。！：:]?"
    r"|what is the (?:working |operation )?water depth(?: in meters)?[?])",
    re.I,
)
_DEPTH_ANSWER = re.compile(
    r"[0-9]+(?:\.[0-9]+)?\s*(?:米|m|meters?|千米|公里|km|英尺|ft|feet)?[。！!]?",
    re.I,
)


@dataclass(frozen=True)
class DraftTurn:
    text: str
    excluded: bool = False
    off_topic: bool = False


def _parts(text: str, separator: re.Pattern[str]) -> list[str]:
    masked = _QUOTED.sub(lambda match: " " * len(match[0]), text)
    parts = []
    start = 0
    for match in separator.finditer(masked):
        parts.append(text[start:match.end()].strip())
        start = match.end()
    parts.append(text[start:].strip())
    return [part for part in parts if part]


def turn_segments(message: str) -> dict[int, str]:
    """Number the user's own text, preserving punctuation and quoted examples."""
    segments = [
        clause for sentence in _parts(message, _SENTENCE_END)
        for clause in _parts(sentence, _CLAUSE_END)
    ]
    return dict(enumerate(segments, start=1))


# A separate restriction on submission or equipment selection still allows
# the explicitly named draft fields to be updated.
_LOCAL_HOLD = re.compile(
    r"(?:暂时|现在|先)?(?:不要|不用|别|暂不|不)(?:提交|发布|执行)(?:任务)?"
    r"|(?:设备|机器人|机号|工具|载荷)(?:待定|(?:稍后|以后|之后)再(?:选|指定|决定))"
    r"|(?:先不|暂不|不要|先别)(?:自动)?选(?:择)?(?:机|机号|机器人|设备)"
)
_ENDPOINT_HOLD = re.compile(
    r"(起点|终点|起始点|结束点|终止点)(?:坐标)?(?:待定|还没决定|尚未确定|稍后再填)"
)


def local_hold(part):
    return bool(_LOCAL_HOLD.fullmatch(part) or _ENDPOINT_HOLD.fullmatch(part))


def scope_field_holds(text):
    """Mask complete, unrelated holds. Keep separators so numbers cannot join."""
    deferred = []
    cursor = 0
    scoped = text
    for segment in turn_segments(text).values():
        start = text.index(segment, cursor)
        cursor = start + len(segment)
        part = segment.strip(" \t\n，,。；;！!")
        if not local_hold(part):
            continue
        if endpoint := _ENDPOINT_HOLD.fullmatch(part):
            deferred.append(endpoint[1])
        # Preserve all offsets, whitespace, date boundaries and punctuation.
        index = text.index(part, start)
        scoped = scoped[:index] + " " * len(part) + scoped[index + len(part):]
    return scoped, tuple(deferred)


def select_turn_segments(message: str, segment_ids: tuple[int, ...]) -> str:
    """Select a complete, ordered projection of the original user text."""
    segments = turn_segments(message)
    if not segment_ids or not set(segment_ids).issubset(segments):
        return ""
    return " ".join(segments[key] for key in sorted(set(segment_ids)))


def has_business_question(message: str) -> bool:
    """A background-bearing request may still have a legitimate read."""
    text = _QUOTED.sub("", message)
    return bool(re.search(
        r"(?:水深|巡检|作业|草稿|机器人|设备|准入|工单|ROV|AUV)"
        r"[^。；;]{0,64}(?:[？?]|合适|怎么看|怎么填|区别|比较|有没有|能不能|缺哪些)",
        text, re.I,
    ))


def conditional_qualifier(clause: str) -> bool:
    """A trailing condition qualifies the preceding request, not a new example."""
    return bool(re.fullmatch(r"(?:(?:如果|假如|若|倘若)(?:可以|可行|合适|允许|没问题)"
                             r"|(?:如果|假如|若|倘若|假设)(?:不用|不选|不使用|不换成|不改用).+?)(?:的话)?",
                             clause.strip(" \t\n，,。；;！!？?")))


def scope_draft_turn(message: str) -> DraftTurn:
    """Exclude recognizable non-action clauses without guessing valid field values."""
    actions = []
    reported_values: list[str] = []
    excluded = off_topic = in_background = background_closed = False
    sentence_start = 0
    for sentence in _parts(message, _SENTENCE_END):
        previous_sentence_start, sentence_start = sentence_start, len(actions)
        # A wholly quoted command is background. Quoted field values within
        # an instruction remain part of that instruction.
        unquoted = _QUOTED.sub("", sentence).strip(" 。！？!?；;，,")
        if not unquoted or re.fullmatch(r"(?:只是|这是)?(?:引用|转述|复述|示例)[：:]?", unquoted):
            excluded = in_background = True
            continue

        for clause in _parts(sentence, _CLAUSE_END):
            surface = _QUOTED.sub("", clause).strip()
            is_off_topic = bool(_OFF_TOPIC.search(surface))
            adoption = _ADOPT.match(surface)
            previous_report = _PREVIOUS_SENTENCE_REPORT.fullmatch(surface)
            if previous_report or _BACKGROUND_END.match(surface):
                report_start = previous_sentence_start if previous_report else sentence_start
                del actions[report_start:]
                sentence_start = len(actions)
                reported_values.clear()
                excluded = in_background = background_closed = True
            elif adoption and len(reported_values) == 1 and reported_values[0] and not is_off_topic:
                value = reported_values[0].strip(" 。！？!?；;，,")
                if _QUOTED.fullmatch(value):
                    value = value[1:-1]
                action = adoption["action"].rstrip(" 。！？!?；;，,")
                actions.append(f"{action}：{value}。")
                reported_values.clear()
                in_background = background_closed = False
            elif not in_background and len(actions) > sentence_start and conditional_qualifier(surface):
                actions.append(clause)
            elif is_off_topic or _REPORTED.search(surface):
                if (
                    is_off_topic and len(actions) > sentence_start
                    and actions[-1].strip(" ,").casefold() == "separately"
                ):
                    actions.pop()
                excluded = in_background = True
                background_closed = False
                off_topic |= is_off_topic
                report = _REPORTED_VALUE.match(clause)
                if report and not is_off_topic:
                    reported_values.append(clause[report.end():])
                else:
                    reported_values.clear()
            elif in_background and not (
                ((_INDEPENDENT_ACTION.match(surface) or background_closed) and _ACTION.match(surface))
                or (clause == sentence and _FIELD_UPDATE.match(surface))
            ):
                continue
            else:
                in_background = background_closed = False
                reported_values.clear()
                actions.append(clause)
    return DraftTurn(" ".join(actions) if excluded else message, excluded, off_topic)


_EXAMPLE_DATA = re.compile(
    r"旧记录|仅供参考|只作示例|作为.{0,8}(?:示例|素材)|是.{0,10}(?:引文|示例|例子|占位)"
    r"|\b(?:fictional|example ticket|sample value|for illustration)\b",
    re.I,
)
_CURRENT_DRAFT_TARGET = r"(?:(?:当前|现有|这张|这份)(?:任务)?草稿|本单|这单)"
_CURRENT_DRAFT_EDIT_DIRECTIVE = re.compile(
    r"^(?:(?:请|先|现在|帮我|麻烦)\s*)*"
    rf"(?:(?:把|将)\s*{_CURRENT_DRAFT_TARGET}[^，,。；;！？!?]{{0,26}}?"
    r"(?:改成|改为|调到|调整为|更新到|更新为|设为|设置为|修改为)"
    rf"|(?:修改|调整|更新|编辑)\s*{_CURRENT_DRAFT_TARGET}(?!怎么|如何|的(?:流程|方式|规则)))"
    r"|^(?:(?:please|now)\s+)*(?:update|edit|change|set)\b[^。;!?]{0,48}"
    r"\b(?:this|the current|the existing)\s+draft\b",
    re.I,
)


def explicit_current_draft_edits(message: str) -> tuple[int, ...]:
    """Find direct edits that require an existing draft, even on a mistaken READ route."""
    return tuple(
        number for number, text in turn_segments(message).items()
        if _CURRENT_DRAFT_EDIT_DIRECTIVE.match(_QUOTED.sub("", text))
        and not text.endswith(("?", "？")) and eligible_write_text(text)
    )


_CURRENT_DRAFT_CONDITION = re.compile(
    r"^(?:如|如果|若)有(?:当前|现有)?草稿[，,:：]\s*(?P<update>[^。；;]+)"
    r"[。；;]\s*(?:如|如果|若)没有(?:草稿)?请(?:告诉|提醒)我[，,]?\s*(?:先|暂时)?不(?:要)?新建"
)
_EXISTING_DRAFT_EDIT = re.compile(
    r"(?:当前|现有|这张|本单|这单).{0,12}草稿"
    r"|(?:请)?在[^，,。；;]{0,22}草稿(?:中|里|内)?(?:写入|填写|填入|修改|更新)"
    r"|\b(?:this|the current|the existing) draft\b",
    re.I,
)


def select_current_draft_condition(message: str, has_draft: bool) -> str | None:
    matched = _CURRENT_DRAFT_CONDITION.match(message)
    if not matched:
        return None
    return matched["update"] if has_draft else ""


def requires_existing_draft(message: str) -> bool:
    return bool(_EXISTING_DRAFT_EDIT.search(message))


def _stable_text(text: str) -> str:
    punctuation = str.maketrans({"‘": chr(39), "’": chr(39), "“": chr(34), "”": chr(34)})
    normalized = unicodedata.normalize("NFKC", text).translate(punctuation)
    return re.sub(r"\s+", "", normalized).rstrip(".,;:!?。")


def eligible_write_text(text: str) -> bool:
    turn = scope_draft_turn(text)
    return bool(turn.text and not turn.excluded and not _EXAMPLE_DATA.search(text))


def write_projection(message: str, segment_ids: tuple[int, ...]) -> str:
    selected = select_turn_segments(message, segment_ids)
    return selected if eligible_write_text(selected) else ""


def evidence_text(message: str, evidence: tuple[str, ...]) -> str:
    """Align legacy quotes to contiguous original clauses. Numbered plans use write_projection."""
    clauses = list(turn_segments(message).values())
    if not evidence or len(clauses) > 64:
        return ""
    ranges: set[int] = set()
    for item in evidence:
        key = _stable_text(item)
        if not key:
            return ""
        matched = False
        for start in range(len(clauses)):
            for stop in range(start + 1, len(clauses) + 1):
                piece = "".join(clauses[start:stop])
                candidates = {_stable_text(piece), _stable_text(_OWN_DIRECTIVE_INTRO.sub("", piece))}
                if key in candidates and eligible_write_text(piece):
                    ranges.update(range(start, stop))
                    matched = True
                    break
                if all(len(candidate) > len(key) for candidate in candidates):
                    break
            if matched:
                break
        if not matched:
            return ""
    selected = " ".join(clauses[index] for index in sorted(ranges))
    return selected if eligible_write_text(selected) else ""


def stated_in_draft_text(value: object, message: str) -> bool:
    """Check literal evidence for a structured candidate or list mutation."""
    if isinstance(value, (list, tuple)):
        return bool(value) and all(stated_in_draft_text(item, message) for item in value)
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        value = str(value)
    if not isinstance(value, str) or not value.strip():
        return False
    needle = re.sub(r"\s+", "", value).casefold()
    haystack = re.sub(r"\s+", "", message).casefold()
    prefix = r"(?<!\d)" if needle[0].isdigit() else ""
    suffix = r"(?!\d|\.\d)" if needle[-1].isdigit() else ""
    return re.search(prefix + re.escape(needle) + suffix, haystack) is not None


def asks_for_selection_advice(message: str) -> bool:
    """Device comparisons with no separate direct instruction are read-only."""
    unquoted = _QUOTED.sub("", message)
    if not _ADVICE.search(unquoted):
        return False
    return not any(
        (_INDEPENDENT_ACTION.match(clause) and _ACTION.match(clause))
        or _FIELD_UPDATE.match(clause)
        for sentence in _parts(unquoted, _SENTENCE_END)
        for clause in _parts(sentence, _CLAUSE_END)
        if not _ADVICE.search(clause)
    )


def _asked_for_water_depth(history: list[dict]) -> bool:
    return bool(
        history
        and history[-1].get("role") == "assistant"
        and _DEPTH_QUESTION.fullmatch(str(history[-1].get("content", "")).strip())
    )


def answers_water_depth_question(message: str, history: list[dict]) -> bool:
    """A bare length is actionable when the immediately preceding turn asks for water depth."""
    return _asked_for_water_depth(history) and bool(_DEPTH_ANSWER.fullmatch(message.strip()))


def depth_answer_segments(message: str, history: list[dict]) -> frozenset[int]:
    """Identify possible answers for veto checks only. Never authorize a value here."""
    if not _asked_for_water_depth(history):
        return frozenset()
    return frozenset(i for i, part in turn_segments(message).items()
                     if _DEPTH_ANSWER.fullmatch(part.strip(" \t\n，,。；;！!")))
