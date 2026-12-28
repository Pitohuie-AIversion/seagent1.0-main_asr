"""Resolve a read to a worksheet or catalogue source before rendering it."""
from dataclasses import dataclass
import logging

from . import catalogue_options, device_authorization, intake_guidance, read_context, read_source, repeat_guidance, worksheet_options
from .draft_turn import scope_draft_turn, turn_segments
from .knowledge_query_service import ReadTurn
from .mission_language import EN_FIELD_LABELS
from .query_context import Query, Scope, scope_for

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ReadRequest:
    target: str
    field: str = ""
    subject: str = ""
    suggested: str = "not_called"


def explicit_list(message):
    kind = catalogue_options.explicit_options(message)
    if kind:
        return kind
    if device_authorization.asks_for_unit_options(message):
        return "robots"
    return catalogue_options.schema_options(message)


def direct(dm, message):
    if (not dm.task_state.get("task_type_key") and message.strip().rstrip("。！!") in
            {"我想创建一个任务", "我要创建一个任务", "我想建个工单", "我要建单"}):
        return ReadRequest("tasks")
    kind = explicit_list(message)
    if kind:
        return ReadRequest(kind)
    # Existing UI guidance buttons also submit their localized labels as text.
    task = dm.task_state.get("task_type_key")
    if not task or dm.phase in {"done", "rejected"}:
        return None
    if catalogue_options.worksheet_robot_list(message):
        row = worksheet_options.last_row(dm)
        prompt = row.get("option_prompt")
        if worksheet_options.current(dm, prompt):
            kind = worksheet_options.KINDS.get(prompt.get("field"))
            if kind in {"families", "models", "robots"}:
                return ReadRequest(kind)
        menu = worksheet_options.visible_menu(dm)
        if menu and menu["kind"] in {"families", "models", "robots"}:
            return ReadRequest(menu["kind"])
        return ReadRequest("robots")
    text = message.strip().rstrip("。？！?!").lower()
    if text in {"机号是什么", "机号指什么", "机号怎么填", "机器人编号怎么填", "what is a unit id"}:
        return ReadRequest("field_help", "equipment_unit_id")
    if text in {"作业时段指什么", "为什么需要时间", "what is the operation window"}:
        return ReadRequest("field_help", "schedule")
    if text in {"还差什么", "还缺什么", "还缺哪些字段", "what is still missing"}:
        return ReadRequest("missing_fields")
    if text.endswith(("指什么", "是什么意思")) or text.startswith("为什么要填"):
        for f in dm.builder.get_schema(task, dm.mode):
            guide = intake_guidance.field_guidance(f, ())
            if any(text in {f"{name}指什么", f"{name}是什么意思", f"为什么要填{name}"}
                   for name in (guide["term"], f.get("label"))):
                return ReadRequest("field_help", f["key"])
    return None


def planned(dm, message, route):
    plan = route.interaction_plan
    if (not plan or plan.operation != "READ" or plan.write_segments
            or plan.request_scope not in {None, "task"} or scope_draft_turn(message).excluded
            or (plan.read_segments and set(turn_segments(message)) != set(plan.read_segments))):
        return None
    ctx = read_context.current()
    if not ctx:
        return None
    target, field, reference = plan.read_target, plan.read_field or "", plan.read_reference
    subject_text = plan.subject_text
    if not target:
        if len(turn_segments(message)) != 1:
            return None
        source = read_source.resolve(dm.llm, message, ctx)
        if source is None:
            return None
        target, reference, field = source["target"], source["reference"], source.get("field") or ""
        subject_text = source.get("device") or subject_text
    if target in {"device_knowledge", "device_payloads"} and (
            plan.relation in {"compare", "status", "limitations"} or plan.source_policy == "realtime_state"):
        return None
    return resolve_reference(dm, message, ctx, target, field, reference, subject_text, route.query_intent)


def payload_question(dm, message):
    ctx = read_context.current()
    if not ctx or len(turn_segments(message)) != 1 or scope_draft_turn(message).excluded:
        return None
    alias, entities = dm.kb._find_query_entity_targets(message)
    if entities and scope_for(message, "TOOL_QUERY") == Scope.CATALOG:
        return ReadRequest("device_payloads", subject=alias, suggested="payload_query")
    source = read_source.resolve(dm.llm, message, ctx)
    if source and source["target"] in {"tools", "device_payloads"}:
        # parse_request already grounded the object as payload in this turn.
        # A reference to "this job" scopes the list; it need not name a prior menu.
        return resolve_reference(dm, message, ctx, source["target"], "", "explicit",
                                 source.get("device"), "payload_query")
    return None


def resolve_reference(dm, message, ctx, target, field, reference, subject_text, suggested):
    if reference == "current_menu":
        menu = ctx["menu"]
        if not menu or not worksheet_options.current(dm, ctx):
            return ReadRequest("clarify")
        target = menu["kind"]
    if reference == "current_prompt":
        keys = ctx["prompt_fields"]
        if len(keys) != 1 or not worksheet_options.current(dm, ctx):
            return ReadRequest("clarify")
        field = keys[0]
        target = "field_help" if target == "field_help" else worksheet_options.KINDS.get(field, "field_help")
    if target in {"device_knowledge", "device_payloads"}:
        # Live status, comparisons and specialized telemetry keep their own evidence path.
        alias, matches = dm.kb._find_query_entity_targets(message)
        subject = alias if matches else ""
        if not subject and subject_text:
            named, hits = dm.kb._find_query_entity_targets(subject_text)
            authorized = {ctx["knowledge"].get("last"), dm.task_state.get("equipment_unit_id"),
                          dm.task_state.get("equipment_type")}
            if hits and named in authorized:
                subject = named
        if not subject:
            return ReadRequest("clarify_device")
        return ReadRequest(target, subject=subject, suggested=suggested)
    return ReadRequest(target, field, suggested=suggested)


def answer(dm, message, request_id, request):
    target = request.target
    english = dm._reply_in_english
    task = dm.task_state.get("task_type_key")
    logger.info("read_route request_id=%s target=%s suggested=%s", request_id, target, request.suggested)
    if target in worksheet_options.SOURCES:
        if target == "robots" and (not task or dm.phase in {"done", "rejected"}):
            reply = "Create a task first to see matching units." if english else "当前没有待选机的任务草稿。请先创建任务，再查询匹配的机号。"
            return dm._record_urgency_reply(message, reply)
        return worksheet_options.show(dm, target, message, request_id)
    if target in {"device_knowledge", "device_payloads"}:
        relation = "payload" if target == "device_payloads" else "describe"
        return dm._answer_read_turn(message, ReadTurn((Query(Scope.CATALOG, relation, request.subject),)), request_id)
    if target == "clarify":
        return worksheet_options.unknown(dm, message, request_id)
    if target == "clarify_device":
        reply = "Which model or unit do you mean?" if english else "你想了解哪款设备？可以给我型号或机号。"
    elif target == "missing_fields":
        if not task:
            reply = "There is no current draft." if english else "当前还没有工单草稿。"
        else:
            fields = dm._missing_user_fields(task)
            labels = [EN_FIELD_LABELS.get(f["key"], f["key"]) if english else f.get("label") or f["key"] for f in fields]
            reply = (("Still to fill in: " + ", ".join(labels) if english else "这张草稿还需要填写" + "、".join(labels))
                     if labels else ("All required details are recorded." if english else "必填信息已经齐了。"))
    elif request.field == "equipment_unit_id" and task:
        reply = repeat_guidance.GUIDES["unit_unknown"][2 if english else 1] + "\n\n" + dm._device_menu(task)
    elif request.field == "schedule":
        reply = ("The operation window is the start and end time. You can also give a start and duration."
                 if english else "作业时段是这次作业的开始时间和结束时间。也可以告诉我开始时间和预计时长。")
    else:
        fields = dm.builder.get_schema(task, dm.mode) if task else []
        field = next((f for f in fields if f["key"] == request.field), None)
        if field:
            reply = intake_guidance.field_guidance(field, ())["help"]["en" if english else "zh"]
        else:
            reply = "Which worksheet field do you mean?" if english else "你希望了解工单里的哪个字段？"
    return dm._record_urgency_reply(message, reply)
