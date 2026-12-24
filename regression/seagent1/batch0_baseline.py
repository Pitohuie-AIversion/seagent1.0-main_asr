"""Explicit red/green comparison suite for the ten batch-0 findings. See README.md."""

from copy import deepcopy
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
from unittest.mock import Mock

import pytest

import web_backend as web
from src.history_manager import list_history, load_history
from src.knowledge_retriever import KnowledgeBase
from src.simulated_time import evaluate_at
from tests.interaction_plan_support import extraction_result, make_plan, slot_candidate
from tests.test_dispatch_recovery import _bridge
from tests.test_slot_consistency import seed_complete_valid_pipeline_task
from tests.test_trial_intent_decisions import manager, restored
from tests.test_workspace_continuity import workspace  # noqa: F401

NOW = datetime.fromisoformat("2026-12-23T14:00:00+08:00")
OLD = {"start_time": "2026-12-23T17:00:00", "end_time": "2026-12-23T18:00:00"}
WINDOW = {"start_time": "2026-12-23T14:05:00", "end_time": "2026-12-23T16:05:00"}
POINTS = {"start_point": {"lat": 17.6, "lon": 111.0}, "end_point": {"lat": 17.7, "lon": 111.1}}
DEPTH = {"water_depth": 350}
WRITE = make_plan("WRITE")
FIRST = dict(WRITE, request_scope="mixed", write_segments=[1])


def draft_cases():
    # Each pair changes one factor. Expectations are independent of the production parsers.
    for group, text in [
        ("W01", "水深改为350米，设备待定，水深不要改。"),
        ("W02", "水深改为350米，或者400米，工具待定。"),
    ]:
        for candidate, fields in [("empty", {}), ("350", DEPTH)]:
            yield pytest.param(text, FIRST, fields, {}, id=f"{group}-first-{candidate}")
            yield pytest.param(text, WRITE, fields, {}, id=f"{group}-control-full-{candidate}")
            if group == "W02":
                for mode, plan in (("first", FIRST), ("full", WRITE)):
                    yield pytest.param("水深改为350米，或者400米。", plan, fields, {},
                                       id=f"W02-control-short-{mode}-{candidate}")

    for group in ("T01", "T02"):
        candidates = [("empty", {}), ("correct", WINDOW)]
        if group == "T02":
            candidates.append(("old", OLD))
        for candidate, fields in candidates:
            yield pytest.param("5分钟后开始，持续2小时。", WRITE, fields, WINDOW, id=f"{group}-relative-{candidate}")
            yield pytest.param("今天14点05分开始，持续2小时。", WRITE, fields, WINDOW,
                               id=f"{group}-control-clock-{candidate}")

    refusal = "不用 WROV-250-001，水深改为350米"
    route = "起点(17.60,111.00)，终点(17.70,111.10)"
    for group, text, control in [
        ("M01", refusal + "，其他不变", refusal),
        ("M02", refusal + "，不要发布", refusal),
        ("M03", "推荐一台机器人，水深改为350米", "水深改为350米，推荐一台机器人"),
        ("M06", route + "，机号待定", route),
        ("M07", "水深改为350米，起点待定", "水深改为350米"),
    ]:
        candidates, expected = ({}, POINTS) if group == "M06" else (DEPTH, DEPTH)
        yield pytest.param(text + "。", WRITE, candidates, expected, id=group + "-original")
        yield pytest.param(control + "。", WRITE, candidates, expected, id=group + "-control")


@pytest.fixture(autouse=True)
def clock(tmp_path, monkeypatch):
    monkeypatch.setenv("SEAGENT_TIMEZONE", "Asia/Shanghai")
    monkeypatch.setenv("SEAGENT_RESULT_DIR", str(tmp_path))
    monkeypatch.setenv("SEAGENT_ROS2_ID_DIR", str(tmp_path))
    # Scheduling reads the simulator directly, unlike the draft validator.
    monkeypatch.setattr(web, "get_simulated_time", lambda: Mock(get_current_time=lambda: NOW))
    with evaluate_at(NOW):
        yield


@pytest.fixture(scope="module")
def knowledge():
    return KnowledgeBase()


def record(case_id, **data):
    directory = os.getenv("SEAGENT_BASELINE_DIR")
    if directory:
        root = Path(directory)
        root.mkdir(parents=True, exist_ok=True)
        row = dict(case=case_id, clock=NOW.isoformat(), model="ScriptedLLM", **data)
        (root / f"{case_id}.json").write_text(json.dumps(row, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def seed(knowledge, group):
    dm = manager(knowledge, results=[extraction_result(slot_candidate("task_type", "管缆巡检"))])
    dm.process("创建管缆巡检，水深260米", request_id="seed")
    assert dm.task_state["water_depth"] == 260 and not dm.task_state.get("equipment_unit_id")
    if group == "T02":
        dm.process("开始时间2026年12月23日17点，结束时间2026年12月23日18点。", request_id="old-window")
    assert {k: dm.task_state.get(k) for k in OLD} == (OLD if group == "T02" else dict.fromkeys(OLD))
    return restored(dm)


@pytest.mark.parametrize("text,plan,fields,expected", list(draft_cases()))
def test_draft(request, knowledge, tmp_path, text, plan, fields, expected):
    case = request.node.callspec.id
    group = case.split("-")[0]
    dm = seed(knowledge, group)
    dm.llm.default_plan = deepcopy(plan)
    raw = {"water_depth": "350米", "start_time": "5分钟后" if "5分钟后" in text else "今天14点05分",
           "end_time": "持续2小时"}
    dm.llm.default_extraction = extraction_result(*(slot_candidate(k, v, raw_value=raw[k]) for k, v in fields.items()))
    before = dm.export_snapshot()
    version = dm.slot_store.version
    reply = dm.process(text, request_id=case)
    receipt = dm.last_turn_result or {}
    after = restored(dm)
    delta = {k: dm.task_state.get(k) for k in before["task_state"].keys() | dm.task_state.keys()
             if before["task_state"].get(k) != dm.task_state.get(k)}
    archives = list(tmp_path.rglob("task_intent_*.json"))
    record(case, text=text, plan=plan, extraction=dm.llm.default_extraction, initial=before,
           request_id=case, expected_changes=expected, actual_changes=delta, reply=reply, receipt=receipt,
           version_delta=dm.slot_store.version - version, recovered=after.task_state,
           archive_count=len(archives), frames=None, extraction_calls=len(dm.llm.extract_calls))

    assert after.task_state == dm.task_state and after.slot_store.version == dm.slot_store.version
    assert not archives and not dm.final_result and not dm.turn_control_request
    assert dm.phase == "collecting" and dm.mode == "normal"
    assert delta == expected, reply
    if expected:
        assert receipt["request_id"] == case and receipt["committed"] == expected
        assert dm.slot_store.version == version + 1
    else:
        # A pending clarification may have advanced the version without committing a field.
        assert not receipt.get("committed") and "已记录" not in reply
        if group == "W02":
            assert "请明确" in reply or "请确认" in reply
    if group == "M03":
        assert "可供确认的设备编号" in reply and "未修改设备" in reply


@pytest.mark.parametrize("language", ["zh", "en"])
@pytest.mark.parametrize("seconds", [1, 300, 3540, 3600, 3660],
                         ids=["P01-1s", "P01-5min", "P01-59min", "P01-60min", "P01-control-61min"])
def test_publication(request, workspace, tmp_path, monkeypatch, seconds, language):
    case = request.node.callspec.id
    client, dm = workspace
    bridge = _bridge(tmp_path / "task")
    monkeypatch.setattr(web, "get_mcp_bridge", lambda: bridge)
    seed_complete_valid_pipeline_task(dm, dm.kb)
    start = NOW + timedelta(seconds=seconds)
    dm.slot_store.slots["start_time"].value = start.replace(tzinfo=None).isoformat()
    dm._rebuild_cache()
    preview = dm._refresh_validation("preview")
    if preview.violations:
        assert [v.constraint_id for v in preview.violations] == ["C032"]
        dm._blocking_violations = preview.violations.copy()
        dm.phase = "blocked_soft"
        dm._handle_soft_warning_confirmation("忽略警告", "notice-ack")
    initial = dm.export_snapshot()
    state_url = "/api/session/state?session_id=current"
    token = client.get(state_url).json["publication_token"]
    assert token and dm.phase == "confirming"
    response = client.post("/api/chat", json={
        "session_id": "current", "message": "确认发布", "language": language,
        "publication_token": token, "client_turn_id": "e" * 32, "request_id": case,
    })
    assert response.status_code == 200, response.json
    body = response.json
    reloaded = client.get(state_url).json
    archives = list(tmp_path.rglob("task_intent_*.json"))
    histories = list_history()
    history = load_history(histories[0]["id"])["conversation_history"][-1]["content"]
    record(case, text="确认发布", initial=initial, request_id=response.headers["X-Request-ID"],
           expected={"state": "SCHEDULED", "frames": 0, "archives": 1, "immediate": False},
           reply=body["reply"], history=history, dispatch=body["ros2_dispatch"],
           reloaded=reloaded["ros2_dispatch"], frames=bridge.client._ws.send.call_count,
           archive_count=len(archives), history_count=len(histories))

    assert response.headers["X-Request-ID"] == case
    assert len(archives) == len(histories) == 1
    archived = json.loads(archives[0].read_text(encoding="utf-8"))
    assert archived["intent_id"] == reloaded["ros2_dispatch"]["intent_id"]
    assert body["ros2_dispatch"]["state"] == reloaded["ros2_dispatch"]["state"] == "SCHEDULED"
    assert datetime.fromisoformat(body["ros2_dispatch"]["scheduled_for"]) == start
    bridge.client._ws.send.assert_not_called()
    assert history == body["reply"]
    headline = history.splitlines()[0]
    assert body["archive_titles"][language] == headline
    assert start.strftime("%Y-%m-%d %H:%M:%S") in headline
    assert reloaded["history"][-1]["archive_titles"] == body["archive_titles"]
    # Archive evidence comes from disk above. A planning acknowledgement is also valid.
    acknowledgements = ("published", "archived", "scheduled") if language == "en" else ("已发布", "已归档", "已加入计划池")
    assert any(term in headline.lower() for term in acknowledgements), headline
    misleading = ("立即执行", "已发送", "已下发", "immediate", "dispatched", "sent")
    assert not any(term in headline.lower() for term in misleading), headline
