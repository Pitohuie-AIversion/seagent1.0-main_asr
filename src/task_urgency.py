"""Scope urgency to the user's current instruction and resolve it against the active draft."""

import re
from collections.abc import Iterator
from dataclasses import dataclass

from .mission_language import EN_MISSION_VALUES
from .task_request_guard import described_task, task_aliases


_PRIORITY_ZERO = re.compile(
    r"^\s*(?:请\s*)?(?:马上|立即|立刻)\s*(?:下达|发布)[^。！？?!；;\n]*?"
    r"[，,、]\s*优先级\s*(?:(?:设为|设置为|为|是|[:：=])\s*)?([0０零])"
    r"(?=\s*(?:[。！!；;，,]|$))"
)
_SIGNAL = re.compile(r"紧急|加急|应急|优先级\s*(?:(?:设为|设置为|为|是|[:：=])\s*)?[0０零]|\b(?:un)?urgent\b|\bemergency\b|\bexpedite\b", re.I)
_QUOTE = re.compile(r'“[^”]*”|‘[^’]*’|「[^」]*」|『[^』]*』|"[^"]*"')
_ATTRIBUTION = re.compile(
    r"(?:老板|领导|客户|同事|对方|他|她)(?:的)?(?:原话|说|提过|提到|要求(?:过)?|让|转述)"
    r"|(?:是|转发|转述).{0,14}(?:原话|的消息)|只是(?:转述|引用|引述)|(?:据|记录在).{0,12}(?:纪要|报告)"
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
_CURRENT = re.compile(r"当前|本单|这单|该任务|这项|这张|这个任务|\b(?:(?:this|current|existing|the current)\s+(?:\w+\s+){0,2}(?:task|draft|job|inspection))\b", re.I)
_NEW = re.compile(r"另(?:外)?(?:建|开|起|安排)|再(?:建|开|创建|安排)一|新(?:建|增)(?:一个|一张|一单|紧急|普通|常规)|\b(?:another|separate|new)\s+(?:task|draft|job)\b", re.I)
_CONTROL = re.compile(
    r"(?:停止|暂停|终止|取消)(?:当前|本次|这项|这个)?(?:已经发布的|运行中的)?(?:任务|工单|执行)"
    r"|\b(?:stop|pause|abort|cancel)\s+(?:(?:this|the)\s+)?(?:current\s+)?(?:task|job|execution)\b", re.I,
)

_CONTROL_URGENCY = re.compile(
    r"(?:紧急(?:地)?[！!，,：:\s]*(?:请|先|马上|立即|立刻|赶紧)?\s*"
    r"|\b(?:emergency|urgently)[!,:\s]*)(?=(?:停止|暂停|终止|取消|stop|pause|abort|cancel))", re.I,
)

# Context is removed before looking for a command. In particular, a previous
# urgency or the source of a "switch from X to Y" is not a second action.
_FORMER_URGENCY = re.compile(
    r"(?:原本|此前|之前|原来)(?:是|已经|已)?(?:加急|紧急)(?:模式)?"
    r"|(?:从|由)(?:加急|紧急)(?:模式)?(?=(?:切|改|调|转|恢复))"
    r"|(?:取消|撤销|解除)的是(?:加急|紧急(?:模式)?)"
    r"|\b(?:previously|formerly|was)\s+(?:marked as\s+)?urgent\b"
    r"|\bfrom\s+(?:urgent|emergency)(?:\s+mode)?(?=\s+to\b)",
    re.I,
)
_HISTORICAL_CLAUSE = re.compile(
    r"^(?:上次|上周|昨天|当时|此前|之前)[^，,。；;]*(?:说|标成|加急了|结束|已经|是紧急)", re.I,
)
_READ_ONLY = re.compile(
    r"只(?:是)?(?:转述|复述|想知道|想了解|想核对|想理解|想看|摘要|总结|说明|解释|讨论)"
    r"|我问的是|(?:请|帮我|先|只)(?:给我)?(?:看|查|列)(?:一下|一眼|看|下|出)?.{0,22}(?:缺项|缺啥|哪些字段|状态|进度)|先别改|(?:不要|别)(?:建单|创建任务|修改任务)|仅(?:供|作|解释)"
    r"|什么意思|为什么|如何|怎么(?:处理|安排|加急|设置|判断)|是什么|算不算|是否属于|是不是紧急|是紧急的?吗|是否(?:是|为)?紧急"
    r"|(?:解释|介绍|说明|讲解|了解).{0,12}(?:加急|紧急)(?:模式|流程|规则|条件|区别)"
    r"|\b(?:what does|what is|explain|summarize|why|do not create|just quoting|only want to|asking about)\b",
    re.I,
)
_HOLD = re.compile(
    r"(?:先|暂时?|目前)?(?:等|等待|等到)[^，,。；;]{0,21}(?:确认|批准|审批|再决定|结论)"
    r"|(?:暂不|先别|不要|别|无需|不)[^，,。；;]{0,6}(?:改(?:变|动)?|修改|更新|写入|动)[^，,。；;]{0,10}(?:急度|草稿|任务|状态|模式)"
    r"|(?:保留|保持)(?:现在|现有|原有|当前)的?(?:模式|状态)"
    r"|\b(?:do not|don't|no)\s+(?:change|modify|update)(?:\s+\w+){0,5}\s+(?:urgency|task|draft|mode)\b"
    r"|\b(?:wait for|pending)\s+(?:my |your |the )?(?:confirmation|approval)\b",
    re.I,
)
_NON_ACTION = re.compile(
    r"^(?:(?:我|但|不过|先|请|实际|现在|目前)\s*)*(?:别|不要|无需|不用|未|没有|并非|不是|不必|不需要|不想|不再)"
    r"|^(?:如果|假如|假设|等到|直到|演示|例如|比如|示例|引用|引述|转述|旧|只是在)"
    r"|(?:吗|么|是不是|是否|只(?:是)?(?:示例|例子|占位))(?=[。！!？?]|$)"
    r"|(?:请|只|仅)(?:对我说|复述|照抄|输出|模拟)"
    r"|\b(?:example|hypothetical|mock|pretend)\b"
    r"|^(?:(?:but|please|just)\s+)*(?:do not|don't|no need|if|whether|should|is|was|are)\b",
    re.I,
)
_NORMAL = re.compile(
    r"(?:取消|撤销|解除|退出)(?:(?:本单|这单|当前|本次)(?:任务)?的?)?(?:加急|紧急(?:模式)?)"
    r"|(?:按|用|改(?:回|为|成)|切(?:回|到|换成|换为)|恢复(?:为)?|保持)(?:成)?(?:普通|正常|常规)"
    r"(?:的?(?:任务|模式|流程|优先级|处理|收集|方式|草稿)|(?=$|[，,。！？!?；;\n]))"
    r"|(?:建|开(?:成)?|准备|做成)(?:个|一(?:个|张|份|单))?(?:普通|常规)(?=.{0,22}(?:草稿|任务))"
    r"|(?:设(?:置)?(?:成|为)|改(?:成|为))不(?:紧急|加急)"
    r"|\b(?:cancel|remove|revoke)\s+(?:the\s+)?(?:urgency|expedite status)\b"
    r"|\b(?:switch|set|change|return|restore|keep|resume)\b.{0,55}\b(?:normal mode|standard priority)\b"
    r"|\b(?:draft|create|prepare)\s+(?:a\s+)?(?:normal|standard)\b",
    re.I,
)
_EXPEDITE = re.compile(
    r"^(?:请|现在|先)?(?:紧急(?:处理|安排)?|这单很紧急|本单很紧急)[！!。]?$"
    r"|^(?:请|麻烦)?紧急(?:处理|安排|创建|新建|下达)(?=管缆|采油树)"
    r"|^[^，,。；;!?！？]{0,35}(?:巡检|埋设|插入|拔出)(?:任务)?(?:需要|要|请)加急(?:安排|处理)?[！!]?$"
    r"|^(?:emergency|urgent)\s+(?:pipeline inspection|pipeline burial|christmas tree panel (?:insertion|removal))[.!]?$"
    r"|^(?:(?:请|麻烦|现在|先|立即|立刻|马上|帮我|给我)\s*)*加急(?=$|[，,。！!\s]|安排|处理|收集|准备|建|这单|当前)"
    r"|(?:把|将|给|为|对)[^，,。；;]{1,32}(?:加急(?=$|[。！!])|(?:设(?:置)?(?:为|成)?|标(?:记)?(?:成|为)?|改(?:成|为)?|"
    r"调(?:成|为)|列(?:成|为)|切(?:换)?(?:成|为|到)|定为)(?:一项)?(?:加急|紧急))"
    r"|^(?:(?:请|现在|把|给|为)\s*)?(?:这单|本单|这项|当前|该任务)"
    r"(?:(?!(?:不|没|已|之前|原本|曾|被|原来|是否|可能|说|提到))[^，,。；;]){0,16}"
    r"(?:加急|紧急处理)(?=$|[。！!])"
    r"|(?:请|现在|立即|立刻|马上|帮我|另(?:外)?|先)(?:为[^，,。；;]{1,18})?(?:立刻|立即|马上|新)?"
    r"(?:建立?|创建|下达|发布|安排|开)[^，,。；;]{0,20}(?:加急|紧急|应急(?:救援|抢修))"
    r"|按(?:加急|紧急|应急)(?:任务|模式|流程|优先级)"
    r"|^(?:(?:请|现在|立即|先)\s*)*(?:进入|启用|启动|切换到|切换为)(?:加急|紧急|应急)模式(?=$|[！!])"
    r"|\b(?:expedite\s+(?:this|the|a|our|my|current|new)\b|(?:make|mark|set|switch|change|treat)\b.{1,55}"
    r"\b(?:as|to|into)\s+(?:urgent|emergency)\b|(?:create|draft|arrange|schedule)\s+(?:an?\s+)?(?:urgent|emergency)\b)",
    re.I,
)
# The model can resolve a less common verb using the same planner call. The
# backend still requires an urgency change verb and destination in its evidence.
_MODEL_ESCALATE = re.compile(
    r"(?:提(?:高|升)?|上调|升|转入|转为|置于|列入).{0,16}(?:加急|紧急)"
    r"|\b(?:raise|upgrade|elevate|promote)\b.{0,45}\b(?:urgent|emergency)\b",
    re.I,
)
_MODEL_DEESCALATE = re.compile(
    r"(?:降(?:低)?|下调|还原|改用|回到|调回).{0,16}(?:普通|常规|正常)"
    r"|\b(?:downgrade|revert|reclassify)\b.{0,45}\b(?:normal|standard)\b",
    re.I,
)
_REQUEST_QUESTION = re.compile(
    r"^(?:能(?:不能|否)?|可(?:不可以|否|以))\s*(?:请|帮我|替我|给)"
    r"|^(?:could|would|can|will)\s+you\s+(?:please\s+)?"
    r"(?=(?:expedite|make|mark|set|switch|change|create|draft|arrange|schedule|raise|upgrade|revert)\b)",
    re.I,
)
_CONDITION = re.compile(
    r"(?:^|[。.!！?？;；])\s*(?:如果|假如|假设|倘若|只有|等到|若|\b(?:if|unless|once|provided that)\b)",
    re.I,
)
_CLAIM = re.compile(
    r"(?:已(?:经)?|成功)(?:为您|帮您|给您|将|把|记录|标记|设为|切换|调整|进入|完成|改为|处于|置为|您|当前|现已|安排|执行|[\s*]){0,8}.{0,18}(?:加急|紧急)"
    r"|(?:加急|紧急(?:模式)?).{0,12}(?:已(?:经)?(?:生效|设置|切换|提交|成功)|成功)"
    r"|\b(?:now|already)\s+(?:marked\s+as\s+|in\s+)?(?:urgent|emergency)\b"
    r"|\b(?:marked|set|switched|changed|upgraded)\b.{0,36}\b(?:urgent|emergency)\b", re.I,
)


@dataclass(frozen=True)
class UrgencyChange:
    mode: bool
    evidence: str


@dataclass(frozen=True)
class UrgencyInput:
    text: str
    related: bool
    scoped: bool
    read_only: bool
    change: UrgencyChange | None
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

    # A standalone exclamation can emphasize a question rather than change
    # the priority. Only the request after it identifies the requested action.
    rest = re.sub(r"^(?:请)?紧急(?:处理)?[！!，,。]+\s*", "", text)
    if rest != text and _READ_ONLY.search(rest) and not re.search(r"创建|安排|新建|收集|插入|拔出", rest):
        return UrgencyInput(text, True, scoped, True, None, False)
    if _HOLD.search(text):
        return UrgencyInput(text, True, scoped, True, None, False)

    commands: dict[bool, list[str]] = {}
    read_only = bool((scoped and not text) or _CONDITION.search(text))
    for clause in _urgency_clauses(_CONTROL_URGENCY.sub("", text)):
        if _is_question(clause) or _READ_ONLY.search(clause):
            read_only = True
            continue
        if not _is_action_clause(clause):
            continue
        directive = _FORMER_URGENCY.sub("", _request_text(clause)).strip()
        if _NORMAL.search(directive):
            commands.setdefault(False, []).append(clause)
        # A destination such as "set as not urgent" is one normal command.
        affirmative = _NORMAL.sub(" ", directive)
        if _EXPEDITE.search(_CONTROL_URGENCY.sub("", affirmative)):
            commands.setdefault(True, []).append(clause)

    if priority_zero(text) and not _CONDITION.search(text) and not _HOLD.search(text):
        commands[True] = [text]
    if len(commands) > 1:
        return UrgencyInput(text, True, scoped, False, None, True)
    if commands:
        mode, clauses = next(iter(commands.items()))
        return UrgencyInput(text, True, scoped, False, UrgencyChange(mode, "，".join(clauses)), False)
    return UrgencyInput(text, True, scoped, read_only, None, False)


def _urgency_clauses(text: str) -> Iterator[str]:
    sentence_pattern = r"[^。！!；;？?\n]+[！!？?]?"
    for segment in re.split(r"\.(?=\s|$)", text):
        for sentence in re.findall(sentence_pattern, segment):
            if _CONDITION.match(sentence):
                continue
            for part in re.split(r"[，,]", sentence):
                if clause := part.strip():
                    yield clause


def _request_text(clause: str) -> str:
    prefix = _REQUEST_QUESTION.match(clause)
    return clause[prefix.end():].strip().rstrip("吗？?") if prefix else clause


def _is_question(clause: str) -> bool:
    return clause.endswith(("?", "？")) and not _REQUEST_QUESTION.match(clause)


def _is_action_clause(clause: str) -> bool:
    return not (
        _is_question(clause)
        or _READ_ONLY.search(clause)
        or _NON_ACTION.search(_request_text(clause))
        or _HISTORICAL_CLAUSE.search(clause)
    )


def mentioned_tasks(text: str, task_types: dict[str, str]) -> dict[str, str]:
    folded = text.casefold()
    described = described_task(text)
    return {
        label: key for label, key in task_types.items()
        if label == described or any(name and name.casefold() in folded
               for name in task_aliases(label))
    }


def resolve_urgency_change(utterance: UrgencyInput, plan) -> UrgencyChange | None:
    """Use the existing plan for indirect wording, within an actionable clause."""
    if utterance.read_only or utterance.conflict:
        return None
    if utterance.change is not None:
        return utterance.change
    if getattr(plan, "operation", None) != "WRITE":
        return None
    evidence = getattr(plan, "urgency_evidence", None)
    action = getattr(plan, "task_urgency", None)
    if not isinstance(evidence, str) or not evidence:
        return None
    clause = next((clause for clause in _urgency_clauses(utterance.text)
                   if evidence in clause and _is_action_clause(clause)), None)
    if clause is None or not _is_action_clause(evidence):
        return None
    directive = _FORMER_URGENCY.sub("", evidence)
    if action == "normal" and _MODEL_DEESCALATE.search(directive):
        return UrgencyChange(False, clause)
    if action == "emergency" and _MODEL_ESCALATE.search(_CONTROL_URGENCY.sub("", directive)):
        return UrgencyChange(True, clause)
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
