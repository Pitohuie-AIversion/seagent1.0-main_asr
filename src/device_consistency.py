"""Reconcile the authorized projection with the actual, normalized draft before commit."""
from copy import deepcopy
from dataclasses import dataclass

from . import payload_editor
from .knowledge_retriever import RobotSelectionDataError


@dataclass(frozen=True)
class Selection:
    task: str
    unit: str | None
    model: str | None
    family: str | None
    robot_class: str | None
    tools: tuple[str, ...]
    pending_payload: dict | None = None

    @classmethod
    def projected(cls, state, tools, *, requested_unit=None, deferred=False, pending_payload=None):
        # Never retain a reference to the mutable list passed into the slot handlers.
        return cls(state["task_type_key"], None if deferred else requested_unit or state.get("equipment_unit_id"),
                   state.get("equipment_type"), state.get("equipment_family"),
                   state.get("equipment_class"), tuple(tools),
                   deepcopy(pending_payload.to_dict()) if pending_payload is not None else None)

    def check(self, slots, kb, builder, mode, catalog):
        """Return a private reason. The caller discards the whole working copy on failure."""
        state = {k: s.value for k, s in slots.items() if s.status == "valid" and s.value is not None}
        if state.get("task_type_key") != self.task or state.get("equipment_unit_id") != self.unit:
            return "device_selection"
        payload = state.get("payload", [])
        slot = slots.get("payload")
        if self.pending_payload is not None:
            if slot is None or slot.to_dict() != self.pending_payload:
                return "device_payload"
            payload = slot.value
        elif slot and slot.status == "missing" and slot.value not in (None, []):
            return "device_payload"
        if not isinstance(payload, list) or tuple(payload) != self.tools:
            return "device_payload"
        try:
            # Both sides must describe a legal lineage. A historical selector
            # can retain its original spelling without changing the device.
            projected = dict(task_type_key=self.task, equipment_class=self.robot_class,
                             equipment_family=self.family, equipment_type=self.model,
                             equipment_unit_id=self.unit)
            expected = kb.validate_robot_selection_from_task_state(projected) or {}
            resolved = kb.validate_robot_selection_from_task_state(state, require_unit=bool(self.unit)) or {}
            for key, identity in (("equipment_class", "robot_class"), ("equipment_family", "family_id"),
                                  ("equipment_type", "variant_id")):
                if projected[key] is not None:
                    if key not in state or expected[identity] != resolved[identity]:
                        return "device_selection"
                elif key in state and slots[key].source != "auto":
                    return "device_selection"
            if state.get("equipment_name") != resolved.get("unit_display_name"):
                return "device_lineage"
            if self.unit and not all(state.get(key) for key in
                                     ("equipment_class", "equipment_family", "equipment_type")):
                return "device_lineage"
            if payload:
                fields = builder.get_required(self.task, mode, state)
                field = next((f for f in fields if f["key"] == "payload"), None)
                if not field or payload_editor.evaluate((), payload, field, catalog) != payload:
                    return "device_payload"
        except RobotSelectionDataError:
            return "device_lineage"
        except payload_editor.InvalidEdit:
            return "device_payload"
        return None


def failure_reply(reason, original):
    guidance = {
        "device_payload": "携带工具未通过最终校验，请核对设备支持的工具。",
        "device_unavailable": "设备校验暂时不可用，请稍后重试。",
    }.get(reason, "设备信息未通过最终校验，请核对机器人编号和型号后重试。")
    unit = original.get("equipment_unit_id") or "未指定"
    tools = payload_editor.describe(original.get("payload"))
    return f"操作失败：{guidance}本轮未写入草稿。原机号：{unit}，原携带工具：{tools}。"
