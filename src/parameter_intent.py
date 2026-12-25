"""Arbitrate draft parameter instructions before applying a planner projection.

A complete instruction can authorize a WRITE, never a value, publication or
execution. Values still go through the field-specific transaction validators.
"""
from __future__ import annotations

from dataclasses import dataclass
import re

from . import payload_editor, time_decision as times
from .coord_parser import ROUTE_KEYS, inspect_route
from .device_authorization import asks_for_unit_options, standalone_menu_request
from .draft_turn import conditional_qualifier, local_hold, turn_segments
from .intake_evidence import field_assignment
from . import depth_decision
from .turn_decisions import device_change_declined, is_model_assignment, unverified_unit_refusal

# Only whole qualifiers veto an otherwise valid edit. A separate instruction
# such as "设备稍后再选" must not cancel a depth update.
_PAUSE = re.compile(
    r"(?:请|先|暂时|现在|本轮|这次)*(?:不要|不用|先别|别|暂不|先不|不|请勿|暂缓)"
    r"(?:直接|帮我|再)?(?:改|动|改动|修改|调整|写入|保存|记录|更新|设置)(?:草稿|参数|任务)?(?:了)?"
    r"|(?:等|待)(?:我|我再|领导)?(?:确认|批准|审批)(?:之后|后)?(?:再(?:改|修改|写入|保存|执行))?"
    r"|(?:仅供参考|仅作示例|稍后再改|暂缓)"
)
_ASK = re.compile(r"(?:这样|这么|这样改|这样设置)?(?:合适|可以|合理|可行|行|对|能用|能执行)吗")
_CONTEXT = re.compile(r"^(?:如果|假设|假如|举例|比如|例如|示例|原话|转述|只查|只咨询|请问|查询|查看|仅供参考)")
_DEVICE_COMMAND = re.compile(r"准备做|创建|新建|安排|先建|做个")


def device_instruction(text, device, *, target, draft_key, deferred):
    """Keep catalogue selection and delegation tied to an actual task request."""
    if not (deferred or device.has_selection or device.recommend or device.authorize):
        return False
    if re.search(r"只查|只想了解|不要创建|能否|是否|[?？]", text):
        return False
    if draft_key:
        return True
    if not target:
        return False
    return bool(_DEVICE_COMMAND.search(text) or (
        (device.unit or device.models) and re.match(
            r"^(?:我想做|帮我做|计划开展|我要做|请开展)\s*" + re.escape(target) + r"(?:任务|作业)?[，,。；;\n]", text,
        )
    ))


@dataclass(frozen=True)
class ParameterDecision:
    write: bool = False
    strict: bool = False
    hold: bool = False
    fields: frozenset[str] = frozenset()
    depth: depth_decision.Binding | None = None
    depth_limit: depth_decision.DepthDecision | None = None

    def scope_candidates(self, extraction):
        """Limit extraction to the requested fields. Tool edits use the original text."""
        if not self.fields:
            return
        extraction["slot_candidates"] = [
            c for c in extraction.get("slot_candidates", [])
            if not isinstance(c, dict) or c.get("canonical_key") in self.fields
        ]
        extraction["list_mutations"] = []


def _clauses(text):
    return {i: s for i, part in turn_segments(text).items() if (s := part.strip(" \t\n，,。；;！!？?"))}


def _depth_instruction(text, parts, kb):
    if binding := depth_decision.instruction(text):
        return binding
    # The full-turn veto and alternatives have already been checked. Only
    # complete local restrictions may accompany a single independent edit.
    edits = [part for part in parts if not (
        local_hold(part) or depth_decision.keeps_other_fields(part)
        or device_change_declined(part, kb=kb)
    )]
    return depth_decision.instruction(edits[0]) if len(edits) == 1 else None


def edit_with_menu(text, kb):
    """Only detach a read when the remaining turn independently authorizes an edit."""
    if re.search(r"[?？]", text) or not re.search(r"(?:改|设置|设定|设|调整)[成为]", text):
        return None
    segments = turn_segments(text)
    menus = [i for i, part in segments.items() if standalone_menu_request(part.strip(" ，,。；;！!\n"))
             or asks_for_unit_options(part.strip(" ，,。；;！!\n"))]
    if len(menus) != 1:
        return None
    edit = "".join(part for i, part in segments.items() if i != menus[0]).rstrip("，,；;。！!")
    # Bare measurements may be selection criteria. Retain every other
    # qualifier for normal whole-turn authorization and candidate validation.
    parts = list(_clauses(edit).values())
    if not re.search(r"(?:改|设置|设定|设|调整)[成为]", edit):
        return None
    if _depth_instruction(edit, parts, kb):
        return edit
    # A menu can also accompany a complete time window and depth change.
    # Never use an instruction about time to promote a bare depth criterion.
    depths = [part for part in parts if not local_hold(part) and not times.standalone_edit(part)]
    if (len(depths) == 1 and depth_decision.assignment(depths[0])
            and re.search(r"(?:改|设置|设定|设|调整)[成为]", depths[0])):
        return edit
    return None


def _tool_assignment(part, kb):
    request = payload_editor.parse_request(part, kb.assets.get("payload_catalog", {}))
    return request.standalone and request.edits and not request.read


def _assignments(parts, schema, kb, route_edit, device_order, tool_order):
    """Accept a compound instruction only when every clause is accounted for."""
    keys = set()
    for part in parts:
        if local_hold(part):
            continue
        fact = field_assignment(part, schema, kb)
        if fact:
            keys.add(fact[0])
        elif device_order and is_model_assignment(part):
            keys.add("equipment_type")
        elif tool_order and _tool_assignment(part, kb):
            keys.add("payload")
        elif route_edit.points and (point := inspect_route(part, {})).standalone:
            keys.update(point.points)
        elif times.KEYS <= schema.keys() and times.standalone_edit(part):
            keys.update(times.KEYS)
        else:
            return frozenset()
    return frozenset(keys)


def decide_parameters(text, schema, kb, *, active, whole, form_task, route_edit,
                      device_order, tool_order, context_write, protected, depth_answers=frozenset()):
    """Resolve precedence once, before any model-selected text can be applied."""
    if protected:
        return ParameterDecision()
    clauses = _clauses(text)
    parts = list(clauses.values())
    if len(parts) == 1 and re.search(r"水深|深度", text) and re.search(r"吗[？?]?$", text):
        return ParameterDecision(hold=True)
    if active and parts:
        # Qualifiers may be outside the model's proposed write_segments.
        if (any(_PAUSE.fullmatch(p) or _ASK.fullmatch(p) or conditional_qualifier(p) for p in parts)
                or _CONTEXT.match(text) and not re.search(r"[,，;；。]\s*(?:再|现在|另|请|帮我|把|将)", text)):
            if (device_order or tool_order or route_edit.points or depth_answers or times.ELAPSED_OFFSET.search(text) or
                    re.search(r"水深|深度|井口|(?:管缆|管道|电缆)类型|开始时间|结束时间|作业时长", text)):
                return ParameterDecision(hold=True)
    if form_task:
        return ParameterDecision(write=True, strict=True)
    if active and "water_depth" in schema and parts:
        if any(unverified_unit_refusal(part, kb) for part in parts):
            return ParameterDecision(hold=True)
        # A complete correction may supersede a rejected *different* value.
        # Otherwise the model can narrow the evidence, never drop a veto.
        limit = depth_decision.restriction(clauses, depth_answers)
        if limit and not depth_decision.instruction(text):
            if any(device_change_declined(p, kb=kb) for p in parts) or re.search(r"[？?]", text):
                return ParameterDecision(hold=True)
            return ParameterDecision(write=bool(tool_order or device_order or context_write),
                                     depth_limit=limit)
    if active and whole and not context_write:
        # A user may separate labelled depth and the time window with spaces
        # instead of punctuation. Both sides must be complete instructions.
        if times.KEYS <= schema.keys() and "water_depth" in schema and (offset := times.ELAPSED_OFFSET.search(text)):
            prefix = text[:offset.start()].strip(" ，,。；;\n")
            binding = depth_decision.assignment(prefix)
            if binding and times.standalone_edit(text[offset.start():]):
                return ParameterDecision(write=True, strict=True, fields=frozenset(times.KEYS | {"water_depth"}),
                                         depth=binding)
        if route_edit.standalone:
            return ParameterDecision(write=True, strict=True, fields=frozenset(ROUTE_KEYS))
        if times.KEYS <= schema.keys() and times.standalone_edit(text):
            return ParameterDecision(write=True, fields=frozenset(times.KEYS))
        if not re.search(r"[？?]", text):
            if "water_depth" in schema and (binding := _depth_instruction(text, parts, kb)):
                return ParameterDecision(write=True, strict=True, fields=frozenset({"water_depth"}), depth=binding)
            fields = _assignments(parts, schema, kb, route_edit, device_order, tool_order)
            if fields:
                return ParameterDecision(write=True, strict=True, fields=fields)
        if "water_depth" in schema and depth_decision.guarded(text):
            return ParameterDecision(hold=True)
    return ParameterDecision(write=bool(tool_order or device_order or context_write))
