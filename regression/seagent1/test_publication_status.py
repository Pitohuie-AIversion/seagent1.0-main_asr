"""Batch 3. Compare the immutable receipt, the live journal and the mock socket."""
from datetime import datetime, timedelta, timezone

import pytest

import web_backend as web
from regression.seagent1.batch0_baseline import NOW, clock  # noqa: F401
from src.history_manager import list_history, load_history
from src.simulated_time import evaluate_at
from tests.interaction_plan_support import make_plan
from tests.test_dispatch_recovery import _bridge
from tests.test_slot_consistency import seed_complete_valid_pipeline_task
from tests.test_workspace_continuity import workspace  # noqa: F401


STATE = "/api/session/state?session_id=current"
ORDER = "/api/mcp/dispatch"


@pytest.fixture
def ready(workspace, monkeypatch, tmp_path, clock):
    client, dm = workspace
    seed_complete_valid_pipeline_task(dm, dm.kb)
    bridge = _bridge(tmp_path / "task")
    monkeypatch.setattr(web, "get_mcp_bridge", lambda: bridge)
    monkeypatch.setenv("SEAGENT_DISPATCH_RECOVERY_TOKEN", "batch3-test")
    client.environ_base["HTTP_X_DISPATCH_RECOVERY_TOKEN"] = "batch3-test"
    return client, dm, bridge


def publish(client, dm, lang="zh"):
    preview = dm._refresh_validation("preview")
    if preview.violations:
        assert all(v.severity == "soft" for v in preview.violations)
        dm._blocking_violations = preview.violations.copy()
        dm.phase = "blocked_soft"
        dm._handle_soft_warning_confirmation("忽略警告", "batch3-ack")
    token = client.get(STATE).json["publication_token"]
    assert token
    payload = dict(session_id="current", message="确认发布", publication_token=token,
                   client_turn_id="d" * 32, language=lang)
    response = client.post("/api/chat", json=payload)
    assert response.status_code == 200, response.json
    body = response.json
    assert body["newly_archived"] and body["done"]
    assert body["ros2_dispatch"]["intent_id"] == body["final_json"]["intent_id"]
    assert ("Work order archived" if lang == "en" else "工单已发布归档") in body["reply"]
    assert ("Beijing time" if lang == "en" else "北京时间") in body["reply"]
    assert body["archive_titles"][lang] == body["reply"].splitlines()[0]
    return payload, body


def monitor(client, iid):
    r = client.get(ORDER, query_string=dict(intent_id=iid))
    assert r.status_code == 200, r.json
    return r.json


def observe(bridge, dm, offset=0):
    record = bridge.journal.get(dm.final_result)
    observed = [(record["task_id"] + offset, record["task_type"])]
    bridge.journal.reconcile(record["gateway"], observed, received_at=datetime.now(timezone.utc).isoformat())


def assert_receipt(client, body, payload, state):
    history, = list_history()
    hid = history["id"]
    reply = body["reply"]
    assert load_history(hid)["conversation_history"][-1]["content"] == reply
    view = client.get("/api/history/preview", query_string={"history_id": hid}).json
    assert view["conversation_history"][-1]["content"] == reply
    loaded = client.post("/api/history/load", json=dict(history_id=hid, open_separately=True)).json
    assert loaded["conversation_history"][-1]["content"] == reply
    replay = client.post("/api/chat", json=payload).json
    assert replay["replayed"] and not replay["newly_archived"] and replay["reply"] == reply
    assert replay["archive_titles"] == loaded["conversation_history"][-1]["archive_titles"] == body["archive_titles"]
    iid = body["final_json"]["intent_id"]
    for response in [replay, loaded, client.get(STATE).json]:
        dispatch = response["ros2_dispatch"]
        assert (dispatch["intent_id"], dispatch["state"]) == (iid, state)
    current = monitor(client, iid)
    assert current["dispatch_state"] == state
    return current


@pytest.mark.parametrize("offset,lang", [(0, "zh"), (-1, "en")])
def test_p04_immediate_receipt_does_not_imply_completion(ready, tmp_path, offset, lang):
    client, dm, bridge = ready
    dm.slot_store.slots["start_time"].value = (NOW + timedelta(seconds=offset)).isoformat()
    dm._rebuild_cache()
    payload, body = publish(client, dm, lang)
    assert body["ros2_dispatch"]["state"] == "SENT"
    current = assert_receipt(client, body, payload, "SENT")
    assert current["task_id"] == body["ros2_dispatch"]["task_id"]
    assert len(list(tmp_path.rglob("task_intent_*.json"))) == 1
    bridge.client._ws.send.assert_called_once()


def test_p02_p03_relative_start_due_review_and_replay(ready, monkeypatch, tmp_path):
    client, dm, bridge = ready
    dm.llm.default_plan = make_plan("WRITE")
    dm.process("5分钟后开始，持续2小时。")
    assert dm.task_state["start_time"] == "2026-12-23T14:05:00"
    assert dm.task_state["end_time"] == "2026-12-23T16:05:00"
    payload, body = publish(client, dm)
    dispatch = body["ros2_dispatch"]
    assert dispatch["state"] == "SCHEDULED"
    iid = dispatch["intent_id"]
    assert "14:05:00" in body["reply"].splitlines()[0]
    due = NOW + timedelta(minutes=5)
    monkeypatch.setattr(web, "_execution_now", lambda: due - timedelta(seconds=1))
    assert web.scan_due_review_events() == 0
    assert_receipt(client, body, payload, "SCHEDULED")
    monkeypatch.setattr(web, "_execution_now", lambda: due)
    with evaluate_at(due):
        assert web.scan_due_review_events() == 1
        # Reopen both bridge and journal before a second scan and explicit review.
        again = _bridge(tmp_path / "task")
        monkeypatch.setattr(web, "get_mcp_bridge", lambda: again)
        assert web.scan_due_review_events() == 0
        assert len(again.journal.review_events(due)) == 1
        status = assert_receipt(client, body, payload, "DEFERRED")
        bridge.client._ws.send.assert_not_called()
        again.client._ws.send.assert_not_called()
        ref = dict(intent_id=iid, expected_confirmation_token=status["confirmation_token"])
        first = client.post(ORDER, json=ref)
        assert first.status_code == 200, first.json
        assert first.json["dispatch_state"] == "SENT"
        assert client.post(ORDER, json=ref).json["task_id"] == first.json["task_id"]
        assert_receipt(client, body, payload, "SENT")
        observe(again, dm)
        assert_receipt(client, body, payload, "CONFIRMED")
        assert client.post(ORDER, json=ref).json["dispatch_state"] == "CONFIRMED"
        again.client._ws.send.assert_called_once()
        assert len(list(tmp_path.rglob("task_intent_*.json"))) == 1


@pytest.mark.parametrize("seconds,state", [(1, "DEFERRED"), (36000, "BLOCKED"), (36001, "BLOCKED")])
def test_p05_p10_clock_crosses_during_publication(ready, monkeypatch, seconds, state):
    client, dm, bridge = ready
    dm.slot_store.slots["start_time"].value = (NOW + timedelta(seconds=1)).isoformat()
    dm._rebuild_cache()
    real_save = web._save_session_history

    def save_then_advance(*args):
        result = real_save(*args)
        monkeypatch.setattr(web, "_execution_now", lambda: NOW + timedelta(seconds=seconds))
        return result

    monkeypatch.setattr(web, "_save_session_history", save_then_advance)
    payload, body = publish(client, dm)
    assert body["ros2_dispatch"]["state"] == state
    current = assert_receipt(client, body, payload, state)
    if state == "BLOCKED":
        assert "已经结束" in current["dispatch_reason"]
        assert "已经结束" in client.get(STATE).json["ros2_dispatch"]["reason"]
        assert client.post(ORDER, json={"intent_id": current["intent_id"]}).status_code == 409
    bridge.client._ws.send.assert_not_called()


def test_p08_p09_gateway_offline_then_read_failure(ready, monkeypatch):
    client, dm, bridge = ready
    monkeypatch.setattr(web, "get_mcp_bridge", lambda: None)
    payload, body = publish(client, dm)
    assert body["ros2_dispatch"]["state"] == "PENDING"
    status = assert_receipt(client, body, payload, "PENDING")
    assert "未连接" in status["dispatch_reason"]
    monkeypatch.setattr(web, "get_mcp_bridge", lambda: bridge)
    with monkeypatch.context() as fault:
        def fail(_):
            raise web.DispatchStateError("unreadable")
        fault.setattr(web, "_archived_dispatch_record", fail)
        assert client.get(STATE).json["ros2_dispatch"]["state"] == "UNKNOWN"
        assert client.post("/api/chat", json=payload).json["ros2_dispatch"]["state"] == "UNKNOWN"
    assert_receipt(client, body, payload, "PENDING")
    bridge.client._ws.send.assert_not_called()


def test_p08_gateway_health_timeout_does_not_lose_publication(ready, monkeypatch):
    client, dm, bridge = ready

    def timeout():
        raise TimeoutError("health probe timed out")

    monkeypatch.setattr(bridge, "is_healthy", timeout)
    payload, body = publish(client, dm)
    assert body["ros2_dispatch"]["state"] == "PENDING"
    current = assert_receipt(client, body, payload, "PENDING")
    assert "连接状态" in current["dispatch_reason"]
    bridge.client._ws.send.assert_not_called()


def test_p09_dispatch_journal_unavailable_during_send(ready, monkeypatch):
    client, dm, bridge = ready

    def unavailable(*args, **kwargs):
        raise web.DispatchStateError("journal unavailable")

    monkeypatch.setattr(bridge, "dispatch_intent", unavailable)
    payload, body = publish(client, dm)
    assert body["ros2_dispatch"]["state"] == "UNKNOWN"
    # After read access returns, the journal can prove no attempt was made.
    assert_receipt(client, body, payload, "PENDING")
    bridge.client._ws.send.assert_not_called()


def test_p09_unknown_delivery_then_matching_receipt(ready, tmp_path):
    client, dm, bridge = ready
    bridge.client._ws.send.side_effect = TimeoutError("simulated lost response")
    payload, body = publish(client, dm)
    assert body["ros2_dispatch"]["state"] == "UNKNOWN"
    status = assert_receipt(client, body, payload, "UNKNOWN")
    ref = {"intent_id": status["intent_id"]}
    assert client.post(ORDER, json=ref).status_code == 409
    # A late observation for another task must not confirm the original.
    assert bridge.journal.get(dm.final_result)["task_id"] == status["task_id"]
    for offset, expected in [(1, "UNKNOWN"), (0, "CONFIRMED")]:
        observe(bridge, dm, offset)
        assert_receipt(client, body, payload, expected)
    assert client.post(ORDER, json=ref).json["dispatch_state"] == "CONFIRMED"
    bridge.client._ws.send.assert_called_once()
    assert len(list(tmp_path.rglob("task_intent_*.json"))) == 1


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_p10_legacy_receipt_projection_preserves_history_bytes(ready, lang):
    client, dm, bridge = ready
    title = ("Task published." if lang == "en" else "✅ 信息收集完成，当前为【立即执行任务】，工单已发布归档。")
    legacy = title + '\n{"intent_id":"TI2026122301","start_time":"2026-12-23T06:05:00Z"}'
    original = [{"role": "user", "content": legacy}, {"role": "assistant", "content": legacy}]
    dm.conversation_history = original
    hid = web.save_conversation("old", original, {}, {}, "normal", "done", slot_store=dm.slot_store)
    preview = client.get("/api/history/preview", query_string={"history_id": hid}).json
    history = client.get(STATE).json["history"]
    assert preview["conversation_history"] == history
    assert history[0]["content"] == legacy
    assert "14:05:00" in history[1]["content"].splitlines()[0]
    assert "立即执行" not in history[1]["content"]
    assert load_history(hid)["conversation_history"] == original
    assert dm.conversation_history[-1]["content"] == legacy
    bridge.client._ws.send.assert_not_called()
