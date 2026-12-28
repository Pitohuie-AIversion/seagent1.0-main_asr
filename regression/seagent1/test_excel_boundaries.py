"""Negative and positive controls at the HTTP, publication and observation boundaries."""
from copy import deepcopy
from datetime import datetime, timedelta
import json
from pathlib import Path

import pytest
import yaml

from regression.seagent1.safety_cases import TASKS
from regression.seagent1.safety_preflight import baseline
from src.history_manager import save_conversation
from src.knowledge_query_service import telemetry_issue
from src.knowledge_retriever import KnowledgeBase
from src.simulated_time import evaluate_at
from src.telemetry_observations import merge_observation
from src.validator import TaskValidator
from tests.test_relative_start_window import assert_window
from tests.test_trial_intent_decisions import manager, restored
from tests.test_workspace_continuity import publishing, workspace  # noqa: F401

NOW = datetime.fromisoformat("2028-02-28T23:45:00+08:00")
NORMAL = yaml.safe_load(Path(__file__).with_name("cases.yaml").read_text())["normal_telemetry"]
SCHEMA = yaml.safe_load((Path(__file__).resolve().parents[2] / "config/task_schemas.yaml").read_text())
REQUIRED = [f["key"] for f in SCHEMA["task_templates"]["pipeline_inspection"]["output_schema"]["normal"]
            if f["type"] not in ("fixed", "auto")]


@pytest.mark.parametrize("key", REQUIRED)
def test_x04_x09_incomplete_even_with_old_confirmation(publishing, workspace, key, tmp_path):
    client, confirm = publishing
    _, dm = workspace
    assert confirm["publication_token"]
    dm.slot_store.slots.pop(key)
    dm.slot_store.version += 1
    dm._rebuild_cache(commit_derived=False)
    assert key not in dm.task_state
    state = client.get("/api/session/state?session_id=current").get_json()
    assert not state["ui_state"]["actions"]["can_publish"] and not state.get("publication_token")
    for payload in (confirm, dict(confirm, client_turn_id="c" * 32, publication_token="")):
        response = client.post("/api/chat", json=payload)
        assert response.status_code in (200, 400, 409)
        assert not response.json.get("newly_archived") and not response.json.get("ros2_control")
        assert dm.phase != "done" and not dm.final_result
        assert not list(tmp_path.rglob("task_intent_*.json"))


@pytest.fixture(scope="module")
def kb():
    return KnowledgeBase()


@pytest.mark.parametrize("day,following", [
    ("2028-02-28", "2028-02-29"), ("2028-02-29", "2028-03-01"),
    ("2027-02-28", "2027-03-01"), ("2026-12-31", "2027-01-01"),
])
def test_x09_x11_carry_and_inverse_shift_after_restore(kb, day, following):
    with evaluate_at(datetime.fromisoformat(day + "T23:45:00+08:00")):
        dm = manager(kb)
        dm.process("创建管缆巡检任务")
        for message, start, end in [
            ("半小时后开始，持续两小时", "00:15", "02:15"),
            ("整体推迟5分钟。", "00:20", "02:20"), ("整体提前5分钟。", "00:15", "02:15"),
        ]:
            dm = restored(dm)
            reply = dm.process(message)
            want = tuple(f"{following}T{x}:00" for x in (start, end))
            assert_window(dm, want)
            if message.startswith("半小时后"):
                date = datetime.fromisoformat(following)
                assert f"{date.year}年{date.month}月{date.day}日 {start}" in reply and f"{end} 收工" in reply
            else:
                assert all(x in reply for x in want), reply


@pytest.mark.parametrize("spec", TASKS)
@pytest.mark.parametrize("field,value,rule", [
    ("water_current_velocity", 1.21, "C017"), ("overall_status", "offline", "C020"),
    ("overall_status", "busy", "C020"),
])
def test_x08_x13_collection_preview_publication_and_due_time(spec, field, value, rule, tmp_path, kb, monkeypatch):
    monkeypatch.setattr(kb.state_info, "state_file", tmp_path / "state.yaml")
    validator = TaskValidator(kb)
    with evaluate_at(NOW):
        kb.state_info.set_status(spec[1], NORMAL.copy())
        task = baseline(kb, *spec, NOW)
        assert validator.validate_task(task, purpose="publish", require_complete=True).overall_status == "valid"
        kb.state_info.set_status(spec[1], {field: value})
        for seconds in (3599, 3600, 3601):
            task["start_time"] = (NOW + timedelta(seconds=seconds)).isoformat()
            assert rule not in {v.constraint_id for v in validator.validate_task(task).violations}
            for purpose in ("preview", "publish", "runtime_execution"):
                result = validator.validate_task(task, purpose=purpose, require_complete=purpose != "preview")
                if seconds <= 3600 or purpose == "runtime_execution":
                    assert rule in {v.constraint_id for v in result.violations if v.severity == "hard"}, result
                else:
                    assert result.overall_status == "pending_runtime_validation"
                    assert result.checks[rule] == "deferred"


@pytest.mark.parametrize("environment", [True, False])
@pytest.mark.parametrize("age,receipt,valid", [
    (1799, 0, True), (1800, 0, True), (1801, 0, False), (1, 2, False),
    (1, -1, False), (-1, 0, False), (1, "invalid", False), (1, "broken_group", False),
])
def test_x08_x10_read_and_admission_agree_on_time(kb, environment, age, receipt, valid):
    field = "water_current_velocity" if environment else "is_online"
    def stamp(seconds):
        return (NOW - timedelta(seconds=seconds)).isoformat()

    sample = dict(observed_at=stamp(age), received_at=stamp(receipt) if type(receipt) is int else receipt,
                  quality="good", source="sensor")
    state = {field: 0.5 if environment else True, "_observations": {field: sample}, "updated_at": stamp(0)}
    if receipt == "broken_group":
        state["_observations"] = []
    with evaluate_at(NOW):
        assert (not telemetry_issue(kb, state, "在线吗", environment)) == valid


def test_x10_out_of_order_conflict_and_retry_are_atomic():
    meta = dict(source="sensor", group="environment", observed_at=NOW.isoformat())
    initial = merge_observation({}, {"current_velocity": 0.3, "turbidity": 2}, meta, NOW)
    before = deepcopy(initial)
    later = NOW + timedelta(minutes=5)
    assert merge_observation(initial, {"turbidity": 2}, meta, later) is None
    for offset in (0, -1, 301):
        bad = dict(meta, observed_at=(NOW + timedelta(seconds=offset)).isoformat())
        with pytest.raises(ValueError):
            merge_observation(initial, {"confidence": 0.8, "turbidity": 3}, bad, later)
    changed = merge_observation(initial, {"turbidity": 4}, dict(meta, observed_at=later.isoformat()), later)
    assert initial == before and changed["water_turbidity"] == 4
    assert changed["_observations"]["water_current_velocity"] == initial["_observations"]["water_current_velocity"]


@pytest.mark.parametrize("damage", ["binary", "date", "type", "link", "hidden", "unrelated", "messages", "truncated"])
def test_x15_single_damaged_file_does_not_break_list_preview_or_load(workspace, tmp_path, monkeypatch, damage):
    monkeypatch.setenv("SEAGENT_HISTORY_DIR", str(tmp_path))
    client, dm = workspace
    before = dm.export_snapshot()
    good = save_conversation("past", [{"role": "user", "content": "昨天的任务"}], {}, {}, "normal", "collecting")
    name = ".hidden.json" if damage == "hidden" else "bad.json"
    path = tmp_path / name
    record = json.loads((tmp_path / good).read_text())
    if damage == "link":
        path.symlink_to(tmp_path / good)
    elif damage in ("binary", "truncated"):
        path.write_bytes(b"\xff" if damage == "binary" else b"{")
    else:
        if damage in ("date", "type"):
            record["saved_at"] = "not a date" if damage == "date" else 12
        elif damage == "unrelated":
            record = {"result": "unrelated"}
        elif damage == "messages":
            record["conversation_history"] = [None]
        path.write_text(json.dumps(record))
    listing = client.get("/api/history/list")
    assert listing.status_code == 200 and [x["id"] for x in listing.json["data"]] == [good]
    assert client.get("/api/history/preview", query_string={"history_id": good}).json["conversation_history"][0]["content"] == "昨天的任务"
    assert client.get("/api/history/preview", query_string={"history_id": name}).status_code == 400
    assert client.post("/api/history/load", json={"session_id": "current", "history_id": name}).status_code == 400
    assert dm.export_snapshot() == before and path.exists()


@pytest.mark.parametrize("task_key,mode", [
    (key, mode) for key in SCHEMA["task_templates"] for mode in ("normal", "emergency")
])
def test_x04_each_template_and_mode_uses_current_slot_status(kb, task_key, mode):
    from src.publication_review import missing_required, publication_token
    from src.slot_store import Slot

    dm = manager(kb)
    dm.task_state["task_type_key"] = task_key
    dm.phase, dm.mode = "confirming", mode
    fields = [f for f in SCHEMA["task_templates"][task_key]["output_schema"][mode]
              if f["type"] not in ("auto", "fixed")]
    assert fields
    # This checks presence only. Content validation has separate real-task controls.
    for field in fields:
        key = field["key"]
        dm.slot_store.slots[key] = Slot(key, "present", status="valid")
    assert not missing_required(dm)
    for field in fields:
        key = field["key"]
        slot = dm.slot_store.slots[key]
        for status, value in (("missing", None), ("invalid", "old"), ("candidate", "proposed"),
                              ("unresolved", "old"), ("conflict", "old"), ("valid", None),
                              ("valid", "  "), ("valid", []), ("valid", {})):
            slot.status, slot.value = status, value
            assert [x["key"] for x in missing_required(dm)] == [key], (key, status, value)
            assert publication_token(dm, "test") is None
        slot.status, slot.value = "valid", "present"
