"""Resolve task time evidence before an update enters the draft transaction."""

from dataclasses import dataclass
from datetime import datetime, timedelta, time
import re

from .draft_turn import scope_field_holds
from .duration_parser import parse_duration_spec
from .relative_time_parser import ELAPSED_OFFSET, parse_relative_datetime, parse_time_range
from .task_time import BEIJING_TZ, task_instant

START, END = "start_time", "end_time"
KEYS = {START, END}
REVIEW = "operation_window_review"
ISO = r"\d{4}-\d\d-\d\d[T ]\d{1,2}:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:\d\d)?"
NUM = r"[零〇一二两俩三仨四五六七八九十百千万\d]+"
DATE = r"(?:今天|今日|今晚|明早|明晚|明天|后天|大后天|次日|第二天|同一天|同日|当天|当日|(?:下|本|这)?周[一二三四五六日天]|(?:\d{4}年)?\d{1,2}月\d{1,2}[日号])"
CLOCK = rf"(?:凌晨|清晨|早上|上午|中午|下午|傍晚|晚上)?(?:{NUM}[点时](?:半|一刻|三刻|{NUM}分?)?|\d{{1,2}}:\d\d(?::\d\d)?)"
DATE_NOTE = re.compile(r"(今天|明天|后天|大后天)\s*(?:[（(]|[，,]?\s*(?:也就是|即))?\s*"
                       r"(?:(\d{4})[年/-])?(\d{1,2})[月/-](\d{1,2})(?:日|号)?\s*[)）]?")
NOW_WORD = r"(?P<now>现在|此时|此刻|立即|马上|立刻)"
POINT = re.compile(rf"(?<![\d.])(?:{ISO}|(?:(?:{DATE_NOTE.pattern}|{DATE})\s*)?{CLOCK})(?![\d:])|{ELAPSED_OFFSET.pattern}|{NOW_WORD}")
DURATION = re.compile(rf"(?:(?:{NUM}(?:\.\d+)?个?半?|半个?)(?:(?:小时|钟头)半?|分钟|秒钟|秒|天)(?:{NUM}分钟?)?)")
START_LABEL = r"开始时间|起始时间|开工时间|开始时刻|开始作业|开工|起始于"
END_LABEL = r"结束时间|截止时间|完工时间|结束时刻|结束作业|收工"
NEGATIVE = re.compile(
    r"假设|假如|如果|要是|举例|例如|仅供参考|暂不|先不|不要|别改|不改|不用|不修改|不调整|不要保存|会怎么样|合适吗|可以吗|[?？]|^(?:查|查看|查询|请问)|\b(?:if|do not|don't|suppose)\b",
    re.I,
)
AMBIGUOUS = re.compile(r"或者|还是选|二选一|待定|尚未确定|还没定|或(?=\s*(?:\d|明|今|后|上|下))")
DELTA = re.compile(
    r"(?P<target>整体|全部|开始时间|结束时间|开始|结束|持续时间|持续时长|时长|作业时间|任务)?"
    r"(?:再|比原来)?(?P<op>往后延|往后推|往前调|往前挪|推迟|延后|提前|延长|缩短|增加|减少|多干|少干|加|减)"
    r"(?:了)?(?P<amount>" + DURATION.pattern + r")"
)
EXPLICIT_DURATION = re.compile(
    r"(?:持续(?:时间|时长)?|作业时长|时长|历时|用时|干|工作|作业)"
    r"(?:改为|改成|调整为|设为|为|是|共|:|：)?\s*(" + DURATION.pattern + r")"
)
TIME_HINT = re.compile(
    r"时间|时长|开始|开工|结束|收工|持续|推迟|提前|延后|延长|缩短|明天|后天|今天|小时|分钟|\d{1,2}:\d\d|[零一二三四五六七八九十\d]点|\b(?:start|end|hour|minute|tomorrow|until)\b",
    re.I,
)
PROBLEM = "作业时间存在冲突或无法确定，请重新指定开始时间和结束时间。"
_START_AFTER = re.compile(r"\s*(?:再|正式|准时)?(?:开始|开工|启动)")
_START_BEFORE = re.compile(r"(?:开始|起始|开工)(?:时间|时刻)?\s*(?:改为|改成|调整为|设为|定在|为|是|[:：])?\s*$")
_END_AFTER = re.compile(r"\s*(?:再|正式|准时)?(?:结束|收工|截止|完工)")
_END_BEFORE = re.compile(r"(?:结束|截止|完工|收工)(?:时间|时刻)?\s*(?:改为|改成|调整为|设为|定在|为|是|[:：])?\s*$")
_NOW_START_AFTER = re.compile(r"\s*(?:再|正式|准时)?(?:开始|开工|启动)(?!\s*(?:时间|时刻))")
_NOW_END_AFTER = re.compile(r"\s*(?:再|正式|准时)?(?:结束|收工|截止|完工)(?!\s*(?:时间|时刻))")


def _points(text):
    """Only bind an offset or now-word to an explicit operation boundary, never to a reminder."""
    for point in POINT.finditer(text):
        before = text[:point.start()]
        after = text[point.end():]
        if point["amount"]:
            if (_START_AFTER.match(after) or _START_BEFORE.search(before)
                    or _END_AFTER.match(after) or _END_BEFORE.search(before)):
                yield point
        elif point["now"]:
            if (_NOW_START_AFTER.match(after) or _START_BEFORE.search(before)
                    or _NOW_END_AFTER.match(after) or _END_BEFORE.search(before)):
                yield point
        else:
            yield point


def _without_points(text, points):
    # Do not concatenate adjacent numbers when removing an endpoint.
    fragments = []
    cursor = 0
    for point in points:
        fragments.append(text[cursor:point.start()])
        cursor = point.end()
    fragments.append(text[cursor:])
    return re.sub(r"\s+", "", "，".join(fragments))


@dataclass(frozen=True)
class TimeDecision:
    operation: str
    candidates: tuple = ()
    issue: str = ""
    pending_seconds: int = 0
    inherited: bool = False
    rejection: str = ""

    def audit(self):
        return {
            "operation": self.operation,
            "sources": {c["canonical_key"]: c["resolution_method"] for c in self.candidates},
            "history": self.inherited,
            "needs_review": bool(self.issue),
        }


def _candidate(key, raw, point, method):
    return dict(
        canonical_key=key,
        raw_key=key,
        raw_value=raw,
        confidence=1.0,
        normalized_value=point.isoformat(timespec="seconds"),
        resolution_method=method,
    )


def _problem(message=PROBLEM, reason=""):
    return TimeDecision("clarify", issue=message, rejection=reason)


def _seconds(text):
    return parse_duration_spec(re.sub(r"\s+", "", text)).total_seconds


def _point(raw, now):
    if re.fullmatch(ISO, raw):
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    value = parse_relative_datetime(DATE_NOTE.sub(r"\1", raw), now)
    if not value:
        raise ValueError("invalid clock")
    return datetime.fromisoformat(value)


def _old(state, key):
    raw = state.get(key)
    if isinstance(raw, dict):
        raw = raw.get("value", raw.get("normalized_value"))
    raw = getattr(raw, "value", raw)
    return datetime.fromisoformat(raw) if raw else None


def _shift(text, delta, state):
    start, end = _old(state, START), _old(state, END)
    seconds = _seconds(delta["amount"])
    if not seconds:
        return _problem()
    step = timedelta(seconds=seconds * (-1 if delta["op"] in ("提前", "缩短", "减少", "少干", "减", "往前调", "往前挪") else 1))
    target = delta["target"] or ""
    move_window = target.startswith("开始") or (
        target in {"", "任务", "整体", "全部", "作业时间"}
        and delta["op"] in ("提前", "推迟", "延后")
        and "结束" not in text
    )
    keep_end = re.search(r"(?:结束|截止|收工)(?:时间)?(?:保持)?不变", text)
    if keep_end:
        if (
            not target.startswith("开始")
            or not start
            or not end
            or task_instant(start + step) >= task_instant(end)
        ):
            return _problem()
        return TimeDecision(
            "shift_start", (_candidate(START, delta[0], start + step, "start_time_shifted"),), inherited=True
        )
    if not end or (move_window and not start):
        return _problem("缺少可调整的原作业时间，请指定开始时间和结束时间。")
    if not move_window and start and task_instant(end + step) <= task_instant(start):
        return _problem("调整后结束时间必须晚于开始时间，请重新指定时间。", "time_order")
    changes = [_candidate(END, delta[0], end + step, "duration_incremental_arithmetic")]
    if move_window:
        changes.insert(0, _candidate(START, delta[0], start + step, "start_time_shifted"))
    return TimeDecision("shift_window" if move_window else "shift_end", tuple(changes), inherited=True)


def _paired_boundary_deltas(deltas, state):
    """Apply one explicit relative edit to each operation boundary atomically."""
    if len(deltas) != 2:
        return _problem()
    edits = {}
    for delta in deltas:
        target = delta["target"] or ""
        if target in {"开始时间", "开始"}:
            key = START
        elif target in {"结束时间", "结束"}:
            key = END
        else:
            return _problem()
        if key in edits:
            return _problem()
        seconds = _seconds(delta["amount"])
        if not seconds:
            return _problem()
        sign = -1 if delta["op"] in ("提前", "缩短", "减少", "少干", "减", "往前调", "往前挪") else 1
        edits[key] = (timedelta(seconds=seconds * sign), delta[0])
    if set(edits) != KEYS:
        return _problem()

    start, end = _old(state, START), _old(state, END)
    if not start or not end:
        return _problem("缺少可调整的原作业时间，请指定开始时间和结束时间。")
    new_start = start + edits[START][0]
    new_end = end + edits[END][0]
    if task_instant(new_start) >= task_instant(new_end):
        return _problem("调整后结束时间必须晚于开始时间，请重新指定时间。", "time_order")

    return TimeDecision(
        "set_window",
        (
            _candidate(START, edits[START][1], new_start, "start_time_shifted"),
            _candidate(END, edits[END][1], new_end, "duration_incremental_arithmetic"),
        ),
        inherited=True,
    )


def _boundaries(text, points):
    """Use labels and range separators. Never interpret an unlabeled list as a range."""
    bounds = {}
    for i, point in enumerate(points):
        before = text[points[i - 1].end() if i else 0 : point.start()]
        after = text[point.end() : points[i + 1].start() if i + 1 < len(points) else len(text)]
        clause = re.split(r"[，,；;。]", before)[-1]
        labels = list(re.finditer(START_LABEL + "|" + END_LABEL, clause))
        if labels:
            key = START if re.fullmatch(START_LABEL, labels[-1][0]) else END
        elif re.match(r"\s*(?:再|正式|准时)?(?:开始|开工|启动|起)", after):
            key = START
        elif re.match(r"\s*(?:再|正式|准时)?(?:结束|收工|截止|完工)", after):
            key = END
        elif i and re.fullmatch(r"\s*(?:到|至|~|～|—|-)\s*", before):
            key = END
        elif len(points) >= 2 and re.fullmatch(r"\s*(?:到|至|~|～|—|-)\s*", after):
            key = START
        elif i and re.search(r"不对|改为|改成|更正", before) and bounds:
            key = next(reversed(bounds))
        elif len(points) == 1 and re.search(r"开始|开工|起始|从|时间定在", clause):
            key = START
        elif len(points) == 1 and re.search(r"结束|截止|完工", clause):
            key = END
        else:
            return None
        if key in bounds and not re.search(r"不对|改为|改成|更正|原来", before):
            raise ValueError("duplicate endpoint")
        bounds[key] = point[0]
    return bounds


def _finish(bounds, state, now, text, duration, waiting):
    raw_start, raw_end = bounds.get(START), bounds.get(END)
    if (not raw_start and duration and re.search(r"开始|开工|起始", text)
            and not re.search(r"(?:开始|开工|起始)(?:时间)?(?:保持)?不变", text)):
        return _problem("未能确定本次开始时间，请明确开工时间和持续时长。")
    old_start, old_end = _old(state, START), _old(state, END)
    start = _point(raw_start, now) if raw_start else None
    end = None
    prior = False
    method = "duration_arithmetic"
    if raw_end:
        anchor = re.match(r"(同一天|同日|当天|当日|次日|第二天)\s*", raw_end)
        if anchor:
            if not start and not old_start:
                return _problem("请先指定开始日期，再使用同一天或次日。")
            prior = start is None
            base = start or old_start
            if anchor[1] in ("次日", "第二天"):
                base += timedelta(days=1)
            clock = raw_end[anchor.end() :]
            point = _point(clock, base)
            end = datetime.combine(base.date(), point.time(), base.tzinfo)
        elif start and re.fullmatch(r"\d{1,2}:\d\d(?::\d\d)?", raw_end):
            end = datetime.combine(
                start.date(),
                time.fromisoformat(raw_end.zfill(5 if raw_end.count(":") == 1 else 8)),
                start.tzinfo,
            )
            if end < start:
                end += timedelta(days=1)
                method = "range_cross_midnight"
            elif end == start:
                return _problem()
        elif start and not re.fullmatch(ISO, raw_end) and not re.match(DATE, raw_end):
            # Reuse the resolved instant. Re-parsing a Chinese calendar date here
            # can reject a valid start just because it lacks a meridiem qualifier.
            result = parse_time_range(start.isoformat(), None, raw_end, base_dt=now)
            if not result.success:
                return _problem()
            end = result.end_time.value
            method = result.end_time.parse_method
        else:
            end = _point(raw_end, now)
    seconds = _seconds(duration) if duration else None
    if duration and not seconds:
        return _problem()
    if waiting and not seconds and bool(start) != bool(end):
        seconds = waiting
        prior = True
    if start and end:
        # An explicit reversed new window must reach C031, not get silently rolled into tomorrow.
        if seconds and (task_instant(end) - task_instant(start)).total_seconds() != seconds:
            return _problem("开始时间、持续时间和结束时间不一致，请重新指定作业时间。", "time_duration")
        if (old_start or old_end) and task_instant(end) <= task_instant(start):
            return _problem("结束时间必须晚于开始时间，原时间未修改。", "time_order")
    elif seconds:
        step = timedelta(seconds=seconds)
        if start:
            end = start + step
        elif end:
            start = end - step
        elif old_start:
            end = old_start + step
            prior = True
        elif old_end:
            start = old_end - step
            prior = True
        else:
            return TimeDecision(
                "wait_start",
                issue="已保留持续时长，请补充开始时间，结束时间将自动计算。",
                pending_seconds=int(seconds),
            )
    elif start and old_start and old_end:
        prior = True
        if re.search(r"(?:结束|截止|收工)(?:时间)?(?:保持)?不变", text):
            end = old_end
            method = "end_time_unchanged"
        else:
            end = start + (task_instant(old_end) - task_instant(old_start))
    if not (raw_start and raw_end) and (start or old_start) and (end or old_end):
        if task_instant(end or old_end) <= task_instant(start or old_start):
            return _problem("结束时间必须晚于开始时间，请重新指定作业时间。", "time_order")
    changes = []
    for key, raw, value in ((START, raw_start, start), (END, raw_end, end)):
        if value:
            how = "cross_day_auto_corrected" if method == "range_cross_midnight" else method
            if raw and not (key == END and method == "range_cross_midnight"):
                how = "rule_parser" if re.fullmatch(ISO, raw) else "relative_date_parsed"
            changes.append(_candidate(key, raw or duration or raw_start or raw_end, value, how))
    return TimeDecision(
        "set_window" if len(changes) == 2 else "set_boundary", tuple(changes), inherited=prior,
        rejection="time_order" if start and end and task_instant(end) <= task_instant(start) else "",
    )


def decide(text, state, now, waiting=0):
    """Return None only for a grammar requiring semantic extraction."""
    try:
        if now.utcoffset() is not None:
            now = now.astimezone(BEIJING_TZ)
        # "明天（12月26日）上午九点" contains one date, expressed twice.
        # Keep its calendar day attached to the clock and verify both expressions.
        for note in DATE_NOTE.finditer(text):
            day = now.date() + timedelta(days={"今天": 0, "明天": 1, "后天": 2, "大后天": 3}[note[1]])
            if (int(note[2] or day.year), int(note[3]), int(note[4])) != (day.year, day.month, day.day):
                return _problem("相对日期和括号里的日期不一致，请确认具体作业日期。")
        if NEGATIVE.search(text) or AMBIGUOUS.search(text):
            text, _ = scope_field_holds(text)
        points = list(_points(text))
        if not points and ELAPSED_OFFSET.search(text) and re.search(r"提醒|通知|叫我", text):
            return TimeDecision("hold")
        if (NEGATIVE.search(text) or re.search(r"举个例子|转述|比如|原话是", text)) and (
            points or TIME_HINT.search(text)
        ):
            return TimeDecision("hold")
        if AMBIGUOUS.search(text) and (points or TIME_HINT.search(text)):
            return _problem()
        deltas = list(DELTA.finditer(text))
        delta = deltas[0] if deltas else None
        if len(deltas) > 1:
            return _problem() if points else _paired_boundary_deltas(deltas, state)
        if delta and any(p["amount"] for p in points):
            return _problem()
        if delta and not points:
            return _shift(text, delta, state)
        if delta and points:
            # Handle explicit anchor + relative shift on the complementary boundary (e.g. 开始时间保持23:15，结束时间往后延25分钟).
            bounds = _boundaries(text, points)
            if bounds and len(bounds) == 1:
                anchor_key, anchor_raw = next(iter(bounds.items()))
                anchor_val = _point(anchor_raw, now)
                if not re.search(r"今天|明天|后天|大后天|次日|第二天|月|日|号|\d{4}-", anchor_raw) and (prev_anchor := _old(state, anchor_key)):
                    anchor_val = anchor_val.replace(year=prev_anchor.year, month=prev_anchor.month, day=prev_anchor.day)
                target = delta["target"] or ""
                seconds = _seconds(delta["amount"])
                if seconds:
                    sign = -1 if delta["op"] in ("提前", "缩短", "减少", "少干", "减", "往前调", "往前挪") else 1
                    step = timedelta(seconds=seconds * sign)
                    if anchor_key == START and target.startswith("结束"):
                        base_end = _old(state, END)
                        if base_end and task_instant(base_end + step) > task_instant(anchor_val):
                            return TimeDecision(
                                "set_window",
                                (
                                    _candidate(START, anchor_raw, anchor_val, "rule_parser" if re.fullmatch(ISO, anchor_raw) else "relative_date_parsed"),
                                    _candidate(END, delta[0], base_end + step, "duration_incremental_arithmetic"),
                                ),
                                inherited=True,
                            )
                    elif anchor_key == END and target.startswith("开始"):
                        base_start = _old(state, START)
                        if base_start and task_instant(anchor_val) > task_instant(base_start + step):
                            return TimeDecision(
                                "set_window",
                                (
                                    _candidate(START, delta[0], base_start + step, "start_time_shifted"),
                                    _candidate(END, anchor_raw, anchor_val, "rule_parser" if re.fullmatch(ISO, anchor_raw) else "relative_date_parsed"),
                                ),
                                inherited=True,
                            )
        # Calendar phrases such as "同一天" and "第二天" contain duration
        # tokens. Only look for elapsed time outside matched endpoints.
        compact = _without_points(text, points)
        durations = list(EXPLICIT_DURATION.finditer(compact))
        if len(durations) > 1:
            return _problem()
        duration = durations[0][1] if durations else None
        if not duration and points and not delta and not re.search(r"提前|推迟|不变|保持|[前后]", compact):
            durations = list(DURATION.finditer(compact))
            duration = durations[0][0] if len(durations) == 1 else None
        if not points and not duration:
            return None
        if delta or re.search(r"\b(?:UTC|GMT|CST|EST|PST)\b", text, re.I):
            return None
        bounds = _boundaries(text, points)
        if bounds is None:
            return _problem() if len(points) > 1 and re.search(r"开始时间|结束时间", text) else None
        if bounds and len(bounds) == 1:
            absent = END_LABEL if START in bounds else START_LABEL
            if re.search(absent, text) and not re.search(r"(?:结束|开始)(?:时间)?(?:保持)?不变", text):
                return _problem()
        return _finish(bounds, state, now, text, duration, waiting)
    except (ValueError, TypeError, OverflowError):
        return _problem()


def review(items):
    if not isinstance(items, (list, tuple)):
        return None
    return next((x for x in items if isinstance(x, dict) and x.get("kind") == REVIEW), None)


def duration_evidence(text):
    return bool(
        DURATION.search(text) or re.search(r"持续|时长|半天|一刻钟|\b(?:hours?|minutes?|days?)\b", text, re.I)
    )


def grounded_relation(relation, text):
    if not isinstance(relation, dict) or relation.get("has_duration") is False:
        return None
    raw = str(relation.get("raw_text") or "").strip()
    if not raw or raw not in text or not duration_evidence(raw) or re.search(ISO, raw):
        return None
    return relation


def reconcile(decision, previous, slots, original, updates, issues):
    """Require the entire proposed edit to survive projection and field validation."""
    if previous and not decision and KEYS.intersection(updates):
        # A model-only proposal cannot both commit endpoints and leave the
        # previous review on the checklist. Keep the pending duration intact.
        decision = TimeDecision("clarify", issue=previous.get("message") or PROBLEM, pending_seconds=previous.get("seconds", 0))
    if not decision or decision.operation == "hold":
        return previous
    expected = {c["canonical_key"]: c["normalized_value"] for c in decision.candidates}
    if not expected and not decision.issue:
        return previous
    if previous and previous.get("seconds", 0) == 0 and len(expected) == 1:
        if not (
            (decision.operation == "shift_start" and _old(original, END) is not None)
            or (decision.operation == "shift_end" and _old(original, START) is not None)
        ):
            decision = _problem("原时间仍待核对，请同时提供开始时间和结束时间。")
    for key, value in expected.items():
        slot = slots.get(key)
        try:
            if not slot or slot.status != "valid" or task_instant(slot.value) != task_instant(value):
                decision = _problem()
        except (TypeError, ValueError, OverflowError):
            decision = _problem()
    if not decision.issue:
        return None
    for key in KEYS:
        updates.pop(key, None)
        if key in original:
            slots[key] = original[key].copy()
        elif key in slots and slots[key].status == "valid":
            slots.pop(key)
    if decision.issue not in issues:
        issues.append(decision.issue)
    return {"kind": REVIEW, "message": decision.issue, "seconds": decision.pending_seconds}


def standalone_edit(text):
    """Recognize a whole time instruction, never expand a mixed or quoted request."""
    points = list(_points(text))
    remaining = _without_points(text, points)
    if NEGATIVE.search(text) or not (points or DURATION.search(remaining)):
        return False
    # A qualified duration is still a duration in a complete schedule answer.
    # Remove the qualifier only together with its number and duration unit.
    rest = re.sub(r"(?:预计\s*)?(?:" + DURATION.pattern + r")", "", remaining)
    return bool(
        re.fullmatch(
            r"(?:[\s.,，。！!、；;：:]|请|帮我|把|将|只|仅|设为|调整为|修改为|修改成|修改|改为|改成|改到|改|补充参数|"
            r"开始|起始|结束|作业|任务|整体|全部|时间|时段|时长|持续|保持|不变|不对|更正|为|从|到|至|过|正式|准时|启动|"
            r"或者|或|待定|还没定|一小会儿|一会儿|稍后|往后|往前|延|调|挪|推|提前|推迟|延后|延长|缩短|增加|减少|再|收工|开工)+",
            rest,
        )
    )
