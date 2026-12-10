"""Scope urgency to the user's current instruction and resolve it against the active draft."""

import re
from dataclasses import dataclass

from .mission_language import EN_MISSION_VALUES


_PRIORITY_ZERO = re.compile(
    r"^\s*(?:请\s*)?(?:马上|立即|立刻)\s*(?:下达|发布)[^。！？?!；;\n]*?"
    r"[，,、]\s*优先级\s*(?:(?:设为|设置为|为|是|[:：=])\s*)?([0０零])"
    r"(?=\s*(?:[。！!；;，,]|$))"
)
_SIGNAL = re.compile(r"紧急|加急|应急|优先级\s*(?:(?:设为|设置为|为|是|[:：=])\s*)?[0０零]|\b(?:un)?urgent\b|\bemergency\b|\bexpedite\b", re.I)
_QUOTE = re.compile(r'“[^”]*”|‘[^’]*’|「[^」]*」|『[^』]*』|"[^"]*"')
_ATTRIBUTION = re.compile(
    r"(?:老板|领导|客户|同事|对方|他|她)(?:的)?(?:原话|说|提过|提到|要求过|转述)"
    r"|(?:是|转发|转述).{0,14}(?:原话|的消息)|只是转述|(?:据|记录在).{0,12}(?:纪要|报告)"
    r"|(?:会议纪要|复盘记录).{0,10}(?:写着|写的是|提到)"
    r"|(?:^|[，,])(?:转述|引用|引述)(?:[^。]{0,12})?[:：]"
    r"|(?:the\s+)?(?:boss|manager|client)\s+(?:said|wrote|asked)|verbatim|quoted",
    re.I,
)
_HISTORY = re.compile(r"复盘|回顾|事后总结|(?:昨天|上周|上次|当时).*(?:原话|已经|结束|加急了|标成)|retrospective|postmortem", re.I)
_BACKGROUND = re.compile(
    r"[^，,。！？!?；;\n]*(?:催|赶着|急着)[^，,。！？!?；;\n]*?(?:紧急|很急|着急|急迫)[，,]?"
)
_USER_DIRECTIVE = re.compile(
    r"(?:[，,]\s*|\s*)(?:"
    r"(?=按(?:他|她|老板|领导)(?:刚才)?说的|现在(?:我|请|帮我|给)|我(?:现在|这边|只想|要|要求)|接下来(?:我|请))"
    r"|(?=请(?:只|仅|开个常规|建个普通)))"
)
_CLAUSE_END = re.compile(r"[。！？!?；;\n]|\.(?=\s|$)")
_CURRENT = re.compile(r"当前|本单|这单|这次|该任务|这项|这个任务|本次|\b(?:this|current|existing|the)\s+(?:task|draft|job|inspection)\b", re.I)
_NEW = re.compile(r"另(?:外)?(?:建|开|起|安排)|再(?:建|开|创建|安排)一|新(?:建|增)(?:一个|一张|一单|紧急|普通|常规)|\b(?:another|separate|new)\s+(?:task|draft|job)\b", re.I)
_CONTROL = re.compile(
    r"(?:停止|暂停|终止|取消)(?:当前|本次|这项|这个)?(?:已经发布的|运行中的)?(?:任务|工单|执行)"
    r"|\b(?:stop|pause|abort|cancel)\s+(?:(?:this|the)\s+)?(?:current\s+)?(?:task|job|execution)\b", re.I,
)

_CONTROL_URGENCY = re.compile(
    r"(?:紧急(?:地)?[！!，,：:\s]*(?:请|先|马上|立即|立刻|赶紧)?\s*"
    r"|\b(?:emergency|urgently)[!,:\s]*)(?=(?:停止|暂停|终止|取消|stop|pause|abort|cancel))", re.I,
)

_REQUEST = re.compile(
    r"请|帮我|给我|安排|处理|执行|收集|建(?:个|一|草稿)|下达|发布|改|设|调|切换|取消|恢复"
    r"|模式|这单|当前|本单|\b(?:please|make|mark|set|switch|schedule|draft|arrange|treat|expedite|keep|create)\b",
    re.I,
)
_READ_ONLY = re.compile(
    r"只(?:是)?(?:转述|复述|想知道|想了解|摘要|总结|说明|解释|讨论)|先别改|(?:不要|别)(?:建单|创建任务|修改任务)"
    r"|什么意思|为什么|如何|怎么(?:处理|安排|加急|设置|判断)|是什么|算不算|是否属于|是不是紧急|是紧急的?吗|是否(?:是|为)?紧急|假如"
    r"|如果.{0,12}(?:算|会不会)|(?:解释|介绍|说明|讲解|了解).{0,12}(?:加急|紧急)(?:模式|流程|规则|条件|区别)"
    r"|\b(?:what does|what is|explain|summarize|why|do not create|just quoting)\b",
    re.I,
)
_NORMAL = re.compile(
    r"(?:取消|撤销|解除|退出)(?:(?:本单|这单|当前|本次)(?:任务)?的?)?(?:加急|紧急(?:模式)?)"
    r"|(?:不是|并非|不再|不必|不需要?|不用|不想|不要|别|非|不)(?:要)?"
    r"(?:当成|当作|当|标成|标记为|(?:把|将)[^，,。]{0,14}(?:标成|改成|当作|设为|标为)|作为)?(?:紧急|加急|应急)"
    r"|(?:按|用|改(?:回|为|成)|切(?:回|到)|恢复(?:为)?|保持)(?:成)?(?:普通|正常|常规)(?:任务|模式|流程|优先级|处理|收集|(?=$|[，,。！？!?；;\n]))"
    r"|(?:另(?:外)?建|新建)(?:个|一个|一张|一单)?(?:普通|常规)(?=.{0,20}(?:草稿|任务))"
    r"|\b(?:not urgent|no need to expedite|do not expedite|normal mode|standard priority|cancel the urgency)\b",
    re.I,
)
_ACTIVE_URGENT = re.compile(r"加急|紧急|应急(?:救援|抢修)|\b(?:urgent|emergency|expedite)\b", re.I)
_CLAIM = re.compile(
    r"(?:已(?:经)?|成功)(?:为您|帮您|给您|将|把|记录|标记|设为|切换|调整|进入|完成|改为|处于|置为|您|当前|现已|安排|执行|[\s*]){0,8}.{0,18}(?:加急|紧急)"
    r"|(?:加急|紧急(?:模式)?).{0,12}(?:已(?:经)?(?:生效|设置|切换|提交|成功)|成功)"
    r"|\b(?:now|already)\s+(?:marked\s+as\s+|in\s+)?(?:urgent|emergency)\b"
    r"|\b(?:marked|set|switched|changed|upgraded)\b.{0,36}\b(?:urgent|emergency)\b", re.I,
)


@dataclass(frozen=True)
class UrgencyInput:
    text: str
    related: bool
    scoped: bool
    read_only: bool
    mode: bool | None
    conflict: bool


def priority_zero(message: str) -> re.Match | None:
    if re.search(r"[？?]", message) or _NORMAL.search(message) or _READ_ONLY.search(message):
        return None
    return _PRIORITY_ZERO.match(message)


def analyze_urgency(message: str) -> UrgencyInput:
    if not (_SIGNAL.search(message) or _NORMAL.search(message)):
        return UrgencyInput(message, False, False, False, None, False)

    # Keep quoted field values. Only quoted urgent utterances belong to the
    # reported speech boundary, including quotes with their own punctuation.
    text = _QUOTE.sub(lambda match: " " if _SIGNAL.search(match.group()) else match.group(), message)
    text = _BACKGROUND.sub(" ", text)
    clauses = []
    start = 0
    for end in [*_CLAUSE_END.finditer(text), None]:
        stop = end.end() if end else len(text)
        clause, start = text[start:stop], stop
        if not (_ATTRIBUTION.search(clause) or _HISTORY.search(clause)):
            clauses.append(clause)
        elif own_instruction := _USER_DIRECTIVE.search(clause):
            clauses.append(clause[own_instruction.end():])
    text = "".join(clauses).strip(" ，,：:")
    scoped = text != message.strip(" ，,：:")

    normal = _NORMAL.search(text)
    positive = _CONTROL_URGENCY.sub("", _NORMAL.sub(" ", text))
    clauses = re.split(r"[，,。！!；;？?\n]", positive)
    urgent_command = bool(
        priority_zero(text)
        or any(
            _ACTIVE_URGENT.search(clause)
            and (_REQUEST.search(clause) or _CURRENT.search(clause) or _NEW.search(clause))
            for clause in clauses
        )
        or re.match(r"^\s*(?:(?:请\s*)?加急(?:[，,!！。\s]|$)|紧急[！!：:]|应急(?:抢修|救援)|urgent\b|emergency\b)", positive, re.I)
    )
    read_only = bool(_READ_ONLY.search(text) or (scoped and not text))
    if read_only:
        return UrgencyInput(text, True, scoped, True, None, False)
    if normal and urgent_command:
        return UrgencyInput(text, True, scoped, False, None, True)
    mode = False if normal else True if urgent_command else None
    return UrgencyInput(text, True, scoped, False, mode, False)


def mentioned_tasks(text: str, task_types: dict[str, str]) -> dict[str, str]:
    folded = text.casefold()
    aliases = {
        "管缆埋设": ("管缆覆埋",),
        "采油树控制面板插入": ("采油树插入面板",),
    }
    return {
        label: key for label, key in task_types.items()
        if any(name and name.casefold() in folded
               for name in (label, EN_MISSION_VALUES.get(label), *aliases.get(label, ())))
    }


def model_urgency_mode(utterance: UrgencyInput, plan) -> bool | None:
    """Validate the planner's evidence against the actionable part of this turn."""
    if utterance.read_only or utterance.conflict:
        return None
    if utterance.mode is not None:
        return utterance.mode
    evidence = getattr(plan, "urgency_evidence", None)
    action = getattr(plan, "task_urgency", None)
    if (
        not isinstance(evidence, str) or not evidence or evidence not in utterance.text
        or (utterance.scoped and not _REQUEST.search(evidence))
    ):
        return None
    if action == "normal" and _NORMAL.search(evidence):
        return False
    if action == "emergency" and _ACTIVE_URGENT.search(_CONTROL_URGENCY.sub("", evidence)) and _REQUEST.search(evidence):
        return True
    return None


def answers_task_question(text: str, names: dict[str, str]) -> bool:
    normalized = text.strip(" 。！!").casefold()
    allowed = {name.casefold() for name in names} | {
        EN_MISSION_VALUES.get(name, name).casefold() for name in names
    }
    normalized = re.sub(r"^(?:那就|就是|就做|安排|是)\s*|(?:任务)?(?:吧|\s+please)?$", "", normalized).strip()
    return len(names) == 1 and normalized in allowed


def refers_to_current_task(text: str) -> bool:
    return bool(_CURRENT.search(text))


def requests_execution_control(text: str) -> bool:
    return bool(_CONTROL.search(text))


def requests_new_task(text: str) -> bool:
    return bool(_NEW.search(text))


def urgency_claim(reply: str) -> bool:
    return bool(_CLAIM.search(reply.replace("\n", " ")))
