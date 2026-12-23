"""The user's offset is a start, never a second proposal for the job duration."""
from datetime import datetime, timedelta

import pytest

from src.knowledge_retriever import KnowledgeBase
from src.simulated_time import evaluate_at
from src.time_decision import REVIEW, decide, review
from src.ui_state_builder import build_frontend_ui_state
from tests.interaction_plan_support import extraction_result, make_plan, slot_candidate
from tests.test_trial_intent_decisions import manager, restored
from tests.test_verified_draft import draft_client  # noqa: F401


NOW = datetime.fromisoformat("2026-12-23T14:00:00+08:00")
FIRST = dict(make_plan("WRITE"), request_scope="mixed", write_segments=[1])
REPORTED = "作业水深是500米 两小时后开始 持续五个小时"
OLD = ("2026-12-23T17:00:00", "2026-12-23T18:00:00")
KEYS = ("start_time", "end_time")


@pytest.fixture(scope="module")
def drafts():
    with evaluate_at(NOW):
        kb = KnowledgeBase()
        dm = manager(kb, results=[extraction_result(slot_candidate("task_type", "管缆巡检"))])
        dm.process("创建管缆巡检")
        old = restored(dm)
        old.process("开始时间2026年12月23日17点，结束时间2026年12月23日18点。")
        assert tuple(old.task_state[k] for k in KEYS) == OLD
        return dm, old


def assert_window(dm, want, blocked=False):
    assert tuple(dm.task_state.get(k) for k in KEYS) == want
    other = restored(dm)
    assert other.task_state == dm.task_state and other.slot_store.version == dm.slot_store.version
    assert bool(review(other.slot_store.unresolved)) == blocked
    ui = build_frontend_ui_state(other)
    slots = {s["key"]: s for s in ui["slots"]}
    for k, value in zip(KEYS, want):
        if blocked:
            assert slots[k]["status"] == "unresolved" and not ui["actions"]["can_publish"]
        elif value:
            assert slots[k]["status"] == "valid" and slots[k]["value"] == value
    assert not dm.final_result and not dm.turn_control_request


@pytest.mark.parametrize("plan", [make_plan("WRITE"), make_plan("READ"), FIRST])
@pytest.mark.parametrize("text", [REPORTED, "作业水深是500米，两小时后开始，持续五个小时。"])
def test_reported_window_and_followup(drafts, plan, text):
    dm = restored(drafts[0])
    dm.llm.default_plan = plan
    dm.llm.default_extraction = extraction_result(slot_candidate("water_depth", 500, raw_value="500米"))
    with evaluate_at(datetime.fromisoformat("2026-12-23T19:13:57+08:00")):
        before = dm.slot_store.version
        reply = dm.process(text)
        want = ("2026-12-23T21:13:57", "2026-12-24T02:13:57")
        assert_window(dm, want)
        assert dm.task_state["water_depth"] == 500 and dm.slot_store.version == before + 1
        assert dm.last_turn_result["committed"] == dict(zip(KEYS, want), water_depth=500)
        assert "请补充开始" not in reply and all(v in reply for v in want)
    dm = restored(dm)
    dm.llm.default_extraction = dict(extraction_result(slot_candidate("start_time", want[0], raw_value="两小时后开始")),
                                    time_relation=dict(has_duration=True, duration_seconds=7200,
                                                       raw_text="两小时后开始", confidence=0.99))
    with evaluate_at(datetime.fromisoformat("2026-12-23T19:14:20+08:00")):
        reply = dm.process("两小时后开始")
        assert_window(dm, ("2026-12-23T21:14:20", "2026-12-24T02:14:20"))
        assert "请补充开始" not in reply and "23:14:20" not in reply


@pytest.mark.parametrize("start", ["半小时后开始。", "30 分钟后开工", "再过半个小时开始作业"])
def test_pending_duration_is_consumed_once(drafts, start):
    with evaluate_at(NOW):
        dm = restored(drafts[0])
        dm.process("持续两小时")
        assert review(dm.slot_store.unresolved)["seconds"] == 7200
        dm = restored(dm)
        dm.process(start)
        assert_window(dm, ("2026-12-23T14:30:00", "2026-12-23T16:30:00"))
        dm.process("持续五分钟")
        assert_window(dm, ("2026-12-23T14:30:00", "2026-12-23T14:35:00"))
        empty = restored(drafts[0])
        empty.process(start)
        assert_window(empty, ("2026-12-23T14:30:00", None))


@pytest.mark.parametrize("text,want", [
    ("整体推迟5分钟。", ("17:05", "18:05")),
    ("持续5分钟。", ("17:00", "17:05")),
    ("5分钟后开始。", ("14:05", "15:05")),
    ("五分钟后开工，持续两个半小时。", ("14:05", "16:35")),
    ("5 分钟后开始，持续 2 小时。", ("14:05", "16:05")),
    ("持续五个小时，两小时后开始。", ("16:00", "21:00")),
    ("一小时三十分钟后开工，持续半小时", ("15:30", "16:00")),
    ("一个小时半后开工，持续一个小时半", ("15:30", "17:00")),
    ("开始时间改为半小时后，持续一小时", ("14:30", "15:30")),
])
def test_offset_is_not_shift_or_duration(drafts, text, want):
    with evaluate_at(NOW):
        dm = restored(drafts[1])
        dm.llm.default_plan = FIRST
        dm.process(text)
        assert_window(dm, tuple(f"2026-12-23T{x}:00" for x in want))


@pytest.mark.parametrize("text", ["5分钟后开始，持续2小时，16点30分结束。", "过一小会儿开始，持续2小时。",
                                  "5分钟后开始，时间还没定。", "5分钟后开始，整体再推迟两小时。",
                                  "5分钟后开始，或者十分钟后开工，持续两小时。"])
def test_incomplete_or_conflicting_window_never_uses_the_old_start(drafts, text):
    with evaluate_at(NOW):
        dm = restored(drafts[1])
        dm.llm.default_plan = dict(FIRST, write_segments=[1, 2])
        dm.llm.default_extraction = extraction_result(slot_candidate("start_time", "2026-12-23T14:05:00"))
        reply = dm.process(text)
        assert_window(dm, OLD, blocked=True)
        assert "已记录" not in reply and not dm.last_turn_result["committed"]


@pytest.mark.parametrize("text", ["5分钟后提醒我。", "如果5分钟后开始，持续两小时可以吗？",
                                  "不要5分钟后开始。", "5分钟后开始，先别改。", "举例：五分钟后开工，持续两小时。", "立即创建草稿"])
def test_non_operation_preserves_old_window(drafts, text):
    with evaluate_at(NOW):
        dm = restored(drafts[1])
        dm.llm.default_plan = FIRST
        dm.llm.default_extraction = extraction_result(slot_candidate("start_time", "2026-12-23T14:05:00"))
        reply = dm.process(text)
        assert_window(dm, OLD)
        assert "已创建提醒" not in reply


@pytest.mark.parametrize("clock", ["2026-12-31T23:58:00+08:00", "2026-12-31T15:58:00+00:00"])
def test_offset_crosses_year_in_beijing(clock, drafts):
    d = decide("五分钟后开工，持续两小时。", {}, datetime.fromisoformat(clock))
    assert [c["normalized_value"] for c in d.candidates] == ["2027-01-01T00:03:00", "2027-01-01T02:03:00"]
    with evaluate_at(datetime.fromisoformat(clock)):
        dm = restored(drafts[0])
        dm.process("五分钟后开工，持续两小时。")
        assert_window(dm, ("2027-01-01T00:03:00", "2027-01-01T02:03:00"))


def test_extractor_cannot_drop_the_unresolved_start_and_keep_only_duration(drafts):
    with evaluate_at(NOW):
        dm = restored(drafts[1])
        dm.llm.default_plan = dict(FIRST, write_segments=[2])
        dm.llm.default_extraction = dict(extraction_result(), time_relation=dict(
            has_duration=True, duration_seconds=7200, raw_text="持续2小时", confidence=0.99,
        ))
        reply = dm.process("过一小会儿开始，持续2小时。")
        assert_window(dm, OLD, blocked=True)
        assert "已记录" not in reply


def test_repair_a_restored_draft_with_stale_endpoints_and_a_pending_duration(drafts):
    with evaluate_at(NOW):
        dm = restored(drafts[1])
        slots, unresolved, version = dm.slot_store.snapshot()
        unresolved.append(dict(kind=REVIEW, message="已保留持续时长，请补充开始时间。", seconds=18000))
        dm.slot_store.commit_transaction(slots, unresolved, expected_version=version)
        dm = restored(dm)
        reply = dm.process("两小时后开始")
        assert_window(dm, ("2026-12-23T16:00:00", "2026-12-23T21:00:00"))
        assert "请补充开始" not in reply


def test_retry_after_restart_uses_original_instant(draft_client, monkeypatch):
    import web_backend as web
    from src.chat_turns import ChatTurns
    with evaluate_at(NOW):
        first = draft_client.post("/api/chat", json=dict(message="创建管缆巡检", client_turn_id="a"*32)).json
        data = dict(session_id=first["session_id"], message="5分钟后开始，持续2小时。",
                    client_turn_id="b"*32, expected_slot_version=first["ui_state"]["slot_version"])
        accepted = draft_client.post("/api/chat", json=data).json
        assert tuple(accepted["collected"][k] for k in KEYS) == ("2026-12-23T14:05:00", "2026-12-23T16:05:00")
    web._sessions_manager.clear()
    monkeypatch.setattr(web, "_chat_turns", ChatTurns())
    with evaluate_at(NOW + timedelta(minutes=3)):
        replayed = draft_client.post("/api/chat", json=data).json
        assert replayed["replayed"] and replayed["turn_result"] == accepted["turn_result"]
        assert replayed["ui_state"]["slot_version"] == accepted["ui_state"]["slot_version"]
