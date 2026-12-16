"""Regression coverage for task collection without a support vessel selection."""

from datetime import datetime, timedelta
import json
from pathlib import Path
import shutil
from uuid import uuid4

import pytest
import yaml

from src.dialogue_manager import DialogueManager
from src.knowledge_retriever import KnowledgeBase
from src.result_paths import get_task_dir
from src.simulated_time import evaluate_at
from src.slot_store import Slot
from src.task_intent_builder import load_published_intent
from src.ui_state_builder import build_frontend_ui_state
from tests.interaction_plan_support import ScriptedLLM, extraction_result, make_plan, slot_candidate


ROOT = Path(__file__).resolve().parents[2]
DATA = yaml.safe_load(Path(__file__).with_name("cases.yaml").read_text(encoding="utf-8"))
NOW = datetime.fromisoformat(DATA["clock"])


@pytest.fixture
def knowledge_base(tmp_path, monkeypatch):
    monkeypatch.setenv("SEAGENT_RESULT_DIR", str(tmp_path))
    monkeypatch.setenv("SEAGENT_TASK_DIR", str(tmp_path / "task"))
    kb = KnowledgeBase()
    kb.state_info.state_file = tmp_path / "state.yaml"
    shutil.copyfile(ROOT / "config/state.yaml", kb.state_info.state_file)
    with evaluate_at(NOW):
        kb.state_info.set_status("OBSROV-75-001", DATA["normal_telemetry"])
    return kb


def seed_inspection(manager, **values):
    manager.slot_store.init_task_slots(manager.builder.get_schema("pipeline_inspection", "normal"))
    slots = manager.slot_store.clone_slots()
    for key, value in {"task_type_key": "pipeline_inspection", "task_type": "管缆巡检", **values}.items():
        slots[key].value = value
        slots[key].status = "valid"
    manager.slot_store.commit_transaction(slots, [])
    manager._rebuild_cache()


def complete_inspection(manager):
    seed_inspection(
        manager, **DATA["fixtures"]["inspection"]["task"],
        equipment_type="观察级深海机器人 75HP", equipment_unit_id="OBSROV-75-001",
        start_time=(NOW + timedelta(minutes=2)).isoformat(), end_time=(NOW + timedelta(hours=2)).isoformat(),
        internal_id=str(uuid4()), task_id=f"PI-{NOW:%Y%m%d}-001", intent_id=f"TI{NOW:%Y%m%d}01",
    )


@pytest.mark.parametrize("task_type", ["pipeline_inspection", "pipeline_burial", "tree_valve_operation"])
@pytest.mark.parametrize("mode", ["normal", "emergency"])
def test_support_vessel_is_outside_task_schema(knowledge_base, task_type, mode):
    manager = DialogueManager(None, knowledge_base)
    assert all(field["key"] != "support_vessel" for field in manager.builder.get_required(task_type, mode))
    built, missing = manager.builder.build({"support_vessel": "海洋石油681"}, task_type, mode)
    assert "support_vessel" not in built
    assert all(field["key"] != "support_vessel" for field in missing)
    manager.mode = mode
    manager.task_state["task_type_key"] = task_type
    slots = {slot["key"] for slot in build_frontend_ui_state(manager)["slots"]}
    assert "water_depth" in slots
    assert "support_vessel" not in slots


def test_vessel_candidate_does_not_interrupt_other_task_fields(knowledge_base):
    llm = ScriptedLLM(
        plans=[make_plan("WRITE")],
        extractions=[extraction_result(
            slot_candidate("support_vessel", "海洋石油708", raw_value="708号船"),
            slot_candidate("water_depth", 300),
        )],
    )
    manager = DialogueManager(llm, knowledge_base)
    with evaluate_at(NOW):
        seed_inspection(manager)
        reply = manager.process("本次水深300米，支持船是708号船。")

    status = manager.get_status()
    assert status["filled"]["water_depth"]["value"] == 300
    assert "support_vessel" not in manager.slot_store.slots
    assert "支持船编号" not in reply
    assert "C007" not in reply
    assert all(field["key"] != "support_vessel" for field in status["missing"])
    assert not manager._user_cancelled("取消支持船")
    assert not manager._user_cancelled("取消母船")


@pytest.mark.parametrize("message", [
    "取消当前任务的支持船编号", "删除这个草稿里的母船信息。",
    "Cancel the task's support vessel ID.", "Remove the support vessel number from this draft.",
])
def test_removing_vessel_information_preserves_task_draft(knowledge_base, message):
    llm = ScriptedLLM(plans=[make_plan("CONTROL", emergency_action="cancel")])
    manager = DialogueManager(llm, knowledge_base)
    with evaluate_at(NOW):
        seed_inspection(manager, water_depth=300)
        manager.process(message)

    assert manager.phase == "collecting"
    assert manager.task_state["water_depth"] == 300
    assert manager.control_state == "idle"
    assert llm.classify_calls == []


def test_explicit_task_cancellation_can_still_mention_vessel(knowledge_base):
    llm = ScriptedLLM(plans=[make_plan("CONTROL", emergency_action="cancel")])
    manager = DialogueManager(llm, knowledge_base)
    with evaluate_at(NOW):
        seed_inspection(manager, water_depth=300)
        manager.process("取消当前任务，母船调度有变。")

    assert manager.phase == "rejected"
    assert manager.task_state == {}


@pytest.mark.parametrize(("english", "model_reply", "depth_label"), [
    (False, "已记录支持船701，请确认船号。", "水深"),
    (True, "Successfully recorded:\n*   **Support Vessel**: HYSY681", "Recorded: Water depth"),
])
def test_task_reply_only_confirms_committed_fields(knowledge_base, english, model_reply, depth_label):
    manager = DialogueManager(None, knowledge_base)
    manager._reply_in_english = english
    reply = manager._ground_write_reply(
        model_reply, accepted_updates={"water_depth": 300},
        unresolved_inputs=["请提供母船编号"], missing_fields=[{"key": "start_time", "label": "开始时间"}],
    )
    assert depth_label in reply
    assert "300" in reply
    assert "HYSY681" not in reply and "701" not in reply
    assert "support vessel" not in reply.casefold()
    assert "船" not in reply


def test_mothership_support_warning_is_distinct_from_vessel_number():
    warning = "母船支援偏弱，请核对作业条件。"
    from types import SimpleNamespace
    manager = SimpleNamespace(phase="blocked_soft")
    reply = DialogueManager._ground_write_reply("", accepted_updates={"water_depth": 300}, unresolved_inputs=[])
    reply = DialogueManager._ensure_constraint_details(manager, reply, {
        "type": "soft", "violations": [SimpleNamespace(severity="soft", message=warning)],
    })
    assert warning in reply


@pytest.mark.parametrize("snapshot_kind", ["flat", "slots"])
@pytest.mark.parametrize("current_hard_block", [False, True])
def test_legacy_draft_drops_vessel_and_rechecks_old_block(knowledge_base, snapshot_kind, current_hard_block):
    original = DialogueManager(None, knowledge_base)
    with evaluate_at(NOW):
        complete_inspection(original)
        slots, unresolved, version = original.slot_store.snapshot()
        slots["support_vessel"] = Slot("support_vessel", "海洋石油708", "string", status="valid")
        if current_hard_block:
            slots["water_depth"].value = 900
        original.slot_store.commit_transaction(slots, unresolved, expected_version=version)
        original._rebuild_cache()
        original.phase = "blocked_hard"
        snapshot = original.export_snapshot()
        if snapshot_kind == "flat":
            snapshot.pop("slot_store")
        restored = DialogueManager(None, knowledge_base)
        restored.load_snapshot(snapshot)

    assert "support_vessel" not in restored.slot_store.slots
    assert "support_vessel" not in restored.get_status()["filled"]
    assert restored.task_state["equipment_unit_id"] == "OBSROV-75-001"
    assert restored.phase == ("blocked_hard" if current_hard_block else "confirming")
    hard = {item.constraint_id for item in restored._blocking_violations if item.severity == "hard"}
    assert hard == ({"C004"} if current_hard_block else set())


def test_no_vessel_needed_to_publish_and_legacy_archive_still_loads(knowledge_base):
    manager = DialogueManager(ScriptedLLM(), knowledge_base)
    with evaluate_at(NOW):
        complete_inspection(manager)
        manager.refresh_external_state_constraints()
        assert manager.phase == "confirming"
        assert manager.get_status()["missing"] == []
        reply = manager.process("确认发布")

    assert manager.phase == "done", reply
    intent = manager.get_final_result()
    assert load_published_intent(intent["intent_id"], knowledge_base.task_schemas) == intent
    assert intent["equipment"]["support_vessel"] == {"name": None, "latitude": None, "longitude": None}

    legacy = {**intent, "intent_id": "TI2026083199", "equipment": {
        **intent["equipment"], "support_vessel": {"name": "海洋石油681", "latitude": None, "longitude": None},
    }}
    legacy_path = get_task_dir() / f"task_intent_{legacy['intent_id']}.json"
    legacy_path.write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")
    before = legacy_path.read_bytes()
    assert load_published_intent(legacy["intent_id"], knowledge_base.task_schemas) == legacy
    assert legacy_path.read_bytes() == before
