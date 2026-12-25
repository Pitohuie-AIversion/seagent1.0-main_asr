"""Decisions on the user's own clauses, before the planner can omit a qualifier."""
from __future__ import annotations

import re
from dataclasses import dataclass

from .knowledge_retriever import RobotSelectionDataError
from .device_authorization import exact_variant, named_devices
from .draft_turn import scope_draft_turn, turn_segments
from .task_request_guard import analyze_task_request
from .task_urgency import analyze_urgency, requests_execution_control

_UNSUPPORTED = re.compile(
    r"^(?:(?:再|顺便|另外|请|给我|帮我|替我|去楼下|去|到楼下|同时)\s*)*"
    r"(?:买(?:一)?杯(?P<drink>咖啡|奶茶)|讲(?:一个|个)?(?P<joke>笑话)|"
    r"写(?:一首|首)?(?P<poem>诗)|订(?:一张)?(?P<ticket>机票))\s*[，,。！!；;]?$"
)
_ADD = re.compile(r"(?:另外|此外|还要|再(?:帮我)?(?:创建|新建|安排|做)|同时|并且|以及|和|还有|然后|顺便)")
_COMPARE = re.compile(r"区别|比较|对比|如果|假设|举例|是否|哪种|哪个好|能否|如何|不要创建|不创建|[?？]")
_PICK = re.compile(r"(?:选(?:择)?|先做|先选|就做|我要|处理)?第?([一二三四两1234])(?:个|项|种|条|个任务|项任务)?[。！!]?$")
_NUM = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4}
# Only store facts explicitly attached to a single task. Never replay arbitrary
# free text, instructions to publish or a second task from a saved choice.
_DETAIL = re.compile(r"水深\s*\d{1,5}(?:\.\d+)?\s*(?:米|m)|(?:井口编号|井口|到)[A-Z]\d{1,4}井?"
                     r"|[A-Z]\d{1,4}井|优先级\s*[0-9](?!\d)|机器人编号 [A-Z]+-\d+-\d+|机号待定", re.I)


@dataclass(frozen=True)
class JobChoice:
    task: str
    facts: tuple[str, ...] = ()
    urgent: bool = False

    def request(self):
        return "，".join((("紧急处理！" if self.urgent else "") + "创建" + self.task, *self.facts))

    @classmethod
    def restore(cls, data, names):
        if (not isinstance(data, dict) or not isinstance(data.get("task"), str) or data["task"] not in names
                or type(data.get("urgent")) is not bool or not isinstance(data.get("facts"), list)
                or len(data["facts"]) > 8 or not all(isinstance(x, str) and _DETAIL.fullmatch(x) for x in data["facts"])):
            raise ValueError("Invalid pending task choice")
        return cls(data["task"], tuple(data["facts"]), data["urgent"])


def choose(choices, message):
    text = message.strip().rstrip("。！!")
    if match := _PICK.fullmatch(text):
        number = match[1]
        index = _NUM[number] if number in _NUM else int(number)
        return choices[index - 1] if 1 <= index <= len(choices) else None
    return next((job for job in choices if job.task == text), None)


def separate_requests(message, names):
    """Keep unrelated requests out of a task and preserve independent task targets."""
    clauses = list(turn_segments(message).values())
    kept, unsupported = [], []
    for clause in clauses:
        match = _UNSUPPORTED.fullmatch(clause)
        if match:
            unsupported.append(next(x for x in match.groups() if x))
        else:
            kept.append(clause)
    text = " ".join(kept) if unsupported else message
    scoped = scope_draft_turn(text).text
    analysis = analyze_task_request(scoped, names)
    choices = ()
    if (analysis.should_block and _ADD.search(scoped) and not _COMPARE.search(scoped)
            and not requests_execution_control(scoped)):
        parts = {name: [] for name in analysis.detected_task_types}
        current = None
        leading_urgency = False
        for clause in turn_segments(scoped).values():
            found = analyze_task_request(clause, names).detected_task_types
            if found:
                current = found[0] if len(found) == 1 else None
            if current:
                parts[current].append(clause)
            elif not any(parts.values()) and not found:
                change = analyze_urgency(clause).change
                leading_urgency |= bool(change and change.mode)
        jobs = []
        for name, items in parts.items():
            segment = " ".join(items)
            facts = _choice_facts(segment)
            change = analyze_urgency(segment).change
            urgent = change.mode if change else leading_urgency and not jobs
            jobs.append(JobChoice(name, facts, urgent))
        choices = tuple(jobs)
    return text, unsupported, choices


_UNIT = re.compile(r"(?<![\w-])([a-z]+-\d+(?:cc)?-\d+)(?![\w-])", re.I | re.ASCII)
_HOLD = re.compile(
    r"(?:机器人|设备)暂时不确定|(?:机器人编号|具体机器人|单机|设备编号|机号|具体用哪台|哪台机器|一号机还是二号机)"
    r"[^，,。；;！？?\n]{0,20}(?:暂缓|暂不|先不|还没|尚未|暂未|待定|以后再|稍后再|之后再|先别|再决定)"
    r"|(?:不要|别|不用|暂不|先不|稍后再|以后再)(?:自动|帮我|替我)?(?:确定|指定|选择|选|绑定)"
    r"(?:具体)?(?:机器人|机号|设备|单机|哪台|机(?=\s*(?:$|[，,。；;！!\n])))"
    r"|\b(?:do not|don't|not yet)\s+(?:select|choose|assign)\s+(?:a |the )?(?:unit|robot)\b", re.I)
_RECOMMEND = re.compile(r"(?:推荐|建议)(?:一台|一个|合适的|适用的|一下|个)*(?:机器人|设备|单机|机号)")
_AUTHORIZE = re.compile(r"^(?:请|那就|现在)?(?:你|系统)?(?:帮我|替我|自动|自行)(?:自动)?(?:选择|挑选|选|决定)(?:一台|一个)?(?:合适的|可用的)?(?:设备|机器人|单机|机号)?[。！!]*$")
_NEGATIVE = re.compile(r"不要|不用|别用|别换|不使用|别选|不选|暂不|还没|未确定|是否|能否|如果|还是|或者|推荐|[?？]|\b(?:no|not|without|if|or)\b", re.I)


@dataclass(frozen=True)
class DeviceIntent:
    hold: bool = False
    recommend: bool = False
    authorize: bool = False
    unit: str | None = None
    family: str | None = None
    robot_class: str | None = None
    conflict: bool = False
    models: tuple[str, ...] = ()
    unknown: bool = False

    @property
    def has_selection(self):
        return bool(self.unit or self.family or self.models or self.robot_class)


_MODEL = re.compile(
    r"(?:具体)?(?:设备|机器人|机器|^)型号\s*(?:指定为|改为|换成|改成|设为|为|是|[:：])?\s*"
    r"([^，,；;。！？!?\n]+?)(?=\s*(?:[，,；;。！？!?\n]|(?:具体)?(?:设备编号|机器人编号|机号)|$))"
)
_REFERENCE = re.compile(
    r"只查|查询|查看|比较|对比|介绍|请问|是否|能否|可行|适合吗|多深|怎么样|[？?]|"
    r"假设|如果|举例|示例|原话|转述|上次的记录|仅供参考|先别改|先不改|暂缓修改|"
    r"等我确认|暂不创建|不要创建|不创建|不要改|先别建|先不建"
)


def is_model_assignment(clause):
    return _MODEL.fullmatch(clause) is not None


_DECLINE = (
    r"\s*(?:请|先|请先)?(?:别|不要|暂不|先不|不)(?:再)?(?:换成|改用|使用|用|选)\s*"
    r"(?:设备|机器人|机号|编号)*\s*"
)


def unverified_unit_refusal(clause, kb):
    """A clipped or unknown fleet ID cannot be discarded by a write projection."""
    return bool(re.match(_DECLINE + r"[a-z]+-", clause, _UNIT.flags)
                and not device_change_declined(clause, kb=kb))


def device_change_declined(text, *, kb=None):
    """Match a whole refusal. Only a registered ID can disambiguate another edit."""
    match = re.fullmatch(_DECLINE + _UNIT.pattern + r"[。！!\s]*", text, _UNIT.flags)
    if not match or kb is None:
        return bool(match)
    return any(unit["unit_id"].upper() == match[1].upper()
               for unit in kb.robot_fleet.get("fleet_units", []))


def device_reference_only(text, intent=None):
    """Do not turn a device mentioned in an example or question into a selection."""
    if not (_UNIT.search(text) or _MODEL.search(text) or (intent and intent.has_selection)):
        return False
    parts = turn_segments(text).values()
    if len(parts) == 1 and re.search(r"(?:别|不要|暂不|先不|不)(?:再)?(?:换成|改用|使用|用|选)", text):
        return True
    # An independent request for the remaining fields is not a condition.
    return any(_REFERENCE.search(part) and not re.search(r"还缺什么|还缺哪些|还需要补充什么", part)
               for part in parts)


def device_intent(text, kb):
    clauses = turn_segments(text).values()
    affirmative = [part for part in clauses if not _NEGATIVE.search(part)
                   and not device_change_declined(part.strip(" ，,。；;！!\n"))
                   and not re.search(r"查询|对比|查看|介绍|能带|适合|多深|参数是什么|能力|能做|说明|怎么样|资料|状态|了解|推荐", part)]
    units = {x.upper() for part in affirmative for x in _UNIT.findall(part)
             if re.search(r"用|编号|机号|选|指定|设备|机器人|换成|换为|设为|改成|改为|\b(?:use|select|robot|unit)\b", part, re.I)
             or _UNIT.fullmatch(part.strip(" 。.!！"))}
    try:
        aliases, variants, families, classes = named_devices(
            [part for part in affirmative if not _REFERENCE.search(part)], kb,
        )
    except RobotSelectionDataError:
        return DeviceIntent(hold=True, conflict=True)
    units.update(code.upper() for code in aliases)
    models = tuple(m[1].strip() for part in affirmative if (m := _MODEL.search(part)))
    models = tuple(dict.fromkeys((*models, *sorted(variants))))
    # Canonical IDs in the fleet can include lower-case specifiers (e.g. 324cc).
    canonical = {u["unit_id"].upper(): u["unit_id"]
                 for u in getattr(kb, "robot_fleet", {}).get("fleet_units", [])}
    units = {canonical.get(code, code) for code in units}
    hold = bool(_HOLD.search(text))
    recommend = bool(_RECOMMEND.search(text))
    family = next(iter(families), None)
    conflict = len(units) > 1 or len(families) > 1 or len(classes) > 1 or bool(units and hold)
    return DeviceIntent(
        hold=hold or conflict, recommend=recommend, authorize=bool(_AUTHORIZE.fullmatch(text.strip())),
        unit=next(iter(units)) if len(units) == 1 and not hold else None,
        family=family, robot_class=next(iter(classes), None), conflict=conflict, models=models,
        unknown=bool(kb and units and not units.issubset(canonical.values())),
    )


def _choice_facts(segment):
    # Rebuild only typed, local evidence. A deferral must never be dropped
    # because a nearby value needs confirmation.
    hold = bool(_HOLD.search(segment))
    facts = []
    if not re.search(r"如果|或者|大概|分别|共同|都用|均为", segment):
        for part in turn_segments(segment).values():
            if re.search(r"不|没|别|还是|约|暂|[？?]", part):
                continue
            facts.extend(m[0] for m in _DETAIL.finditer(part)
                         if not m[0].startswith(("机器人编号", "机号")))
        device = device_intent(segment, None)
        if device.unit:
            facts.append("机器人编号 " + device.unit)
        hold |= device.conflict
    if len(facts) > 7:
        facts = []
    if hold:
        facts.append("机号待定")
    return tuple(facts)


def independent_of_depth(clause: str) -> bool:
    """Only ignore complete unrelated choices and missing-field follow-ups."""
    if re.search(r"水深|深度|米|[0-9]|如果|假如|取消|举例|先别改|不修改|不要改|[“”‘’]", clause):
        return False
    return bool(_HOLD.search(clause) or re.fullmatch(
        r"(?:再|请|先|顺便|把|告诉我|列出|看看)*(?:还缺什么|缺哪些参数)(?:一次列给我)?[？?]?", clause,
    ))


def compatible_units(kb, task_key, state):
    return [row["unit_id"] for row in compatible_unit_cards(kb, task_key, state)]


def compatible_unit_cards(kb, task_key, state):
    domain = kb.get_feasible_robot_selection_domain(task_key, state)
    rows = []
    for group in domain["classes"]:
        if state.get("equipment_class") not in (None, group["class_id"], group["full_name"]):
            continue
        for family in group["families"]:
            if state.get("equipment_family") not in (None, family["family_id"], family["full_name"]):
                continue
            brief = (family.get("brief") or "").strip().partition("。")[0]
            for variant in family["variants"]:
                if state.get("equipment_type") not in (None, variant["variant_id"], variant["full_name"]):
                    continue
                for unit in variant["units"]:
                    rows.append(dict(unit_id=unit["unit_id"], model=variant["full_name"],
                                     family=family["full_name"], category=group["full_name"],
                                     brief=brief, required_capabilities=domain.get("required_capabilities", [])))
    return rows


def device_mismatch_reply(kb, task_key, label):
    """Suggest capability-compatible families without promising a specific unit."""
    families = kb.get_task_allowed_robot_family_names(task_key)
    guidance = ("请改选" + "、".join(families) + "，并核对机器人编号。"
                if families else "请核对任务类型和设备能力。")
    return f"{label}与当前任务不匹配，设备能力不满足作业要求。{guidance}未自动替换设备。"


def class_mismatch_reply(kb, task_key, class_id, domain):
    """Explain a rejected category using the same class hierarchy as selection."""
    label = kb.get_robot_classes()[class_id]["full_name"]
    task = kb.task_schemas["task_templates"][task_key]["display_name"]
    choices = []
    for group in domain["classes"]:
        families = "、".join(f["full_name"] for f in group["families"])
        choices.append(f"{group['full_name']}（{families}）" if families else group["full_name"])
    reason = f"按当前设备配置，{task}不能使用「{label}」。"
    guidance = "请改选" + "或".join(choices) + "。" if choices else "暂无可选类别，请核对设备配置。"
    return reason + guidance + "本轮未更改设备。"


def selection_mismatch(kb, task_key, intent):
    """Keep a class with no eligible family distinct from a class awaiting a choice."""
    if intent.family and intent.family not in dict(kb.get_robot_families_for_task(task_key)):
        label = kb.robot_fleet["robot_families"][intent.family]["full_name"]
        return device_mismatch_reply(kb, task_key, label)
    if intent.robot_class and not intent.conflict:
        domain = kb.get_feasible_robot_selection_domain(task_key)
        if not any(c["class_id"] == intent.robot_class and c["families"] for c in domain["classes"]):
            return class_mismatch_reply(kb, task_key, intent.robot_class, domain)
    return ""


def apply_device_evidence(intent, extraction, task_key, kb):
    """Reconcile an authorized update against the catalog before projecting tools.

    Return a blocking message on a source conflict. Never let a model's unit
    silently disambiguate a model shared by several physical robots.
    """
    if not task_key or not intent.has_selection:
        return

    variant = unit = None
    families = {intent.family} if intent.family else set()
    try:
        if intent.unit:
            unit = kb._resolve_robot_unit_exact(intent.unit)
            if not unit:
                extraction["unit_rejection"] = "unit_unknown"
                return f"机号 {intent.unit} 未登记，请核对机器人编号。"
            variant = unit["robot"]
            if not kb.robot_matches_task(variant, task_key):
                extraction["unit_rejection"] = "unit_capability"
                label = f"{unit['unit_id']}（{variant['full_name']}）"
                return device_mismatch_reply(kb, task_key, label)
        for name in intent.models:
            match = exact_variant(name, kb)
            if not match:
                family = kb.resolve_robot_family_id(name)
                if not family:
                    return "无法确认设备型号，请核对型号和任务类型。"
                if family not in dict(kb.get_robot_families_for_task(task_key)):
                    return device_mismatch_reply(kb, task_key, name)
                families.add(family)
                continue
            if not kb.robot_matches_task(match, task_key):
                return device_mismatch_reply(kb, task_key, match["full_name"])
            if variant and variant["variant_id"] != match["variant_id"]:
                return "设备型号与机号或另一项型号不一致，请核对。"
            variant = match
    except RobotSelectionDataError:
        return "设备信息无法唯一匹配，请核对型号和机号。"
    if len(families) > 1 or (variant and families and variant["family_id"] not in families):
        return "设备系列与型号或机号不一致，请核对。"
    family_id = next(iter(families), None)
    family = kb.robot_fleet["robot_families"].get(family_id)
    if family and family_id not in dict(kb.get_robot_families_for_task(task_key)):
        return device_mismatch_reply(kb, task_key, family["full_name"])
    selected_class = (variant or family or {}).get("robot_class")
    if intent.robot_class and selected_class and intent.robot_class != selected_class:
        return "设备类别与型号或机号不一致，请核对。"
    if unit:
        key, value = "equipment_unit_id", unit["unit_id"]
    elif variant:
        key, value = "equipment_type", variant["full_name"]
    elif family:
        key, value = "equipment_family", family["full_name"]
    else:
        key, value = "equipment_class", intent.robot_class
    extraction["slot_candidates"].append(dict(
        raw_key=key, canonical_key=key, raw_value=intent.unit or (intent.models[0] if intent.models else value),
        normalized_value=value, confidence=1.0, resolution_method="canonical_exact",
    ))
