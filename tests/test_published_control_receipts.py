"""A control request and a verified result have different lifetimes."""
import json
from unittest.mock import Mock

import pytest

import web_backend as web
from src import draft_journal
from src.dispatch_journal import ControlNotSent, DispatchOutcomeUnknown, DispatchStateError
from src.trial_metrics import TrialMetrics
from src.trial_operations import operation_result, record_response
from tests.interaction_plan_support import make_plan
from tests.test_workspace_continuity import publishing, workspace


@pytest.fixture
def published(publishing, monkeypatch, tmp_path):
    client, payload = publishing
    (tmp_path / "runtime").mkdir()
    monkeypatch.setenv("SEAGENT_DRAFT_DB", str(tmp_path / "runtime/drafts.sqlite3"))
    monkeypatch.setenv("SEAGENT_TRIAL_EVIDENCE_DIR", str(tmp_path))
    first = client.post("/api/chat", json=payload, headers={web.TRIAL_REQUEST_HEADER: "req_" + "0" * 16})
    assert first.json["newly_archived"]
    manager = web._sessions_manager["current"]
    manager.llm.default_plan = make_plan("CONTROL", emergency_action="pause")
    data = dict(session_id="current", message="暂停当前任务", client_turn_id="a" * 32)
    return client, manager, data


def chat(client, data, number=1):
    return client.post("/api/chat", json=data, headers={web.TRIAL_REQUEST_HEADER: f"req_{number:016x}"})


def test_pending_control_persists_truth_and_replays_after_restart(published, monkeypatch, tmp_path):
    client, manager, data = published
    rid = "req_0000000000000001"
    metrics = TrialMetrics(tmp_path)
    event = metrics.start(rid, "conversation")
    first = chat(client, data).json
    assert first["ros2_control"]["outcome"] == "pending_updated", first["reply"]
    assert "已暂停" in first["reply"] and "未下发" in first["reply"]
    assert first["ros2_dispatch"]["control"] == "pause"
    assert manager.conversation_history[-1]["content"] == first["reply"]
    assert not first["newly_archived"]
    record_response(tmp_path, rid, "api/chat", "conversation", 502, {}, data["client_turn_id"])
    metrics.finish(event, "conversation", 502, {}, 15)
    receipt = operation_result(tmp_path, rid)
    assert receipt["http_status"] == 502 and receipt["control_outcome"] == "pending_updated"
    assert receipt["action"] == "pause" and receipt["intent_id"] == first["final_json"]["intent_id"]
    assert data["message"] not in json.dumps(receipt, ensure_ascii=False)
    row = next(r for r in metrics.recent() if r["stage"] == "conversation")
    assert row["control_outcome"] == "pending_updated" and row["reason"] == "HTTP_502"
    assert metrics.summary()["recovered_edits"] == metrics.summary()["recovered_archives"] == 0
    monkeypatch.setattr(web, "_chat_turns", web.ChatTurns())
    monkeypatch.setattr(web, "_sessions_manager", {})
    call = Mock(side_effect=AssertionError("must not send again"))
    monkeypatch.setattr(web, "_control_archived_intent", call)
    repeat = chat(client, data, 2).json
    assert repeat["replayed"] and repeat["ros2_control"] == first["ros2_control"]
    assert repeat["reply"] == repeat["history"][-1]["content"] == first["reply"]
    assert operation_result(tmp_path, rid)["resolved_by"] == "req_0000000000000002"
    assert chat(client, dict(data, message="取消当前任务"), 3).status_code == 409
    call.assert_not_called()


@pytest.mark.parametrize("result,outcome,phrase", [
    ({"action": "pause", "outcome": "transmitted", "cmd_task_id": 19}, "transmitted", "尚未确认"),
    ({"action": "pause", "outcome": "confirmed", "cmd_task_id": 19}, "confirmed", "已确认"),
    (ControlNotSent("private gateway details"), "not_sent", "未发送"),
    (DispatchOutcomeUnknown("private gateway details"), "unknown", "待核对"),
    (DispatchStateError("private gateway details"), "blocked", "未执行"),
])
def test_control_is_rendered_from_verified_outcome(published, result, outcome, phrase, monkeypatch, tmp_path):
    client, manager, data = published
    call = Mock(side_effect=result) if isinstance(result, Exception) else Mock(return_value=result)
    monkeypatch.setattr(web, "_control_archived_intent", call)
    first = chat(client, data).json
    assert phrase in first["reply"] and "适配器" not in first["reply"]
    assert "private gateway" not in str(first["ros2_control"])
    assert first["ros2_control"]["outcome"] == outcome
    assert first["reply"] == manager.conversation_history[-1]["content"]
    proof = operation_result(tmp_path, "req_0000000000000001")
    assert proof["control_outcome"] == outcome and proof["action"] == "pause"
    assert proof["outcome"] != "ok" or outcome == "confirmed"
    repeat = chat(client, data, 2).json
    assert repeat["ros2_control"] == first["ros2_control"] and repeat["reply"] == first["reply"]
    call.assert_called_once()


def test_previous_request_does_not_authorize_later_read(published, monkeypatch):
    client, manager, data = published
    assert chat(client, data).json["ros2_control"]["outcome"] == "pending_updated"
    manager.llm.default_plan = make_plan("READ")
    manager.llm.default_reply = "暂停成功"
    call = Mock()
    monkeypatch.setattr(web, "_control_archived_intent", call)
    declined = chat(client, dict(data, client_turn_id="b" * 32), 2).json
    assert declined["ros2_control"]["outcome"] == "blocked"
    assert "未执行" in declined["reply"] and "暂停成功" not in declined["reply"]
    later = chat(client, dict(data, message="请问当前工单的水深是多少？", client_turn_id="c" * 32), 3).json
    assert later["ros2_control"] is None
    call.assert_not_called()


@pytest.mark.parametrize("text,language", [("停止当前任务", "zh"), ("暂停当前任务吗？", "zh"),
                                           ("pause this task", "en")])
def test_unmatched_or_unauthorized_control_never_executes(published, text, language, monkeypatch):
    client, manager, data = published
    call = Mock()
    monkeypatch.setattr(web, "_control_archived_intent", call)
    if language == "en":
        monkeypatch.setattr(web, "_ros_operator_allowed", lambda bridge: False)
    body = chat(client, dict(data, message=text, language=language)).json
    assert body["ros2_control"]["outcome"] == "blocked"
    assert ("blocked" if language == "en" else "未执行") in body["reply"]
    call.assert_not_called()


def test_control_reservation_prevents_reissue_after_checkpoint_failure(published, monkeypatch, tmp_path):
    client, manager, data = published
    call = Mock(return_value=dict(action="pause", outcome="transmitted", cmd_task_id=38))
    monkeypatch.setattr(web, "_control_archived_intent", call)
    with monkeypatch.context() as fault:
        fault.setattr(draft_journal, "persist", Mock(side_effect=draft_journal.StorageFailure("injected")))
        first = chat(client, data).json
    assert first["ros2_control"]["outcome"] == "transmitted"
    monkeypatch.setattr(web, "_chat_turns", web.ChatTurns())
    monkeypatch.setattr(web, "_sessions_manager", {})
    again = chat(client, data, 2).json
    assert again["replayed"] and again["ros2_control"] == first["ros2_control"]
    assert first["reply"] == again["reply"]
    call.assert_called_once()


def test_reserved_but_unfinished_control_never_executes(published, monkeypatch):
    client, manager, data = published
    item = dict(action="pause", outcome="unknown", request_id="req_0000000000000001",
                intent_id=manager.final_result["intent_id"])
    draft_journal.reserve_control(web.ChatTurns.identity(data), dict(
        request_id=item["request_id"], ros2_control=item, reply="结果待核对"))
    call = Mock()
    monkeypatch.setattr(web, "_control_archived_intent", call)
    again = chat(client, data, 2).json
    assert again["replayed"] and again["ros2_control"]["outcome"] == "unknown"
    call.assert_not_called()
