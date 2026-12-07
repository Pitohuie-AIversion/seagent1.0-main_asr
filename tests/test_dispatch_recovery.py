"""Publish and dispatch fault drills using a private archive and a fake socket."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import subprocess
import sys
import threading
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import web_backend
from mcp.core.bridge_service import SEAgentMCPBridgeService
from mcp.core.task_status_tracker import ROVTelemetry
from mcp.mock.mock_rosbridge_server import MockRosbridgeServer
from src.dispatch_journal import DispatchJournal, DispatchOutcomeUnknown
from src.knowledge_retriever import KnowledgeBase
from src.task_intent_builder import TaskIntentBuilder, TaskPersistenceError


@pytest.fixture
def archive(tmp_path, monkeypatch):
    monkeypatch.setenv("SEAGENT_RESULT_DIR", str(tmp_path))
    monkeypatch.setenv("SEAGENT_ROS2_ID_DIR", str(tmp_path))
    monkeypatch.setenv("SEAGENT_DISPATCH_RECOVERY_TOKEN", "dispatch-test-token")
    kb = KnowledgeBase()
    monkeypatch.setattr(web_backend, "_shared_kb", kb)
    return TaskIntentBuilder(kb), tmp_path / "task"


@pytest.fixture
def intent():
    return {
        "schema_version": 2,
        "internal_id": "a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11",
        "task_id": "PI-20260721-001",
        "intent_id": "TI2026072101",
        "task_type": "pipeline_inspection",
        "priority": 7,
        "time": {"start": None, "end": None},
        "location": {"oilfield": None, "water_depth_m": 80.0},
        "task": {"type": "pipeline_inspection", "details": {
            "start_point": {"latitude": 20.0, "longitude": 115.0},
            "end_point": {"latitude": 20.1, "longitude": 115.2},
        }},
        "equipment": {"robot_type": "observation_rov", "payload": [], "support_vessel": {"name": None}},
        "conditions": {"runtime_validation": {"required": False, "status": "completed"}},
    }


def _bridge(task_dir, host="127.0.0.1"):
    service = SEAgentMCPBridgeService(host=host, journal=DispatchJournal(task_dir))
    service._running = True
    service.client.is_connected = Mock(return_value=True)
    service.client._ws = Mock(connected=True)
    service.client.advertise = Mock()
    return service


def _operator_client():
    client = web_backend.app.test_client()
    client.environ_base["HTTP_X_DISPATCH_RECOVERY_TOKEN"] = "dispatch-test-token"
    return client


def test_archived_but_not_sent_is_recoverable_without_a_live_session(archive, intent, monkeypatch):
    builder, task_dir = archive
    builder.persist(intent)
    bridge = _bridge(task_dir)
    monkeypatch.setattr(web_backend, "_shared_mcp_bridge", bridge)
    client = _operator_client()

    info = client.get("/api/mcp/dispatch", query_string={"intent_id": intent["intent_id"]})
    assert info.get_json()["dispatch_state"] == "PENDING"
    assert client.post("/api/mcp/dispatch", json={"intent_id": intent["intent_id"]}).status_code == 200
    bridge.client._ws.send.assert_called_once()
    record = bridge.journal.get(intent)
    assert record["state"] == "SENT"

    restarted = _bridge(task_dir)
    monkeypatch.setattr(web_backend, "_shared_mcp_bridge", restarted)
    repeated = client.post("/api/mcp/dispatch", json={"intent_id": intent["intent_id"]})
    assert repeated.get_json()["task_id"] == record["task_id"]
    restarted.client._ws.send.assert_not_called()


def test_failure_before_task_frame_keeps_same_ros_id_for_explicit_retry(archive, intent):
    builder, task_dir = archive
    builder.persist(intent)
    first = _bridge(task_dir)
    first.client.advertise.side_effect = ConnectionError("advertise failed")

    with pytest.raises(ConnectionError, match="advertise failed"):
        first.dispatch_intent(intent)
    first.client._ws.send.assert_not_called()
    record = first.journal.get(intent)
    assert record["state"] == "PENDING"

    second = _bridge(task_dir)
    assert second.dispatch_intent(intent) == record["task_id"]
    second.client._ws.send.assert_called_once()


def test_timeout_after_send_is_unknown_until_matching_fresh_gateway_telemetry(archive, intent, monkeypatch):
    builder, task_dir = archive
    builder.persist(intent)
    first = _bridge(task_dir)
    first.client._ws.send.side_effect = TimeoutError("result uncertain")

    with pytest.raises(DispatchOutcomeUnknown):
        first.dispatch_intent(intent)
    record = first.journal.get(intent)
    assert record["state"] == "UNKNOWN"
    task = SimpleNamespace(task_id=record["task_id"], task_type=record["task_type"], status=0, status_name="READY")
    stale = ROVTelemetry(received_at=(datetime.now(timezone.utc) - timedelta(seconds=60)).isoformat(), task_list=[task])
    fresh = ROVTelemetry(received_at=datetime.now(timezone.utc).isoformat(), task_list=[task])

    other_gateway = _bridge(task_dir, host="localhost")
    other_gateway.tracker.latest_telemetry = Mock(return_value=fresh)
    other_gateway.runtime_snapshot()
    assert other_gateway.journal.get(intent)["state"] == "UNKNOWN"

    restarted = _bridge(task_dir)
    with pytest.raises(DispatchOutcomeUnknown):
        restarted.dispatch_intent(intent)
    restarted.tracker.latest_telemetry = Mock(side_effect=[stale, fresh])
    restarted.runtime_snapshot()
    assert restarted.journal.get(intent)["state"] == "UNKNOWN"
    monkeypatch.setattr(web_backend, "_shared_mcp_bridge", restarted)
    receipt = web_backend.app.test_client().get("/api/mcp/dispatch", query_string={"intent_id": intent["intent_id"]})
    assert receipt.get_json()["dispatch_state"] == "CONFIRMED"
    assert restarted.journal.get(intent)["state"] == "CONFIRMED"
    assert restarted.dispatch_intent(intent) == record["task_id"]
    restarted.client._ws.send.assert_not_called()


def test_process_crash_during_socket_write_blocks_restart_resend(archive, intent, monkeypatch):
    builder, task_dir = archive
    path = builder.persist(intent)
    crash = """
import json, os, sys
from pathlib import Path
from unittest.mock import Mock
from mcp.core.bridge_service import SEAgentMCPBridgeService
from src.dispatch_journal import DispatchJournal
p = Path(sys.argv[1])
bridge = SEAgentMCPBridgeService(journal=DispatchJournal(p.parent))
bridge._running = True
bridge.client.is_connected = Mock(return_value=True)
bridge.client.advertise = Mock()
bridge.client._ws = Mock(connected=True)
bridge.client._ws.send.side_effect = lambda frame: os._exit(17)
bridge.dispatch_intent(json.loads(p.read_text()))
"""
    proc = subprocess.run([sys.executable, "-c", crash, str(task_dir / path)], timeout=15, check=False)
    assert proc.returncode == 17
    assert DispatchJournal(task_dir).get(intent)["state"] == "SENDING"

    bridge = _bridge(task_dir)
    monkeypatch.setattr(web_backend, "_shared_mcp_bridge", bridge)
    http = _operator_client()
    info = http.get("/api/mcp/dispatch", query_string={"intent_id": intent["intent_id"]})
    assert info.get_json()["dispatch_state"] == "UNKNOWN"
    assert http.post("/api/mcp/dispatch", json={"intent_id": intent["intent_id"]}).status_code == 409
    bridge.client._ws.send.assert_not_called()


def test_two_bridge_instances_contend_for_one_socket_write(archive, intent):
    builder, task_dir = archive
    builder.persist(intent)
    left, right = _bridge(task_dir), _bridge(task_dir)
    barrier = threading.Barrier(2, timeout=5)
    left.client.advertise.side_effect = right.client.advertise.side_effect = lambda *_: barrier.wait()

    def send(bridge):
        try:
            return bridge.dispatch_intent(intent)
        except DispatchOutcomeUnknown:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(send, (left, right)))
    assert left.client._ws.send.call_count + right.client._ws.send.call_count == 1
    assert sum(result is not None for result in results) == 1
    assert DispatchJournal(task_dir).get(intent)["state"] == "SENT"


def test_unregistered_and_unpublished_artifacts_cannot_be_recovered(archive, intent, monkeypatch):
    builder, task_dir = archive
    task_dir.mkdir()
    legacy = task_dir / f"task_intent_{intent['intent_id']}.json"
    legacy.write_text(json.dumps(intent))
    bridge = _bridge(task_dir)
    monkeypatch.setattr(web_backend, "_shared_mcp_bridge", bridge)
    client = _operator_client()
    query = {"intent_id": intent["intent_id"]}

    assert client.get("/api/mcp/dispatch", query_string=query).get_json()["dispatch_state"] == "UNTRACKED"
    assert client.post("/api/mcp/dispatch", json=query).status_code == 409
    legacy.unlink()
    monkeypatch.setattr("src.task_intent_builder._atomic_commit_noreplace", Mock(side_effect=OSError("link failed")))
    with pytest.raises(TaskPersistenceError, match="link failed"):
        builder.persist(intent)
    assert client.get("/api/mcp/dispatch", query_string=query).status_code == 404
    assert client.post("/api/mcp/dispatch", json=query).status_code == 404
    bridge.client._ws.send.assert_not_called()


def test_failed_archive_can_be_retried_with_a_new_business_number(archive, intent, monkeypatch):
    builder, task_dir = archive
    with monkeypatch.context() as failure:
        failure.setattr("src.task_intent_builder._atomic_commit_noreplace", Mock(side_effect=OSError("link failed")))
        with pytest.raises(TaskPersistenceError, match="link failed"):
            builder.persist(intent)
    assert DispatchJournal(task_dir).get(intent)["task_id"] is None

    updated = {**intent, "task_id": "PI-20260721-002"}
    filename = builder.persist(updated)
    assert json.loads((task_dir / filename).read_text()) == updated
    assert DispatchJournal(task_dir).get(updated)["state"] == "PENDING"


def test_planning_only_artifact_does_not_send_on_confirm_or_recovery(archive, intent, monkeypatch):
    builder, task_dir = archive
    intent["conditions"]["runtime_validation"] = {"required": True, "status": "pending_runtime_validation"}
    builder.persist(intent)
    bridge = _bridge(task_dir)
    monkeypatch.setattr(web_backend, "_shared_mcp_bridge", bridge)
    manager = SimpleNamespace(phase="done", final_result=intent)
    client = _operator_client()
    assert web_backend._dispatch_ros2_on_done_transition(manager, "confirming")["state"] == "DEFERRED"
    response = client.post("/api/mcp/dispatch", json={"intent_id": intent["intent_id"]})
    assert response.status_code == 409
    assert response.get_json()["dispatch_state"] == "DEFERRED"
    bridge.client._ws.send.assert_not_called()


def test_stale_validation_blocks_retry_by_archive_and_by_restored_session(archive, intent, monkeypatch):
    builder, task_dir = archive
    intent["conditions"]["validation"] = {"state_snapshot": {
        "unit_id": "OBSROV-75-001", "status_ref": "OBSROV-75-001", "state_version": 1,
    }}
    builder.persist(intent)
    bridge = _bridge(task_dir)
    monkeypatch.setattr(web_backend, "_shared_mcp_bridge", bridge)
    monkeypatch.setattr(web_backend._shared_kb, "get_unit_state_snapshot", Mock(return_value={
        "status_ref": "OBSROV-75-001", "state_version": 2,
    }))
    monkeypatch.setattr(web_backend, "get_or_create_manager", Mock(return_value=SimpleNamespace(
        phase="done", final_result=intent,
    )))
    client = _operator_client()

    for reference in ({"intent_id": intent["intent_id"]}, {"session_id": "restored-draft"}):
        response = client.post("/api/mcp/dispatch", json=reference)
        assert response.status_code == 409
        assert response.get_json()["dispatch_state"] == "PENDING"
        assert "遥测已变更" in response.get_json()["msg"]
    bridge.client._ws.send.assert_not_called()


def test_unchanged_but_expired_telemetry_blocks_explicit_recovery(archive, intent, monkeypatch):
    builder, task_dir = archive
    snapshot = {"unit_id": "OBSROV-75-001", "status_ref": "OBSROV-75-001", "state_version": 1,
                "updated_at": "2000-01-01T10:00:00+08:00"}
    intent["conditions"]["validation"] = {"state_snapshot": snapshot}
    builder.persist(intent)
    bridge = _bridge(task_dir)
    monkeypatch.setattr(web_backend, "_shared_mcp_bridge", bridge)
    monkeypatch.setattr(web_backend._shared_kb, "get_unit_state_snapshot", Mock(return_value=snapshot.copy()))

    response = _operator_client().post("/api/mcp/dispatch", json={"intent_id": intent["intent_id"]})

    assert response.status_code == 409
    assert "遥测已过期" in response.get_json()["msg"]
    bridge.client._ws.send.assert_not_called()


def test_archive_id_alone_cannot_authorize_a_send(archive, intent, monkeypatch):
    builder, task_dir = archive
    builder.persist(intent)
    bridge = _bridge(task_dir)
    monkeypatch.setattr(web_backend, "_shared_mcp_bridge", bridge)
    client = web_backend.app.test_client()
    query = {"intent_id": intent["intent_id"]}

    assert client.get("/api/mcp/dispatch", query_string=query).status_code == 200
    assert client.post("/api/mcp/dispatch", json=query).status_code == 403
    assert _operator_client().post("/api/mcp/dispatch", json=query,
                                   headers={"X-Dispatch-Recovery-Token": "wrong-token"}).status_code == 403
    bridge.client._ws.send.assert_not_called()


def test_loopback_gateway_observes_one_task_frame_across_bridge_restart(archive, intent):
    builder, task_dir = archive
    builder.persist(intent)
    gateway = MockRosbridgeServer(port=0)
    gateway.start()
    try:
        with SEAgentMCPBridgeService(port=gateway.port, journal=DispatchJournal(task_dir)) as first:
            task_id = first.dispatch_intent(intent)
            deadline = monotonic() + 5.0
            while first.journal.get(intent)["state"] != "CONFIRMED" and monotonic() < deadline:
                first.runtime_snapshot()
                sleep(0.05)
            assert first.journal.get(intent)["state"] == "CONFIRMED"

        with SEAgentMCPBridgeService(port=gateway.port, journal=DispatchJournal(task_dir)) as restarted:
            assert restarted.dispatch_intent(intent) == task_id

        task_frames = [frame for frame in gateway.get_received_publishes()
                       if frame["payload"].get("task_id") == task_id]
        assert len(task_frames) == 1
    finally:
        gateway.stop()
