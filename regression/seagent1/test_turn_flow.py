"""R06. Fixed-clock replay of the batch 4 write/read boundary (e5498c5)."""
from copy import deepcopy
import json
from pathlib import Path
from uuid import UUID

import pytest

from regression.seagent1.batch0_baseline import NOW, seed
from regression.seagent1.payload_conflict_cases import load_cases, restore_conflict
from src.knowledge_retriever import KnowledgeBase
from src.simulated_time import evaluate_at
from src.ui_state_builder import build_frontend_ui_state
from tests.interaction_plan_support import extraction_result, make_plan, slot_candidate
from tests.test_trial_intent_decisions import manager

BASE = Path(__file__).with_name("fixtures") / "turn_flow_e5498c5.json"
CASES = {
    "read": "凤凰座的最大作业水深是多少？",
    "hold": "水深改为350米，设备待定，水深不要改。",
    "review": "水深改为350米，或者400米，工具待定。",
    "menu": "推荐一台机器人，5分钟后开始，持续2小时，水深改为300米，暂不选机。",
    "route": "起点(17.60,111.00)，终点(17.70,111.10)，机号待定。",
    "conflict": "取消载荷修改",
    "control": "紧急停止当前任务",
}


@pytest.fixture(scope="module")
def kb():
    return KnowledgeBase()


def replay(case, kb):
    if case == "conflict":
        example = load_cases()[0]
        dm = manager(kb, results=[extraction_result(slot_candidate("task_type", "管缆巡检"))])
        dm.process(example["setup"])
        restore_conflict(dm, example)
    else:
        dm = seed(kb, "T02" if case == "menu" else case)
    if case == "control":
        dm.llm.default_plan = make_plan("CONTROL", emergency_action="stop")
    elif case in {"hold", "review", "menu", "route"}:
        dm.llm.default_plan = dict(make_plan("WRITE"), request_scope="mixed", write_segments=[1])
        dm.llm.default_extraction = extraction_result(slot_candidate("water_depth", 350, raw_value="350米"))
    before = deepcopy(dm.task_state)
    original_id = before["internal_id"]
    assert UUID(original_id).version == 4
    version = dm.slot_store.version
    start = len(dm.conversation_history)
    reply = dm.process(CASES[case], request_id=case)
    assert not dm.final_result
    assert dm.task_state["internal_id"] == original_id
    assert dm.conversation_history[-1]["content"] == reply
    if dm.last_turn_result:
        assert dm.last_turn_result["request_id"] == case
        assert dm.last_turn_result["reply"] == reply
    ui = build_frontend_ui_state(dm)
    copy = manager(kb)
    copy.load_snapshot(json.loads(json.dumps(dm.export_snapshot())), resume_draft=True)
    assert copy.task_state == dm.task_state, (case, copy.task_state, dm.task_state)
    assert copy.conversation_history == dm.conversation_history
    assert copy.slot_store.unresolved == dm.slot_store.unresolved
    history = deepcopy(dm.conversation_history[start:])
    if case in {"route", "conflict"}:
        assert history[-1].pop("option_prompt") == {
            "session": dm.session_id, "draft": original_id, "version": dm.slot_store.version,
            "field": "start_time", "fields": ["start_time", "end_time"],
        }
    return {
        "delta": {k: dm.task_state.get(k) for k in before.keys() | dm.task_state.keys()
                  if before.get(k) != dm.task_state.get(k)},
        "version_delta": dm.slot_store.version - version,
        "restore_version_delta": copy.slot_store.version - dm.slot_store.version,
        "restore_phase": copy.phase, "restore_actions": build_frontend_ui_state(copy)["actions"],
        "phase": dm.phase, "mode": dm.mode, "dialogue": dm.dialogue_mode,
        "pending": dm.slot_store.unresolved, "review": dm.pending_fields,
        "actions": ui["actions"], "receipt": dm.last_turn_result,
        "control": dm.turn_control_request, "history": history,
    }


@pytest.mark.parametrize("case", CASES)
def test_batch4_replay(case, kb, monkeypatch, tmp_path):
    monkeypatch.setenv("SEAGENT_RESULT_DIR", str(tmp_path))
    with evaluate_at(NOW):
        result = replay(case, kb)
    expected = json.loads(BASE.read_text(encoding="utf-8"))[case]
    # The original oracle remains frozen. Only these four user-facing prompts
    # changed in the guided intake rollout; compare the entire remainder.
    old_time = "\n仍需补充：任务开始时间、任务结束时间、管缆类型。"
    new_time = "\n准备什么时候开始，预计做多久？"
    prompt_changes = {
        "review": (old_time, ""),
        "menu": ("\n仍需补充：管缆类型、起始点经纬度、结束点经纬度。", ""),
        "route": (old_time, new_time), "conflict": (old_time, new_time),
    }
    if case in prompt_changes:
        old, new = prompt_changes[case]
        reply = expected["history"][-1]["content"]
        assert reply.count(old) == 1 and expected["receipt"]["reply"] == reply
        expected["receipt"]["reply"] = expected["history"][-1]["content"] = reply.replace(old, new)
    if case == "menu":
        start, end = "2026-12-23T14:05:00", "2026-12-23T16:05:00"
        zh = f"从 {start} 开始，按作业时长 120 分钟推算出结束时间 {end}。"
        expected["receipt"]["field_basis"] = {"end_time": {
            "kind": "duration", "previous": "2026-12-23T18:00:00", "value": end,
            "inputs": {"start_time": start}, "duration_seconds": 7200, "zh": zh,
            "en": f"Starting at {start}, a duration of 120 minutes gives an end of {end}.",
        }}
        old_window = ("✅ 已记录：开始时间已从2026-12-23T17:00:00改为2026-12-23T14:05:00。\n"
                      "✅ 已记录：结束时间已从2026-12-23T18:00:00改为2026-12-23T16:05:00。")
        new_window = ("原定2026年12月23日 17:00开始、2026年12月23日 18:00结束。"
                      "现在调整为2026年12月23日 14:05 开工，预计16:05 收工，共 2 小时。")
        assert expected["receipt"]["reply"].count(old_window) == 1
        reply = expected["receipt"]["reply"].replace(old_window, new_window)
        expected["receipt"]["reply"] = expected["history"][-1]["content"] = reply
    assert json.loads(json.dumps(result)) == expected
    assert not list(tmp_path.rglob("task_intent_*.json"))


def test_rejected_commit_cannot_publish_candidate_or_advice(kb, monkeypatch, tmp_path):
    from src.slot_store import SlotVersionConflict

    monkeypatch.setenv("SEAGENT_RESULT_DIR", str(tmp_path))
    with evaluate_at(NOW):
        dm = seed(kb, "T02")
        dm.llm.default_plan = make_plan("WRITE")
        dm.llm.default_extraction = extraction_result(slot_candidate("water_depth", 350, raw_value="350米"))
        store = dm.slot_store
        commit = store.commit_transaction
        attempts = []
        before = deepcopy((dm.task_state, dm.phase, dm.mode, dm._soft_whitelist,
                           dm._pending_rov_candidates, dm.conversation_history, store.version))

        def stale(slots, unresolved, *, request_id, expected_version):
            attempts.append((request_id, expected_version, slots["water_depth"].value))
            commit(slots, unresolved, request_id=request_id, expected_version=expected_version - 1)

        monkeypatch.setattr(store, "commit_transaction", stale)
        monkeypatch.setattr(dm, "_append_draft_advice", lambda *a, **kw: pytest.fail("advice before commit"))
        with pytest.raises(SlotVersionConflict):
            dm.process("水深改为350米，再推荐一台机器人。", request_id="stale")
        assert attempts == [("stale", before[-1], 350)]
        assert dm.last_turn_result is None
        assert before == (dm.task_state, dm.phase, dm.mode, dm._soft_whitelist,
                          dm._pending_rov_candidates, dm.conversation_history, store.version)
        assert store.get_task_state()["water_depth"] == 260
        assert not list(tmp_path.rglob("task_intent_*.json"))


@pytest.mark.parametrize("legacy", [False, True], ids=["current", "legacy-variant-id"])
def test_deferred_unit_survives_edits_mode_changes_and_restore(kb, legacy, tmp_path, monkeypatch):
    monkeypatch.setenv("SEAGENT_RESULT_DIR", str(tmp_path))
    model_name = "通用工作级深海机器人 250HP"
    dm = manager(kb, results=[extraction_result(slot_candidate("task_type", "采油树控制面板插入"),
                                                slot_candidate("equipment_type", model_name))])
    dm.process("准备做采油树控制面板插入，指定通用工作级深海机器人250HP，机器人单机编号待定。")
    assert dm.task_state["equipment_type"] == model_name
    assert not dm.task_state.get("equipment_unit_id")
    snapshot = json.loads(json.dumps(dm.export_snapshot()))
    if legacy:
        variant = "general_work_class_rov_250hp"
        snapshot["slot_store"]["slots"]["equipment_type"].update(value=variant, raw_value=variant)
        snapshot["task_state"]["equipment_type"] = variant
    for text, mode in [("水深改成300米", "normal"), ("把这单改成紧急任务", "emergency"),
                       ("请把当前草稿从紧急模式切回普通模式，任务继续收集。", "normal")]:
        dm = manager(kb)
        dm.load_snapshot(snapshot, resume_draft=True)
        dm.llm.default_plan = make_plan("WRITE")
        dm.process(text)
        assert dm.mode == mode
        assert dm.task_state["water_depth"] == 300
        assert not dm.task_state.get("equipment_unit_id")
        assert not dm.turn_control_request and not dm.final_result
        fields = {s["key"]: s for s in build_frontend_ui_state(dm)["slots"]}
        assert fields["equipment_type"]["display_value"] == model_name
        snapshot = json.loads(json.dumps(dm.export_snapshot()))
    restored = manager(kb)
    restored.load_snapshot(snapshot, resume_draft=True)
    assert restored.task_state == dm.task_state and restored.slot_store.version == dm.slot_store.version
