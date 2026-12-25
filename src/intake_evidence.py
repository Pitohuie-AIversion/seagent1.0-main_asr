"""Recognize a complete, unqualified task form before applying a model plan."""
from __future__ import annotations

import re
from dataclasses import dataclass

from .key_field_evidence import assignment_fact, cable_request
from .task_request_guard import analyze_task_request, described_task, task_aliases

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
    query_key: str | None = None
    depth: float | None = None
    unit: str | None = None


def field_assignment(clause, schema, kb):
    unit = _UNIT.fullmatch(clause)
    if unit and "equipment_unit_id" in schema:
        if any(row["unit_id"] == unit[1] for row in kb.robot_fleet["fleet_units"]):
            return "equipment_unit_id", unit[1]
        return None
    if "井口" in clause:
        location = re.sub(r"^(?:请)?(?:把|将)?(?:修改|设置|调整)?", "", clause.partition("井口")[0])
        if location and not any(location in (row["name"], *row.get("aliases", ()))
                                for row in kb.environment["oil_fields"]):
            return None
    return assignment_fact(clause, schema)


def inspect_form(text, kb):
    """Only a unique catalog label plus two different schema fields can start a draft.

    Never infer permission from a substring or from reassembled model segments.
    Unrecognized free-form requests continue through ordinary dialogue planning.
    """
    if not re.search(r"水深|井口|管缆类型|电缆类型|管道类型|机器人编号|设备编号|机号", text):
        return IntakeEvidence()
    mapping = kb.get_task_type_map()
    clauses = [p.strip() for p in _SPLIT.split(text) if p.strip()]
    headers = [(i, name, None) for i, part in enumerate(clauses)
               if (match := _HEADER.fullmatch(part))
               for name in mapping if match[1] in task_aliases(name)]
    # A request like "请准备一条海底油气管道巡检" supplies both the
    # operation and the cable. It still needs a second, independent field.
    for i, part in enumerate(clauses):
        request = cable_request(part)
        if request and request[1] in mapping:
            cable_type, task = request
            headers.append((i, task, cable_type))
    cable = None
    question, hold = bool(_READ.search(text)), bool(_HOLD.search(text))
    start_order = (re.search(r"(?:创建|新建|办理|安排).{0,8}(?:工单|任务|作业)", text)
                   or re.search(r"这单(?:先)?(?:帮我)?(?:记一下|记下来|建起来)", text))
    if (not question and not hold and start_order
            and not re.search(r"加急|紧急|另(?:外|一)|再建", text)):
        described = described_task(text)
        names = set(analyze_task_request(text, mapping).detected_task_types)
        if described in mapping and not names - {described}:
            return IntakeEvidence(task=described)
    if question and not hold and any(
        re.fullmatch(r"(?:(?:请|帮我|给我|现在|先)\s*)*(?:创建|新建|安排)(?:一项|一个)?(?:任务|作业|草稿)", part)
        for part in clauses
    ):
        # An independent, explicit action plus a follow-up is a mixed turn.
        return IntakeEvidence()
    if len(headers) == 1:
        idx, name, cable = headers[0]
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
    assignments = [fact for part in clauses if (fact := field_assignment(part.rstrip("？?"), schema, kb))]
    complete = len(assignments) == len(clauses)
    if cable is not None:
        if cable not in schema.get("cable_type", {}).get("allowed_values", ()):
            return IntakeEvidence()
        assignments.append(("cable_type", cable))
    facts = dict(assignments)
    if len(facts) < 2:
        return IntakeEvidence()
    if hold or question:
        if len(facts) != len(assignments):
            return IntakeEvidence(question=question, hold=hold)
        return IntakeEvidence(question=question, hold=hold, query_key=mapping[name],
                              depth=facts.get("water_depth"), unit=facts.get("equipment_unit_id"))
    if not complete or len(facts) != len(assignments):
        return IntakeEvidence()
    return IntakeEvidence(task=name)


_FEASIBILITY = re.compile(r"可行|评估|风险|能不能做|合适吗|可以吗|合理吗|是否合理|靠谱吗|能否作业|能否执行")


def form_query_reply(form, text, kb, builder):
    """Give a scoped answer, without treating equipment limits as approval."""
    if not form.question:
        return "已按要求保留原状，未创建或修改任务。"
    if not form.query_key:
        return "请先核对重复或冲突的参数。未创建或修改任务。"
    if "需要什么工具" in text:
        fields = builder.get_required(form.query_key, "normal", {})
        options = next((f.get("allowed_values") for f in fields if f["key"] == "payload"), None)
        if options:
            return ("该任务可选的工具有" + "、".join(options)
                    + "。具体组合需结合设备及作业要求核对。未创建或修改任务。")
    if not _FEASIBILITY.search(text):
        return None
    summary = "现有信息不足以确认作业可行性。"
    variants = kb.get_task_allowed_robot_variants(form.query_key)
    if form.unit:
        unit = kb.resolve_robot_unit(form.unit, form.query_key)
        robot = unit and unit["robot"]
        if not robot or not any(r["variant_id"] == robot["variant_id"] for r in variants):
            summary = f"{form.unit} 不在该任务的适用设备范围内。"
        elif form.depth and robot.get("max_depth_m"):
            limit = robot["max_depth_m"]
            relation = "超出" if form.depth > limit else "未超出"
            summary = f"作业水深 {form.depth:g} 米，{relation} {form.unit} 的最大作业水深 {limit:g} 米。"
    elif form.depth and not re.search(r"机号|设备编号|机器人编号", text):
        count = sum((r.get("max_depth_m") or 0) >= form.depth for r in variants)
        summary = f"按 {form.depth:g} 米水深初筛，有 {count} 个适用型号满足水深要求。"
    return (summary + "尚需核对作业时间、位置、设备状态、携带工具和环境约束。"
            "本轮未进行完整准入校验，未创建或修改任务。")
