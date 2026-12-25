"""Protect the original X012 failure and the old-draft corruption path."""

from datetime import datetime
from unittest.mock import Mock

import pytest

from src.extractor import ParameterExtractor
from src.llm_client import LLMClient
from src.simulated_time import evaluate_at


START = "2026-12-17T19:39:30"
END = "2026-12-17T22:39:30"
OLD = {"start_time": "2026-12-17T19:35:30", "end_time": "2026-12-17T20:35:30"}
WINDOW = f"开始时间{START}，结束时间{END}"
X012 = (
    f"帮我创建管缆巡检任务，{WINDOW}，管缆类型海底油气管道，起点(17.60,111.00)，"
    "终点(17.70,111.10)，具体机器人编号OBSROV-75-001，携带工具为多波束声呐系统，水深351米。"
)
BAD = dict(has_duration=True, duration_seconds=10800, raw_text=WINDOW, confidence=0.95)


def candidate(key, val):
    return dict(raw_key=key, canonical_key=key, raw_value=val, normalized_value=val, confidence=0.99)


def extract(text, state=None, candidates=(), relation=None):
    llm = Mock(spec=LLMClient)
    llm.extract_json.return_value = {"slot_candidates": list(candidates), "time_relation": relation}
    llm.extract_temporal_relation.return_value = BAD
    with evaluate_at(datetime.fromisoformat("2026-12-17T19:34:30+08:00")):
        data = ParameterExtractor(llm).extract_updates(
            text, state or {}, "pipeline_inspection", required=[dict(key=k, type="datetime") for k in OLD]
        )
    return {c["canonical_key"]: c["normalized_value"] for c in data["slot_candidates"]}, data, llm


@pytest.mark.parametrize("old", [{}, OLD])
@pytest.mark.parametrize("keys", [(), ("start_time",), ("end_time",), tuple(OLD)])
@pytest.mark.parametrize("relation", [None, BAD])
def test_x012_literal_window_overrides_missing_or_wrong_model_fields(old, keys, relation):
    saved, data, llm = extract(X012, old, [candidate(k, OLD[k]) for k in keys], relation)
    assert saved == {"start_time": START, "end_time": END}
    assert data["unresolved"] == []
    llm.extract_temporal_relation.assert_not_called()


@pytest.mark.parametrize(
    "text",
    ["先不要把开始时间改为明天上午10点", "如果明天10点开始会怎么样？", "水深改为300米", "查一下当前结束时间"],
)
def test_non_writes_never_inherit_or_change_time(text):
    saved, _, llm = extract(text, OLD, [candidate("start_time", START)], BAD)
    assert saved == {}
    llm.extract_temporal_relation.assert_not_called()


@pytest.mark.parametrize(
    "text",
    [
        WINDOW + "，持续2小时",
        "开始时间2026-02-31T19:30:00，结束时间" + END,
        "开始时间明天上午9点或者10点",
        "开始时间" + START + "，结束时间待定",
    ],
)
def test_conflicting_window_never_partially_applies(text):
    saved, data, _ = extract(text, OLD, [candidate("start_time", START)], BAD)
    assert not saved and data["unresolved"]


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("整体推迟半小时", {"start_time": "2026-12-17T20:05:30", "end_time": "2026-12-17T21:05:30"}),
        ("结束时间提前15分钟", {"end_time": "2026-12-17T20:20:30"}),
        ("开始时间改为" + START, {"start_time": START, "end_time": "2026-12-17T20:39:30"}),
        ("开始时间改为" + START + "，结束时间不变", {"start_time": START, "end_time": OLD["end_time"]}),
        (
            "明天上午9点开始，持续两小时",
            {"start_time": "2026-12-18T09:00:00", "end_time": "2026-12-18T11:00:00"},
        ),
        ("结束时间" + END + "，持续3小时", {"start_time": START, "end_time": END}),
        (
            "开始时间2026-12-31 23:00，结束时间次日凌晨2点",
            {"start_time": "2026-12-31T23:00:00", "end_time": "2027-01-01T02:00:00"},
        ),
    ],
)
def test_time_edits(text, want):
    saved, _, _ = extract(text, OLD)
    assert saved == want


def test_conflict_survives_snapshot_and_blocks_publish_until_entire_window_corrected(tmp_path):
    from src.dialogue_manager import DialogueManager
    from src.knowledge_retriever import KnowledgeBase
    from src.ui_state_builder import build_frontend_ui_state
    from tests.interaction_plan_support import ScriptedLLM, make_plan
    from tests.test_slot_consistency import seed_complete_valid_pipeline_task
    from src.time_decision import review

    llm = ScriptedLLM(default_plan=make_plan("WRITE"))
    kb = KnowledgeBase()
    with evaluate_at(datetime.fromisoformat("2026-12-17T19:34:30+08:00")):
        dm = DialogueManager(llm, kb)
        seed_complete_valid_pipeline_task(dm, kb)
        previous = dm.slot_store.get_task_state()
        dm.process("修改作业时间，" + WINDOW + "，持续2小时", request_id="conflict")
        assert dm.phase != "confirming"
        assert review(dm.slot_store.unresolved)
        assert all(dm.slot_store.get_task_state()[k] == previous[k] for k in OLD)
        snap = dm.slot_store.export_snapshot()
        dm.slot_store.restore_snapshot(snap)
        dm.refresh_external_state_constraints()
        assert not build_frontend_ui_state(dm)["actions"]["can_publish"]
        dm.process("确认发布")
        assert not dm.final_result
        dm.process("修改作业时间，" + WINDOW, request_id="fixed")
        assert not review(dm.slot_store.unresolved)
        assert dm.task_state["start_time"] == START and dm.task_state["end_time"] == END
        assert dm.phase == "confirming"
        assert dm.last_turn_result["time_decision"]["blocked"] is False


def test_delta_intent_is_unambiguous_and_uses_declared_target():
    assert extract("作业时间缩短半小时", OLD)[0] == {"end_time": "2026-12-17T20:05:30"}
    assert extract("开始时间提前15分钟，结束时间不变", OLD)[0] == {"start_time": "2026-12-17T19:20:30"}
    values, data, _ = extract("开始时间提前30分钟，结束时间延后1小时", OLD)
    assert not values and data["unresolved"]


def test_frozen_time_matrix():
    import json
    from regression.seagent1.time_cases import DATA, generate
    from src.task_time import task_instant
    from src.time_decision import decide

    cases = [json.loads(line) for line in DATA.read_text().splitlines()]
    assert cases == list(generate())
    assert len(cases) == len({case["id"] for case in cases}) == 300
    assert sum(case["holdout"] for case in cases) == 60
    assert len({tuple(step["input"] for step in case["steps"]) for case in cases}) == 300
    for case in cases:
        if case["holdout"]:
            continue
        state = {}
        waiting = 0
        for step in case["steps"]:
            d = decide(step["input"], state, datetime.fromisoformat(case["clock"] + "+08:00"), waiting)
            assert d and bool(d.issue) == step["review"], case["id"]
            waiting = d.pending_seconds
            state.update({c["canonical_key"]: c["normalized_value"] for c in d.candidates})
            for key in OLD:
                if step[key]:
                    assert task_instant(state[key]) == task_instant(step[key]), case["id"]
                else:
                    assert not state.get(key), case["id"]


def test_pending_duration_requests_only_one_anchor_and_preserves_checklist():
    from src.dialogue_manager import DialogueManager
    from src.time_decision import REVIEW, decide

    decision = decide("持续三小时", {}, datetime(2026, 12, 18))
    dm = DialogueManager.__new__(DialogueManager)
    dm.slot_store = Mock(
        unresolved=[{"kind": REVIEW, "seconds": decision.pending_seconds, "message": decision.issue}]
    )
    fields = [
        {"key": "start_time", "label": "任务开始时间"},
        {"key": "end_time", "label": "任务结束时间"},
        {"key": "water_depth", "label": "水深"},
    ]
    reply = dm._ground_write_reply(
        "", accepted_updates={}, unresolved_inputs=[decision.issue], missing_fields=fields, classified=True
    )
    assert "结束时间将自动计算" in reply and reply.count("结束时间") == 1
    assert "水深" not in reply and "。。" not in reply
    assert [item["key"] for item in fields] == ["start_time", "end_time", "water_depth"]


@pytest.mark.parametrize("prefix", ["同一天", "同日", "当日", "当天", "", "次日", "第二天"])
@pytest.mark.parametrize("hour", ["15点", "下午3点", "15:00"])
def test_chinese_date_and_anchored_clock_are_not_a_duration(prefix, hour):
    day = "2027-01-01" if prefix in ("次日", "第二天") else "2026-12-31"
    saved, _, llm = extract(
        f"开始时间是2026年12月31日10点05分，结束时间是{prefix}{hour}，具体机器人编号OBSROV-75-001。"
    )
    assert saved == {"start_time": "2026-12-31T10:05:00", "end_time": day + "T15:00:00"}
    llm.extract_temporal_relation.assert_not_called()


def test_same_day_does_not_roll_forward_or_override_real_duration():
    message = "开始时间2026年12月31日10点05分，结束时间同一天"
    assert extract(message + "9点", OLD)[0] == {}
    assert extract(message + "15点，持续一天", OLD)[0] == {}
    assert extract("结束时间同一天15点")[0] == {}
    assert extract("结束时间同一天21点", OLD)[0] == {"end_time": "2026-12-17T21:00:00"}
