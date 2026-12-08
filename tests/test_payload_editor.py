"""Payload editor lifecycle regressions from the real user journey."""
import copy

import pytest

from src.dialogue_manager import DialogueManager
from src.knowledge_retriever import KnowledgeBase
from src.slots.slot_store import Slot
from src.session.ui_state_builder import build_frontend_ui_state
from tests.interaction_plan_support import ScriptedLLM, make_plan, extraction_result, slot_candidate


@pytest.fixture
def editor_dm():
    llm = ScriptedLLM(default_reply="参数已接收。")
    dm = DialogueManager(llm=llm, kb=KnowledgeBase())
    dm.slot_store.init_task_slots(dm.builder.get_schema("pipeline_inspection", "normal"))
    for key, value in {"task_type_key": "pipeline_inspection", "task_type": "管缆巡检", "equipment_type": "观察级深海机器人 75HP", "water_depth": 400, "payload": ["多波束声呐系统"]}.items():
        dm.slot_store.slots[key] = Slot(key, value=value, status="valid", value_type="list" if key == "payload" else "number" if key == "water_depth" else "string")
    dm._rebuild_cache()
    return dm, llm


def test_open_cancel_and_refresh_keep_committed_payload(editor_dm):
    dm, _ = editor_dm
    before = copy.deepcopy(dm.slot_store.export_snapshot())
    dm.phase = "confirming"
    dm.process("修改载荷")
    first = build_frontend_ui_state(dm)
    assert first["editing_slot"] == "payload"
    assert [s["key"] for s in first["slots"] if s["status"] != "valid"][:3] != ["payload"]
    assert dm.slot_store.export_snapshot() == before
    assert build_frontend_ui_state(dm)["editing_slot"] == "payload", "refresh should reopen the editor from committed values"
    reply = dm.process("取消载荷修改")
    assert "取消" in reply
    assert dm.slot_store.export_snapshot() == before
    assert dm.phase == "confirming"
    assert build_frontend_ui_state(dm)["editing_slot"] is None


def test_open_editor_keeps_constraint_blockers(editor_dm):
    dm, _ = editor_dm
    dm.phase = "blocked_hard"
    dm._blocking_violations = [object()]
    blockers = list(dm._blocking_violations)
    dm.process("修改载荷")
    assert dm.phase == "blocked_hard"
    assert dm._blocking_violations == blockers
    assert dm.slot_store.slots["payload"].value == ["多波束声呐系统"]


def queue_payload(llm, value):
    llm.queue_plan(make_plan("WRITE"))
    llm.queue_extraction(extraction_result(slot_candidate("payload", value)))


@pytest.mark.parametrize("patch_v2,norm_v2", [(False, False), (True, False), (True, True)])
def test_confirm_editor_replaces_list_and_closes_only_after_commit(editor_dm, monkeypatch, patch_v2, norm_v2):
    monkeypatch.setattr("src.dialogue_manager.is_task_patch_v2_enabled", lambda: patch_v2)
    monkeypatch.setattr("src.dialogue_manager.is_normalization_contract_v2_enabled", lambda: norm_v2)
    dm, llm = editor_dm
    dm.process("修改载荷")
    queue_payload(llm, ["机械扫描声呐"])
    dm.process("确认选择携带工具：机械扫描声呐")
    assert dm.slot_store.slots["payload"].value == ["机械扫描声呐"]
    assert dm.slot_store.slots["payload"].status == "valid"
    assert build_frontend_ui_state(dm)["editing_slot"] is None


def test_failed_selection_keeps_original_value_and_editor(editor_dm):
    dm, llm = editor_dm
    dm.process("修改载荷")
    queue_payload(llm, ["不存在的水下设备"])
    dm.process("确认选择携带工具：不存在的水下设备")
    assert dm.slot_store.slots["payload"].value == ["多波束声呐系统"]
    assert dm.slot_store.slots["payload"].status == "valid"
    assert build_frontend_ui_state(dm)["editing_slot"] == "payload"


OBS75_DEFAULTS = ["单目水下成像系统", "云台摄像机", "前视声呐系统"]


@pytest.mark.parametrize("prefix", ["确认选择载荷：", "Confirm Payload: "])
def test_first_payload_card_confirms_the_three_installed_devices(editor_dm, prefix):
    dm, llm = editor_dm
    dm.slot_store.slots["payload"] = Slot("payload", status="missing", value_type="list")
    dm.slot_store.slots["equipment_type"].source = "auto"
    dm.slot_store.slots["equipment_unit_id"] = Slot("equipment_unit_id", value="OBSROV-75-001", source="auto", status="valid")
    dm._rebuild_cache()
    command = prefix + "、".join(OBS75_DEFAULTS)
    dm.process(command)

    payload = dm.slot_store.slots["payload"]
    assert (payload.status, payload.value, payload.validation_error) == ("valid", OBS75_DEFAULTS, None)
    assert (payload.source, payload.raw_value) == ("user_input", command)
    assert dm.task_state["equipment_unit_id"] == "OBSROV-75-001"
    assert not llm.classify_calls and not llm.extract_calls


def test_editing_an_invalid_loadout_replaces_it_and_clears_the_error(editor_dm):
    dm, _ = editor_dm
    dm.slot_store.slots["payload"] = Slot(
        "payload", status="invalid", candidate_value=OBS75_DEFAULTS, value_type="list",
        validation_error="Value could not be normalized",
    )
    dm._rebuild_cache()
    dm.process("修改载荷")
    selected = ["双目水下成像系统", "云台摄像机", "前视声呐系统", "侧扫声呐系统"]
    dm.process("确认选择携带工具：" + "、".join(selected))
    assert dm.task_state["payload"] == selected
    assert dm.slot_store.slots["payload"].validation_error is None
    assert build_frontend_ui_state(dm)["editing_slot"] is None


@pytest.mark.parametrize("invalid", ["多功能液压机械臂", "深度计", "未知设备"])
def test_configuration_with_a_stale_or_unlisted_item_is_rejected_atomically(editor_dm, invalid):
    dm, _ = editor_dm
    dm.process("修改载荷")
    dm.process("确认选择载荷：" + "、".join([*OBS75_DEFAULTS, invalid]))
    assert dm.slot_store.slots["payload"].value == ["多波束声呐系统"]
    assert invalid in dm.slot_store.slots["payload"].validation_error
    assert dm.editing_slot == "payload"


@pytest.mark.parametrize("patch_v2,norm_v2", [(False, False), (True, False), (True, True)])
def test_add_and_remove_optional_tool_after_card_confirmation(editor_dm, monkeypatch, patch_v2, norm_v2):
    monkeypatch.setattr("src.dialogue_manager.is_task_patch_v2_enabled", lambda: patch_v2)
    monkeypatch.setattr("src.dialogue_manager.is_normalization_contract_v2_enabled", lambda: norm_v2)
    dm, llm = editor_dm
    dm.process("确认选择载荷：" + "、".join(OBS75_DEFAULTS))
    for command, expected in [
        ("在载荷中添加激光标尺。", [*OBS75_DEFAULTS, "激光标尺"]),
        ("移除激光标尺。", OBS75_DEFAULTS),
    ]:
        llm.queue_plan(make_plan("WRITE"))
        dm.process(command)
        assert dm.slot_store.slots["payload"].status == "valid"
        assert dm.task_state["payload"] == expected


def test_typed_edits_to_an_installed_loadout_keep_its_automatically_selected_robot():
    task = "pipeline_burial"
    kb = KnowledgeBase()
    unit_id = "TOWED-1500-001"
    robot = kb.resolve_robot_unit(unit_id, task)["robot"]
    llm = ScriptedLLM(default_plan=make_plan("WRITE"))
    dm = DialogueManager(llm, kb)
    dm.slot_store.init_task_slots(dm.builder.get_schema(task))
    for key, value, source in [
        ("task_type_key", task, "user_input"),
        ("task_type", "管缆埋设", "user_input"),
        ("equipment_family", robot["family_full_name"], "user_input"),
        ("equipment_type", robot["full_name"], "auto"),
        ("equipment_unit_id", unit_id, "auto"),
    ]:
        dm.slot_store.slots[key] = Slot(key, value=value, status="valid", source=source)
    dm._rebuild_cache()
    installed = robot["onboard_payload_groups"]["Operation_tool"]
    dm.process("确认选择载荷：" + "、".join(installed))
    dm.process("在载荷中添加机械切割开沟模块。")
    assert dm.task_state["payload"] == [*installed, "机械切割开沟模块"]
    assert dm.task_state["equipment_type"] == robot["full_name"]
    assert dm.task_state["equipment_unit_id"] == unit_id


def test_plain_removal_cannot_drop_a_mounted_camera(editor_dm):
    dm, llm = editor_dm
    dm.process("确认选择载荷：" + "、".join(OBS75_DEFAULTS))
    llm.queue_plan(make_plan("WRITE"))
    dm.process("移除云台摄像机。")
    slot = dm.slot_store.slots["payload"]
    assert (slot.status, slot.value) == ("valid", OBS75_DEFAULTS)
    assert "云台摄像机" in slot.validation_error


def test_reset_and_history_restore_close_editor(editor_dm):
    dm, _ = editor_dm
    snapshot = dm.export_snapshot()
    dm.process("修改载荷")
    dm.load_snapshot(snapshot)
    assert build_frontend_ui_state(dm)["editing_slot"] is None
    dm.process("修改载荷")
    dm.reset()
    assert build_frontend_ui_state(dm)["editing_slot"] is None


def test_task_change_closes_editor(editor_dm):
    dm, llm = editor_dm
    dm.process("修改载荷")
    llm.queue_plan(make_plan("WRITE"))
    for _ in range(2):
        llm.queue_extraction(extraction_result(slot_candidate("task_type_key", "pipeline_burial")))
    dm.process("任务调整为管缆埋设")
    assert dm.task_state["task_type_key"] == "pipeline_burial"
    assert build_frontend_ui_state(dm)["editing_slot"] is None


def test_transaction_rollback_restores_open_editor(editor_dm, monkeypatch):
    from src.exceptions import TaskPersistenceError
    dm, _ = editor_dm
    dm.process("修改载荷")
    before = copy.deepcopy(dm.slot_store.slots["payload"].value)
    def fail_after_editing(*args, **kwargs):
        dm.editing_slot = None
        raise TaskPersistenceError("simulated request failure")
    monkeypatch.setattr(dm, "_process_internal", fail_after_editing)
    with pytest.raises(TaskPersistenceError):
        dm.process("确认选择携带工具：机械扫描声呐")
    assert dm.slot_store.slots["payload"].value == before
    assert build_frontend_ui_state(dm)["editing_slot"] == "payload"
