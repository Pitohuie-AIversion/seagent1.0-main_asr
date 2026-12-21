"""Recognize a complete, unqualified task form before applying a model plan."""
from __future__ import annotations

import re
from dataclasses import dataclass

from .key_field_evidence import assignment_key
from .task_request_guard import analyze_task_request, task_aliases

_SPLIT = re.compile(r"[，,；;。！!\n]+")
_UNIT = re.compile(r"(?:具体)?(?:机器人编号|设备编号|机号)\s*(?:为|是|[:：])?\s*([A-Za-z0-9-]+)")
_HEADER = re.compile(r"(?:(?:任务类型|作业类型|任务名称)\s*[:：为]?\s*)?(.+?)(?:任务|作业)?")
# A prohibition or question applies to the whole form, even when the planner
# includes only its data clauses in write_segments.
_READ = re.compile(
    r"[？?]|请问|咨询|解释|比较|对比|查询|是否|能否|能不能|可不可以|可行|合适吗|怎么样|怎么做|如何|"
    r"评估|检查一下|什么条件|需要什么|有哪些|有什么|行吗|可以吗|合理吗|靠谱吗|只看|只想了解"
)
_HOLD = re.compile(
    r"(?:勿|不要|不需要|无需|先别|别|暂不|先不|不想|不用|禁止|不许|不能|不)(?:现在|帮我|直接|再)?"
    r"(?:创建|新建|建|下单|立项|安排|操作|执行|写入|保存|记录|修改|登记|提交)|"
    r"(?:等|待).{0,20}(?:批准|确认|审批)|暂缓|仅供参考|转述|引述|原话|假设|假如|如果|举例|示例|"
    r"复盘|历史记录|昨天的记录|上次的记录|仅供讨论|仅作参考"
)


@dataclass(frozen=True)
class IntakeEvidence:
    task: str | None = None
    question: bool = False
    hold: bool = False


def _field(clause, schema, kb):
    unit = _UNIT.fullmatch(clause)
    if unit and "equipment_unit_id" in schema:
        if any(row["unit_id"] == unit[1] for row in kb.robot_fleet["fleet_units"]):
            return "equipment_unit_id"
        return None
    if "井口" in clause:
        location = clause.partition("井口")[0]
        if location and not any(location in (row["name"], *row.get("aliases", ()))
                                for row in kb.environment["oil_fields"]):
            return None
    return assignment_key(clause, schema)


def inspect_form(text, kb):
    """Only a unique catalog label plus two different schema fields can start a draft.

    Never infer permission from a substring or from reassembled model segments.
    Unrecognized free-form requests continue through ordinary dialogue planning.
    """
    if not re.search(r"水深|井口|管缆类型|电缆类型|管道类型|机器人编号|设备编号|机号", text):
        return IntakeEvidence()
    mapping = kb.get_task_type_map()
    clauses = [p.strip() for p in _SPLIT.split(text) if p.strip()]
    headers = [(i, name) for i, part in enumerate(clauses)
               if (match := _HEADER.fullmatch(part))
               for name in mapping if match[1] in task_aliases(name)]
    question, hold = bool(_READ.search(text)), bool(_HOLD.search(text))
    if question and not hold and any(
        re.fullmatch(r"(?:(?:请|帮我|给我|现在|先)\s*)*(?:创建|新建|安排)(?:一项|一个)?(?:任务|作业|草稿)", part)
        for part in clauses
    ):
        # An independent, explicit action plus a follow-up is a mixed turn.
        return IntakeEvidence()
    if len(headers) == 1:
        idx, name = headers[0]
        clauses.pop(idx)
    elif question or hold:
        # A leading "请问" or "举例：" can be attached to the name.
        names = analyze_task_request(text, mapping).detected_task_types
        if len(names) != 1 or re.search(r"(?:请|帮我|现在|顺便)(?:创建|新建|安排)", text):
            return IntakeEvidence()
        name = names[0]
    else:
        return IntakeEvidence()
    template = kb.get_task_schema(mapping[name])
    schema = {f["key"]: f for f in template["output_schema"]["normal"]}
    keys = [_field(part.rstrip("？?"), schema, kb) for part in clauses]
    facts = set(keys) - {None}
    if len(facts) < 2:
        return IntakeEvidence()
    if hold or question:
        return IntakeEvidence(question=question, hold=hold)
    if len(facts) != len(keys):
        return IntakeEvidence()
    return IntakeEvidence(task=name)
