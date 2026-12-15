"""User-visible continuity across history, follow-up turns and network retries."""

from unittest.mock import Mock

import pytest

import web_backend as web
from src.dialogue_manager import DialogueManager
from src.history_manager import save_conversation
from tests.interaction_plan_support import ScriptedLLM, make_plan


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("SEAGENT_RESULT_DIR", str(tmp_path))
    llm = ScriptedLLM(default_plan=make_plan("READ"))
    manager = DialogueManager(llm, session_id="current")
    manager.conversation_history = [{"role": "user", "content": "水深300米"}]
    monkeypatch.setattr(web, "_sessions_manager", {"current": manager})
    monkeypatch.setattr(web, "_sessions", {})
    monkeypatch.setattr(web, "_chat_turns", web.ChatTurns())
    monkeypatch.setattr(web, "_shared_llm", llm)
    monkeypatch.setattr(web, "_shared_kb", manager.kb)
    return web.app.test_client(), manager


def test_view_restore_and_return_do_not_overwrite_draft(workspace):
    client, manager = workspace
    before = manager.export_snapshot()
    history = [{"role": "assistant", "content": "另一项任务"}]
    hid = save_conversation("past", history, {}, {}, "normal", "collecting", slot_store=manager.slot_store)
    preview = client.get("/api/history/preview", query_string={"history_id": hid})
    assert preview.status_code == 200 and preview.json["conversation_history"] == history
    assert list(web._sessions_manager) == ["current"]
    assert client.get("/api/history/preview?history_id=missing.json").status_code == 404
    restored = client.post("/api/history/load", json={
        "history_id": hid, "session_id": "current", "open_separately": True,
    }).json
    assert restored["session_id"] != "current" and restored["conversation_history"] == history
    child = {"session_id": restored["session_id"]}
    assert client.get("/api/session/state", query_string=child).json["can_return"]
    returned = client.post("/api/session/resume", json=child).json
    assert returned["session_id"] == "current" and returned["history"] == before["conversation_history"]
    assert manager.export_snapshot() == before
    assert client.post("/api/session/resume", json={"session_id": "current"}).status_code == 409


def test_new_urgent_task_preserves_parent_across_reload(workspace, monkeypatch):
    client, manager = workspace
    manager.task_state["task_type_key"] = "pipeline_inspection"
    before = manager.export_snapshot()
    monkeypatch.setattr(DialogueManager, "process", Mock(return_value="新草稿"))
    result = client.post("/api/chat", json={
        "session_id": "current", "message": "另外安排一个紧急管缆巡检任务",
    }).json
    child = {"session_id": result["session_id"]}
    assert child["session_id"] != "current" and result["can_return"]
    assert client.get("/api/session/state", query_string=child).json["can_return"]
    assert client.post("/api/session/resume", json=child).json["session_id"] == "current"
    assert manager.export_snapshot() == before


def test_reset_from_history_keeps_return_path_but_invalidates_old_id(workspace):
    client, manager = workspace
    before = manager.export_snapshot()
    hid = save_conversation("past", [{"role": "assistant", "content": "旧任务"}], {}, {},
                            "normal", "collecting", slot_store=manager.slot_store)
    child = client.post("/api/history/load", json={
        "history_id": hid, "session_id": "current", "open_separately": True,
    }).json["session_id"]
    reset = client.post("/api/reset", json={"session_id": child, "preserve_return": True}).json
    assert reset["reset"] and reset["can_return"] and reset["session_id"] not in {child, "current"}
    assert not client.get("/api/session/state", query_string={"session_id": child}).json["exists"]
    empty = {"session_id": reset["session_id"]}
    state = client.get("/api/session/state", query_string=empty).json
    assert state["can_return"] and not state["history"]
    assert client.post("/api/session/resume", json=empty).json["history"] == before["conversation_history"]
    assert manager.export_snapshot() == before
    assert client.post("/api/reset", json={"session_id": "current", "preserve_return": True}).json == {
        "ok": True, "reset": True,
    }
    assert not client.get("/api/session/state", query_string=empty).json["can_return"]


def test_lost_reset_response_replays_same_replacement_and_rejects_stale_request(workspace):
    client, parent = workspace
    hid = save_conversation("past", [], {}, {}, "normal", "collecting", slot_store=parent.slot_store)
    child = client.post("/api/history/load", json={
        "history_id": hid, "session_id": "current", "open_separately": True,
    }).json["session_id"]
    payload = dict(session_id=child, preserve_return=True, client_reset_id="a" * 32)
    first = client.post("/api/reset", json=payload)
    assert first.status_code == 200 and first.json["can_return"]
    assert client.post("/api/reset", json=payload).json == first.json
    replacement = first.json["session_id"]
    assert set(web._sessions_manager) == {"current", replacement}
    assert client.post("/api/reset", json={**payload, "client_reset_id": "b" * 32}).status_code == 409
    assert client.post("/api/reset", json={**payload, "preserve_return": False}).status_code == 409
    assert client.post("/api/reset", json={**payload, "client_reset_id": 42}).status_code == 400
    assert client.post("/api/session/resume", json={"session_id": replacement}).json["session_id"] == "current"
    client.post("/api/reset", json={"session_id": replacement})
    assert client.post("/api/reset", json=payload).status_code == 409


def test_followup_reports_current_dispatch_without_republishing(workspace, monkeypatch):
    client, manager = workspace
    manager.phase = "done"
    manager._last_built_json = {"intent_id": "TI2026072101"}
    manager.final_result = manager._last_built_json
    monkeypatch.setattr(manager, "process", Mock(return_value="300米"))
    monkeypatch.setattr(web, "_restored_dispatch", lambda _: {"state": "CONFIRMED"})
    send = Mock()
    monkeypatch.setattr(web, "_send_finalized_intent", send)
    response = client.post("/api/chat", json={"session_id": "current", "message": "当前水深？"})
    assert response.status_code == 200
    assert response.json["newly_archived"] is False
    assert response.json["ros2_dispatch"] == {"state": "CONFIRMED"}
    send.assert_not_called()


def test_network_retry_replays_one_turn_but_new_turn_is_processed(workspace, monkeypatch):
    client, manager = workspace
    process = Mock(return_value="已收到")
    monkeypatch.setattr(manager, "process", process)
    payload = dict(session_id="current", message="继续", client_turn_id="a" * 32)
    first = client.post("/api/chat", json=payload)
    replay = client.post("/api/chat", json=payload)
    assert first.status_code == replay.status_code == 200
    assert process.call_count == 1
    assert replay.json["replayed"] and replay.json["reply"] == first.json["reply"]
    assert replay.json["request_id"] != first.json["request_id"]
    assert client.post("/api/chat", json={**payload, "message": "另一条"}).status_code == 409
    assert client.post("/api/chat", json={**payload, "client_turn_id": "b" * 32}).status_code == 200
    assert process.call_count == 2
    client.post("/api/reset", json={"session_id": "current"})
    assert client.post("/api/chat", json=payload).status_code == 409


def test_first_turn_retry_before_session_id_and_failure_recovery(workspace, monkeypatch):
    client, _ = workspace
    process = Mock(side_effect=[ValueError("invalid"), "received"])
    monkeypatch.setattr(DialogueManager, "process", process)
    payload = dict(message="第一句", client_turn_id="c" * 32)
    assert client.post("/api/chat", json=payload).status_code == 400
    result = client.post("/api/chat", json=payload)
    assert result.status_code == 200
    retry = client.post("/api/chat", json=payload)
    assert retry.json["session_id"] == result.json["session_id"]
    assert process.call_count == 2


def test_duplicate_in_flight_does_not_enter_model_twice(workspace, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    client, manager = workspace
    entered, release = Event(), Event()

    def wait_for_reply(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return "完成"

    monkeypatch.setattr(manager, "process", wait_for_reply)
    payload = dict(session_id="current", message="查询", client_turn_id="d" * 32)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(client.post, "/api/chat", json=payload)
        try:
            assert entered.wait(5)
            second = web.app.test_client().post("/api/chat", json=payload)
            assert second.status_code == 409 and second.json["retryable"]
        finally:
            release.set()
        assert first.result().status_code == 200


def test_collecting_turn_exposes_beijing_start_without_changing_task(workspace, monkeypatch):
    client, manager = workspace
    manager._last_built_json = {"start_time": "2026-12-15T11:00:00"}
    monkeypatch.setattr(manager, "process", Mock(return_value="请补充参数"))
    result = client.post("/api/chat", json={"session_id": "current", "message": "稍后开工"})
    assert result.json["planned_start_at"] == "2026-12-15T03:00:00+00:00"
    refreshed = client.get("/api/session/state?session_id=current").json
    assert refreshed["planned_start_at"] == result.json["planned_start_at"]
    assert manager.phase == "collecting"
    manager.phase = "rejected"
    assert client.get("/api/session/state?session_id=current").json["planned_start_at"] is None


@pytest.mark.parametrize("value, expected", [
    ("2026-12-15T11:00:00", "2026-12-15T03:00:00+00:00"),
    ("2026-12-15T03:00:00+00:00", "2026-12-15T03:00:00+00:00"),
    ("2026-12-14T22:00:00-05:00", "2026-12-15T03:00:00+00:00"),
    ("2026-12-15T03:00:00Z", "2026-12-15T03:00:00+00:00"),
    ("2026-02-30T11:00:00", None),
])
def test_schedule_hint_uses_the_same_instant_after_dialogue_validation(workspace, value, expected):
    from src.slot_store import Slot
    _, manager = workspace
    slots = {"start_time": Slot("start_time", candidate_value=value, status="candidate")}
    manager._normalize_and_validate_in_transaction(slots, "pipeline_inspection")
    slot = slots["start_time"]
    assert slot.status == ("valid" if expected else "invalid")
    if expected:
        manager._last_built_json = {"start_time": slot.value}
        assert web._draft_start(manager) == expected
