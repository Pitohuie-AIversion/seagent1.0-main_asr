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
