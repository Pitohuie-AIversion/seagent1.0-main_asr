"""Deterministic pre-write analysis for compound task requests."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable

from .mission_language import EN_MISSION_VALUES


_REPLACEMENT_RE = re.compile(
    r"(?:改成|改为|换成|换为|更换为|调整为|替换为|替换成|切到|切换到|切换为|改用|改选|换用|重新选择|重新指定|改选为|更换成|更换为|帮我改成|改作|换成做|换做|重新配|重新装|重新挂)"
)


_QUOTED_TEXT = re.compile(r'“[^”]*”|‘[^’]*’|「[^」]*」|『[^』]*』|"[^"]*"')
_DRAFT_CONTEXT_BLOCK = re.compile(
    r"[？?]|(?:假如|假设|如果|倘若|原话|转述|引述|引用|示例|演练|演示|举例|复盘|昨天|上周|上次|当时)"
    r"|(?:老板|领导|主管|客户|同事|对方)(?:说|要求|让|提到)"
    r"|(?:等|等待|等到).{0,16}(?:确认|批准|审批|结论)"
    r"|(?:不要|别|不用|无需|暂不|先不|不想)(?:先|现在|再|给我|帮我)?"
    r"(?:(?:把|将)[^，,。；;]{1,22})?(?:创建|新建|建立|建|开|安排|准备|收集|做|改(?:动|变)?|修改|写入)"
    r"|(?:不要|别|暂不)(?:先|现在)?(?:动|碰)(?:现有|当前|这个|这项)?(?:草稿|任务)"
)
_DRAFT_ACTION = re.compile(
    r"^(?:(?:请|现在|先|帮我|给我|麻烦)\s*)*(?:"
    r"(?:创建|新建|建立|建|开|准备)[^。]{0,30}草稿"
    r"|(?:把|将)[^。]{1,34}(?:(?:准备|整理|做|开)成(?:一(?:个|份|张))?(?:普通|常规)?草稿|排上)"
    r"|(?:开始)?收集(?:任务|作业)?(?:参数|资料|信息))(?:吧|就行)?$"
)
_CONTINUE_COLLECTION = re.compile(
    r"(?:\s*(?:我\s*)?(?:并\s*)?不是(?:要|想)(?:把|将|给)?[^，,。]{0,24}"
    r"(?:加急|紧急)(?:模式)?[，,])?\s*"
    r"(?:请\s*)?(?:继续|接着)(?:按(?:普通模式|正常方式|常规方式)|正常|照常)?"
    r"收集(?:任务|作业)?(?:参数|资料|信息)?[。！!\s]*"
)


@dataclass(frozen=True)
class TaskRequestAnalysis:
    detected_task_types: tuple[str, ...] = ()
    unsupported_clauses: tuple[str, ...] = ()
    is_explicit_replacement: bool = False

    @property
    def should_block(self) -> bool:
        return len(self.detected_task_types) > 1 and not self.is_explicit_replacement

    def build_reply(self) -> str:
        parts: list[str] = []
        if len(self.detected_task_types) > 1:
            choices = "、".join(self.detected_task_types)
            parts.append(
                f"检测到您同时提出了多个水下任务：{choices}。"
                "一次只能创建一个任务，请选择当前要规划的任务。"
            )
        else:
            parts.append("请一次只提交一个受支持的水下任务。")
        return "".join(parts)


def analyze_task_request(
    user_message: str,
    supported_task_types: Iterable[str],
) -> TaskRequestAnalysis:
    """Analyze one WRITE message without mutating dialogue or task state."""
    text = str(user_message or "").strip()
    if not text:
        return TaskRequestAnalysis()

    alias_to_canonical = _build_task_aliases(supported_task_types)
    detected = _detect_task_types(text, alias_to_canonical)
    replacement = _is_explicit_replacement(text, alias_to_canonical)
    return TaskRequestAnalysis(
        detected_task_types=detected,
        is_explicit_replacement=replacement,
    )


def unspecified_project(message, task_names):
    """A project object alone does not identify an operation in the task catalogue."""
    match = re.fullmatch(r"(?:请|帮我|我想|我要|我需要|麻烦)*(?:新建|创建|建)(?:一[个项张]|个)?"
                         r"([^，,。；;？！?！]{1,32})项目[。！!]*", message.strip())
    if not match or _DRAFT_CONTEXT_BLOCK.search(message):
        return False
    name = match[1]
    return not any(alias.startswith(name) or alias in name for task in task_names for alias in task_aliases(task))


_INSPECTION_ALIASES = ("管线巡检", "海底管线巡检", "海底管缆巡检")


def described_task(text):
    """Read an ordinary verb and its physical object within the same clause."""
    if _DRAFT_CONTEXT_BLOCK.search(text) or re.search(r"不要|或者|还是|不是|可否|能否", text):
        return None
    found = set()
    for clause in re.split(r"[，,。；;！？?!\n]", text):
        if "采油树" in clause and "面板" in clause:
            if re.search(r"取出|拔出", clause):
                found.add("采油树控制面板拔出")
            if "插入" in clause:
                found.add("采油树控制面板插入")
        if re.search(r"管道|管线|电缆|通信缆|光缆|管缆", clause):
            if re.search(r"巡查|巡检|检查", clause):
                found.add("管缆巡检")
            if re.search(r"埋设|埋好|埋入", clause):
                found.add("管缆埋设")
    return next(iter(found)) if len(found) == 1 else None


def task_aliases(label: str) -> tuple[str, ...]:
    aliases = [label, EN_MISSION_VALUES.get(label)]
    if "控制面板" in label:
        aliases.extend([label.replace("控制面板", ""), label.replace("控制面板", "面板"),
                        label.replace("控制面板", "") + "面板"])
    if label == "管缆巡检":
        aliases.extend(_INSPECTION_ALIASES)
    if label == "管缆埋设":
        aliases.append("管缆覆埋")
    return tuple(x for x in aliases if x)


def _build_task_aliases(supported_task_types: Iterable[str]) -> dict[str, str]:
    aliases: dict[str, str] = {}
    for raw_task_type in supported_task_types:
        canonical = str(raw_task_type or "").strip()
        if not canonical:
            continue
        aliases[canonical] = canonical
        for name in task_aliases(canonical):
            aliases[name] = canonical
    return aliases


def _detect_task_types(
    text: str,
    alias_to_canonical: dict[str, str],
) -> tuple[str, ...]:
    matches: list[tuple[int, int, str]] = []
    for alias, canonical in alias_to_canonical.items():
        for match in re.finditer(re.escape(alias), text, re.I):
            matches.append((match.start(), -len(alias), canonical))

    detected: list[str] = []
    for _, _, canonical in sorted(matches):
        if canonical not in detected:
            detected.append(canonical)
    return tuple(detected)


def _is_explicit_replacement(
    text: str,
    alias_to_canonical: dict[str, str],
) -> bool:
    for match in _REPLACEMENT_RE.finditer(text):
        before = _detect_task_types(text[: match.start()], alias_to_canonical)
        after = _detect_task_types(text[match.end() :], alias_to_canonical)
        if before and after and before[-1] != after[0]:
            return True
    return False


def explicit_draft_task(text: str, supported_task_types: Iterable[str]) -> str | None:
    """Find the single named catalog task in a direct request to start collecting."""
    actionable = _QUOTED_TEXT.sub(" ", text)
    if _DRAFT_CONTEXT_BLOCK.search(actionable):
        return None
    clauses = re.split(r"[，,。！!；;\n]", actionable)
    names = tuple(supported_task_types)
    direct_names = names + _INSPECTION_ALIASES if "管缆巡检" in names else names
    direct = any(
        re.fullmatch(r"(?:请|现在|先|帮我|给我|麻烦|想|我想|另外)*\s*(?:创建|新建|建立|安排)(?:一个|一项)?\s*"
                     + re.escape(name) + r"(?:任务|作业)?", clause.strip())
        for clause in clauses for name in direct_names
    )
    # A scheduling instruction can follow the named job in a separate clause (INT-24).
    # Bind the instruction to that job, so an unrelated request cannot adopt a task mention.
    if not direct:
        for name in direct_names:
            if re.fullmatch(
                r"(?:今天|明天|后天)?(?:我|我们)?(?:就)?(?:要|需要|想)做\s*"
                + re.escape(name) + r"(?:任务|作业)?[，,。；;]\s*(?:请|麻烦)?(?:帮我|给我)安排(?:一下)?[。！!\s]*",
                actionable.strip(),
            ):
                return analyze_task_request(name, names).detected_task_types[0]
    if not direct and not any(_DRAFT_ACTION.fullmatch(clause.strip()) for clause in clauses):
        return None
    tasks = analyze_task_request(actionable, names).detected_task_types
    return tasks[0] if len(tasks) == 1 else None


def continues_draft_collection(text: str) -> bool:
    """A request to resume collection with no other field updates."""
    return bool(_CONTINUE_COLLECTION.fullmatch(text))
