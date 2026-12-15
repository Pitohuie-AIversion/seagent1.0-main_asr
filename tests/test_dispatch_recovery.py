"""Publish and dispatch fault drills using a private archive and a fake socket."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
import errno
from hashlib import sha256
import json
import os
import sqlite3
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
from src.dispatch_journal import DispatchJournal, DispatchOutcomeUnknown, DispatchStateError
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
    service = SEAgentMCPBridgeService(host=host, port=9091, journal=DispatchJournal(task_dir))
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
    assert DispatchJournal(task_dir).get(intent) is None

    updated = {**intent, "task_id": "PI-20260721-002"}
    filename = builder.persist(updated)
    assert json.loads((task_dir / filename).read_text()) == updated
    assert DispatchJournal(task_dir).get(updated)["state"] == "PENDING"


@pytest.mark.parametrize("sync_target", ["file", "directory"])
def test_archive_sync_failure_requires_review_and_cannot_send(archive, intent, monkeypatch, sync_target):
    builder, task_dir = archive
    official = task_dir / f"task_intent_{intent['intent_id']}.json"
    target = official if sync_target == "file" else task_dir
    real_fsync = os.fsync

    def fail_after_link(fd):
        if official.exists() and os.path.samestat(os.fstat(fd), target.stat()):
            raise OSError(errno.EIO, "injected final archive sync failure")
        return real_fsync(fd)

    with monkeypatch.context() as failure:
        failure.setattr(os, "fsync", fail_after_link)
        with pytest.raises(TaskPersistenceError, match="fsync failed"):
            builder.persist(intent)

    assert json.loads(official.read_text()) == intent
    bridge = _bridge(task_dir)
    monkeypatch.setattr(web_backend, "_shared_mcp_bridge", bridge)
    client = _operator_client()
    reference = {"intent_id": intent["intent_id"]}
    assert client.get("/api/mcp/dispatch", query_string=reference).get_json()["dispatch_state"] == "UNTRACKED"
    retry = client.post("/api/mcp/dispatch", json=reference)
    assert retry.status_code == 409
    assert retry.get_json()["dispatch_state"] == "UNTRACKED"
    with pytest.raises(DispatchStateError):
        bridge.dispatch_intent(intent)
    bridge.client._ws.send.assert_not_called()
    assert bridge.journal.records() == []


def test_process_exit_after_link_leaves_archive_for_review(archive, intent, monkeypatch):
    _, task_dir = archive
    crash = """
import json, os, sys
import src.task_intent_builder as archive
from src.knowledge_retriever import KnowledgeBase
link = archive._atomic_commit_noreplace
def link_and_exit(*paths):
    link(*paths)
    os._exit(17)
archive._atomic_commit_noreplace = link_and_exit
archive.TaskIntentBuilder(KnowledgeBase()).persist(json.loads(sys.argv[1]))
"""
    process = subprocess.run([sys.executable, "-c", crash, json.dumps(intent)], timeout=15, check=False)
    assert process.returncode == 17

    bridge = _bridge(task_dir)
    monkeypatch.setattr(web_backend, "_shared_mcp_bridge", bridge)
    client = _operator_client()
    reference = {"intent_id": intent["intent_id"]}
    query = client.get("/api/mcp/dispatch", query_string=reference)
    assert query.status_code == 200
    assert query.get_json()["dispatch_state"] == "UNTRACKED"
    assert client.post("/api/mcp/dispatch", json=reference).status_code == 409
    bridge.client._ws.send.assert_not_called()


@pytest.mark.parametrize("legacy_state", ["PENDING", "SENT", "UNKNOWN"])
def test_existing_p3_journal_keeps_receipts_and_requires_review_for_pending(archive, intent, monkeypatch, legacy_state):
    _, task_dir = archive
    task_dir.mkdir()
    (task_dir / f"task_intent_{intent['intent_id']}.json").write_text(json.dumps(intent))
    canonical = json.dumps(intent, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    digest = sha256(canonical.encode()).hexdigest()
    task_id = 0x80001
    with closing(sqlite3.connect(task_dir / ".dispatch.sqlite3")) as db, db:
        db.execute("""CREATE TABLE dispatch (
            intent_id TEXT PRIMARY KEY, digest TEXT NOT NULL, task_id INTEGER UNIQUE,
            task_type INTEGER, gateway TEXT, state TEXT NOT NULL, updated_at TEXT NOT NULL, error TEXT
        )""")
        db.execute("INSERT INTO dispatch VALUES (?, ?, ?, 1, 'ws://127.0.0.1:9091', ?, ?, NULL)",
                   (intent["intent_id"], digest, task_id, legacy_state, "2026-08-31T02:00:00+00:00"))

    bridge = _bridge(task_dir)
    monkeypatch.setattr(web_backend, "_shared_mcp_bridge", bridge)
    client = _operator_client()
    reference = {"intent_id": intent["intent_id"]}
    expected = "UNTRACKED" if legacy_state == "PENDING" else legacy_state
    info = client.get("/api/mcp/dispatch", query_string=reference)
    assert info.get_json()["dispatch_state"] == expected
    retry = client.post("/api/mcp/dispatch", json=reference)
    assert retry.status_code == (200 if legacy_state == "SENT" else 409)
    assert retry.get_json()["dispatch_state"] == expected
    if legacy_state == "SENT":
        assert retry.get_json()["task_id"] == task_id
    if legacy_state == "PENDING":
        with pytest.raises(DispatchStateError, match="归档确认"):
            bridge.dispatch_intent(intent)
    bridge.client._ws.send.assert_not_called()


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
    auto = web_backend._dispatch_ros2_on_done_transition(
        SimpleNamespace(phase="done", final_result=intent), "confirming")
    assert auto["state"] == "PENDING"
    assert "遥测已变更" in auto["error"]
    bridge.client._ws.send.assert_not_called()


def test_unchanged_but_expired_telemetry_blocks_auto_and_recovery(archive, intent, monkeypatch):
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
    auto = web_backend._dispatch_ros2_on_done_transition(
        SimpleNamespace(phase="done", final_result=intent), "confirming")
    assert auto["state"] == "PENDING"
    assert "遥测已过期" in auto["error"]
    bridge.client._ws.send.assert_not_called()


def test_expired_task_window_blocks_auto_and_recovery(archive, intent, monkeypatch):
    builder, task_dir = archive
    intent["time"]["end"] = "2026-08-31T10:00:00+08:00"
    builder.persist(intent)
    bridge = _bridge(task_dir)
    monkeypatch.setattr(web_backend, "_shared_mcp_bridge", bridge)
    now = datetime.fromisoformat(intent["time"]["end"])
    monkeypatch.setattr(web_backend, "get_simulated_time", lambda: SimpleNamespace(get_current_time=lambda: now))

    auto = web_backend._dispatch_ros2_on_done_transition(
        SimpleNamespace(phase="done", final_result=intent), "confirming")
    assert auto["state"] == "PENDING"
    assert "时间窗口已经结束" in auto["error"]
    retry = _operator_client().post("/api/mcp/dispatch", json={"intent_id": intent["intent_id"]})
    assert retry.status_code == 409
    assert "时间窗口已经结束" in retry.get_json()["msg"]
    bridge.client._ws.send.assert_not_called()


@pytest.mark.parametrize("automatic", [True, False], ids=["auto", "retry"])
def test_checks_freshness_after_transport_preflight(archive, intent, monkeypatch, automatic):
    builder, task_dir = archive
    snapshot = {"unit_id": "OBSROV-75-001", "status_ref": "OBSROV-75-001", "state_version": 1,
                "updated_at": "2026-08-31T10:00:00+08:00"}
    intent["conditions"]["validation"] = {"state_snapshot": snapshot}
    builder.persist(intent)
    bridge = _bridge(task_dir)
    monkeypatch.setattr(web_backend, "_shared_mcp_bridge", bridge)
    get_snapshot = Mock(return_value=snapshot.copy())
    monkeypatch.setattr(web_backend._shared_kb, "get_unit_state_snapshot", get_snapshot)
    now = datetime.fromisoformat("2026-08-31T10:00:05+08:00")
    monkeypatch.setattr(web_backend, "get_simulated_time", lambda: SimpleNamespace(get_current_time=lambda: now))
    bridge.client.advertise.side_effect = lambda *args: setattr(
        get_snapshot, "return_value", {**snapshot, "state_version": 2})
    if automatic:
        result = web_backend._dispatch_ros2_on_done_transition(
            SimpleNamespace(phase="done", final_result=intent), "confirming")
        assert result["state"] == "PENDING"
        assert "遥测已变更" in result["error"]
    else:
        result = _operator_client().post("/api/mcp/dispatch", json={"intent_id": intent["intent_id"]})
        assert result.status_code == 409
        assert result.get_json()["dispatch_state"] == "PENDING"
        assert "遥测已变更" in result.get_json()["msg"]
    bridge.client.advertise.assert_called_once()
    bridge.client._ws.send.assert_not_called()
    assert bridge.journal.get(intent)["state"] == "PENDING"


def test_fresh_confirmed_archive_is_sent_once_automatically(archive, intent, monkeypatch):
    builder, task_dir = archive
    builder.persist(intent)
    bridge = _bridge(task_dir)
    monkeypatch.setattr(web_backend, "_shared_mcp_bridge", bridge)
    manager = SimpleNamespace(phase="done", final_result=intent)

    automatic = web_backend._dispatch_ros2_on_done_transition(manager, "confirming")
    assert automatic["state"] == "SENT"
    retry = _operator_client().post("/api/mcp/dispatch", json={"intent_id": intent["intent_id"]})
    assert retry.status_code == 200
    assert retry.get_json()["task_id"] == automatic["task_id"]
    bridge.client._ws.send.assert_called_once()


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


def _scheduled_archive(archive, intent, monkeypatch):
    builder, task_dir = archive
    intent["time"] = {"start": "2026-08-31T10:00:00+08:00", "end": "2026-08-31T12:00:00+08:00"}
    intent["conditions"]["runtime_validation"] = {
        "required": True, "status": "pending_runtime_validation",
        "task_state": {"equipment_unit_id": "OBSROV-75-001"},
    }
    builder.persist(intent)
    bridge = _bridge(task_dir)
    monkeypatch.setattr(web_backend, "_shared_mcp_bridge", bridge)
    clock = SimpleNamespace(get_current_time=Mock())
    monkeypatch.setattr(web_backend, "get_simulated_time", lambda: clock)
    client = _operator_client()
    reference = {"intent_id": intent["intent_id"]}
    return bridge, clock, client, reference


def test_future_archive_requires_explicit_recheck_at_start(archive, intent, monkeypatch):
    bridge, clock, client, ref = _scheduled_archive(archive, intent, monkeypatch)
    clock.get_current_time.return_value = datetime.fromisoformat("2026-08-31T09:59:59+08:00")
    auto = web_backend._dispatch_ros2_on_done_transition(
        SimpleNamespace(phase="done", final_result=intent), "confirming")
    assert auto["state"] == "SCHEDULED"
    assert client.post("/api/mcp/dispatch", json=ref).get_json()["dispatch_state"] == "SCHEDULED"
    bridge.client._ws.send.assert_not_called()

    clock.get_current_time.return_value += timedelta(seconds=1)
    status = client.get("/api/mcp/dispatch", query_string=ref).get_json()
    assert status["dispatch_state"] == "DEFERRED"
    assert client.post("/api/mcp/dispatch", json=ref).status_code == 409
    monkeypatch.setattr(web_backend, "review_scheduled", Mock(return_value={"risk_token": None, "review": {}}))
    ref["expected_confirmation_token"] = status["confirmation_token"]
    response = client.post("/api/mcp/dispatch", json=ref)
    assert response.status_code == 200, response.get_json()
    assert web_backend.review_scheduled.call_count == 2
    bridge.client._ws.send.assert_called_once()
    assert client.post("/api/mcp/dispatch", json=ref).get_json()["task_id"] == response.get_json()["task_id"]
    bridge.client._ws.send.assert_called_once()


def test_soft_risk_acknowledgement_is_separate_and_expires_with_changed_evidence(archive, intent, monkeypatch):
    bridge, clock, client, ref = _scheduled_archive(archive, intent, monkeypatch)
    clock.get_current_time.return_value = datetime.fromisoformat("2026-08-31T10:30:00+08:00")
    ref["expected_confirmation_token"] = client.get("/api/mcp/dispatch", query_string=ref).get_json()["confirmation_token"]
    review = Mock(return_value={"risk_token": "risk-a", "review": {"version": 1}})
    monkeypatch.setattr(web_backend, "review_scheduled", review)
    blocked = client.post("/api/mcp/dispatch", json=ref)
    assert blocked.status_code == 409
    assert blocked.get_json()["ros2_dispatch"]["risk_token"] == "risk-a"
    acknowledged = client.post("/api/mcp/execution-review", json={**ref, "acknowledge_risk_token": "risk-a"})
    assert acknowledged.get_json()["acknowledged"] is True
    bridge.client._ws.send.assert_not_called()
    review.return_value = {"risk_token": "risk-b", "review": {"version": 2}}
    assert client.post("/api/mcp/dispatch", json=ref).get_json()["ros2_dispatch"]["risk_token"] == "risk-b"
    bridge.client._ws.send.assert_not_called()
    accepted = client.post("/api/mcp/execution-review", json={**ref, "acknowledge_risk_token": "risk-b"})
    assert accepted.get_json()["acknowledged"] is True
    assert client.post("/api/mcp/dispatch", json=ref).status_code == 200
    bridge.client._ws.send.assert_called_once()


def test_pending_pause_and_cancel_survive_bridge_restart(archive, intent, monkeypatch):
    builder, task_dir = archive
    builder.persist(intent)
    bridge = _bridge(task_dir)
    monkeypatch.setattr(web_backend, "_shared_mcp_bridge", bridge)
    client = _operator_client()
    ref = {"intent_id": intent["intent_id"]}
    ref["expected_confirmation_token"] = client.get("/api/mcp/dispatch", query_string=ref).get_json()["confirmation_token"]

    paused = client.post("/api/mcp/execution-control", json={**ref, "action": "pause"})
    assert paused.get_json()["outcome"] == "not_sent"
    restarted = _bridge(task_dir)
    monkeypatch.setattr(web_backend, "_shared_mcp_bridge", restarted)
    assert client.post("/api/mcp/dispatch", json=ref).status_code == 409
    assert client.post("/api/mcp/execution-control", json={**ref, "action": "resume"}).status_code == 200
    assert client.post("/api/mcp/execution-control", json={**ref, "action": "cancel"}).status_code == 200
    assert client.post("/api/mcp/execution-control", json={**ref, "action": "resume"}).status_code == 409
    assert client.post("/api/mcp/dispatch", json=ref).status_code == 409
    restarted.client._ws.send.assert_not_called()


def test_control_receipt_is_reused_and_uncertain_control_is_not_reissued(archive, intent, monkeypatch):
    from mcp.core.rosbridge_client import TaskType

    builder, task_dir = archive
    builder.persist(intent)
    bridge = _bridge(task_dir)
    first_task_id = bridge.dispatch_intent(intent)
    monkeypatch.setattr(web_backend, "_shared_mcp_bridge", bridge)
    client = _operator_client()
    ref = {"intent_id": intent["intent_id"]}
    ref["expected_confirmation_token"] = client.get("/api/mcp/dispatch", query_string=ref).get_json()["confirmation_token"]
    pause = client.post("/api/mcp/execution-control", json={**ref, "action": "pause"})
    assert pause.status_code == 200, pause.get_json()
    restarted = _bridge(task_dir)
    monkeypatch.setattr(web_backend, "_shared_mcp_bridge", restarted)
    assert client.post("/api/mcp/execution-control", json={**ref, "action": "pause"}).get_json() == pause.get_json()
    restarted.client._ws.send.assert_not_called()
    command = json.loads(bridge.client._ws.send.call_args.args[0])["msg"]
    assert command["task_type"] == TaskType.TASK_MANAGE
    assert command["params"][1] == first_task_id

    restarted.client._ws.send.side_effect = TimeoutError("injected uncertain control")
    stopped = client.post("/api/mcp/execution-control", json={**ref, "action": "stop"})
    assert stopped.status_code == 409 and stopped.get_json()["outcome"] == "unknown"
    next_bridge = _bridge(task_dir)
    monkeypatch.setattr(web_backend, "_shared_mcp_bridge", next_bridge)
    assert client.post("/api/mcp/execution-control", json={**ref, "action": "stop"}).get_json()["outcome"] == "unknown"
    next_bridge.client._ws.send.assert_not_called()


def test_real_gateway_requires_independent_operator_credential(archive, intent, monkeypatch):
    import shutil
    from src.simulated_time import get_current_datetime, system_clock_scope

    builder, task_dir = archive
    kb = web_backend._shared_kb
    kb.state_info.state_file = task_dir.parent / "state.yaml"
    shutil.copy2("config/state.yaml", kb.state_info.state_file)
    with system_clock_scope(True):
        sample = {"source": "fixture-collector", "observed_at": get_current_datetime().isoformat()}
        kb.state_info.set_status("OBSROV-75-001", {"overall_status": "available", "is_online": True},
                                 trusted_ros=True, observation={**sample, "group": "device"})
        kb.state_info.set_status("OBSROV-75-001", {"water_current_velocity": 0.3, "water_turbidity": 4},
                                 trusted_ros=True, observation={**sample, "group": "environment"})
        snapshot = kb.get_unit_state_snapshot("OBSROV-75-001")
    intent["conditions"]["validation"] = {"state_snapshot": snapshot}
    builder.persist(intent)
    bridge = SEAgentMCPBridgeService(port=9090, journal=DispatchJournal(task_dir))
    bridge._running = True
    bridge.client.is_connected = Mock(return_value=True)
    bridge.client._ws = Mock(connected=True)
    bridge.client.advertise = Mock()
    monkeypatch.setattr(web_backend, "_shared_mcp_bridge", bridge)
    monkeypatch.delenv("SEAGENT_ROS_OPERATOR_TOKEN", raising=False)
    ref = {"intent_id": intent["intent_id"]}
    assert _operator_client().post("/api/mcp/dispatch", json=ref).status_code == 403
    monkeypatch.setenv("SEAGENT_ROS_OPERATOR_TOKEN", "fixture-ros-operator")
    assert _operator_client().post("/api/mcp/dispatch", json=ref).status_code == 403
    bridge.client._ws.send.assert_not_called()
    assert _operator_client().post("/api/mcp/dispatch", json=ref,
        headers={"X-ROS-Operator-Token": "fixture-ros-operator"}).status_code == 200
    bridge.client._ws.send.assert_called_once()


@pytest.mark.parametrize(("legacy_action", "control_action"), [
    ("suspend", "pause"), ("resume", "resume"), ("delete", "cancel"),
])
def test_live_legacy_task_control_requires_archived_work_order(archive, intent, monkeypatch, legacy_action, control_action):
    builder, task_dir = archive
    builder.persist(intent)
    bridge = _bridge(task_dir)
    task_id = bridge.dispatch_intent(intent)
    bridge.client._ws.send.reset_mock()
    monkeypatch.setattr(web_backend, "_shared_mcp_bridge", bridge)
    monkeypatch.setenv("SEAGENT_ROS_SITE_MODE", "real")
    monkeypatch.setenv("SEAGENT_ROS_OPERATOR_TOKEN", "fixture-ros-operator")
    client = _operator_client()
    headers = {"X-ROS-Operator-Token": "fixture-ros-operator"}

    response = client.post("/api/mcp/task-manage", json={"action": legacy_action, "task_id": task_id}, headers=headers)
    assert response.status_code == 409
    assert response.get_json()["control_endpoint"] == "/api/mcp/execution-control"
    bridge.client._ws.send.assert_not_called()

    ref = {"intent_id": intent["intent_id"]}
    summary = client.get("/api/mcp/dispatch", query_string=ref, headers=headers).get_json()
    ref["expected_confirmation_token"] = summary["confirmation_token"]
    response = client.post("/api/mcp/execution-control", json={**ref, "action": control_action}, headers=headers)
    assert response.status_code == 200, response.get_json()
    assert bridge.journal.control_record(intent)["outcome"] == "transmitted"
    bridge.client._ws.send.assert_called_once()
    assert json.loads(bridge.client._ws.send.call_args.args[0])["msg"]["params"][1] == task_id


@pytest.mark.parametrize("changed", ["telemetry", "deadline"])
def test_last_state_check_runs_after_contended_journal_claim(archive, intent, monkeypatch, changed):
    from src.ros_execution import validate_current_intent

    builder, task_dir = archive
    unit = "OBSROV-75-001"
    now = datetime.fromisoformat("2026-08-31T10:00:02+08:00")
    clock = Mock(return_value=now)
    intent["time"]["end"] = (now + timedelta(seconds=1)).isoformat()
    old = {"unit_id": unit, "status_ref": unit, "state_version": 1, "updated_at": now.isoformat()}
    intent["conditions"]["validation"] = {"state_snapshot": old.copy()}
    builder.persist(intent)
    bridge = _bridge(task_dir)
    before_advertise_returns, lock_is_held, reached_claim = (threading.Event() for _ in range(3))
    snapshot = Mock(return_value=old.copy())
    monkeypatch.setattr(web_backend._shared_kb, "get_unit_state_snapshot", snapshot)

    def advertise(*_):
        before_advertise_returns.set()
        assert lock_is_held.wait(3)

    begin = bridge.journal.begin

    def observe_claim(*args, **kwargs):
        reached_claim.set()
        return begin(*args, **kwargs)

    bridge.client.advertise.side_effect = advertise
    monkeypatch.setattr(bridge.journal, "begin", observe_claim)
    with ThreadPoolExecutor(max_workers=1) as pool, closing(sqlite3.connect(bridge.journal.path)) as db:
        send = pool.submit(bridge.dispatch_intent, intent, validate_before_send=lambda original: validate_current_intent(
            original, web_backend._shared_kb, clock()))
        assert before_advertise_returns.wait(3)
        db.execute("BEGIN IMMEDIATE")
        try:
            lock_is_held.set()
            assert reached_claim.wait(3)
            snapshot.assert_not_called()
            if changed == "telemetry":
                snapshot.return_value = {**old, "state_version": 2}
            else:
                clock.return_value = now + timedelta(seconds=2)
        finally:
            db.rollback()
        with pytest.raises(DispatchStateError, match="遥测已变更|时间窗口已经结束"):
            send.result(timeout=4)
    bridge.client._ws.send.assert_not_called()
    assert bridge.journal.get(intent)["state"] == "PENDING"


def test_receipt_requires_complete_telemetry_received_after_claim(archive, intent):
    from mcp.mock.mock_rosbridge_server import _make_sys_status

    builder, task_dir = archive
    builder.persist(intent)
    bridge = _bridge(task_dir)
    old_time = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
    bridge.client._ws.send.side_effect = TimeoutError("no socket receipt")
    with pytest.raises(DispatchOutcomeUnknown):
        bridge.dispatch_intent(intent)
    entry = bridge.journal.get(intent)
    task = {"task_id": entry["task_id"], "task_type": entry["task_type"]}
    bridge.tracker._on_sys_status(_make_sys_status([{"task": task}]))
    bridge.refresh_dispatch_evidence()
    assert bridge.journal.get(intent)["state"] == "UNKNOWN"

    bridge.tracker._on_sys_status(_make_sys_status([{"task": task, "status": 3}]))
    bridge.tracker.latest_telemetry().received_at = old_time
    bridge.refresh_dispatch_evidence()
    assert bridge.journal.get(intent)["state"] == "UNKNOWN"

    bridge.tracker._on_sys_status(_make_sys_status([{"task": task, "status": 3}]))
    bridge.refresh_dispatch_evidence()
    assert bridge.journal.get(intent)["state"] == "CONFIRMED"


def test_control_preflight_failure_is_retryable_without_creating_unknown_record(archive, intent, monkeypatch):
    builder, task_dir = archive
    builder.persist(intent)
    bridge = _bridge(task_dir)
    bridge.dispatch_intent(intent)
    bridge.client._ws.send.reset_mock()
    monkeypatch.setattr(web_backend, "_shared_mcp_bridge", bridge)
    client = _operator_client()
    ref = {"intent_id": intent["intent_id"]}
    ref["expected_confirmation_token"] = client.get("/api/mcp/dispatch", query_string=ref).json["confirmation_token"]
    bridge.client.advertise.side_effect = ConnectionError("typesupport unavailable")
    failed = client.post("/api/mcp/execution-control", json={**ref, "action": "pause"})
    assert failed.status_code == 503
    assert failed.json["outcome"] == "not_sent"
    assert bridge.journal.control_record(intent) is None
    bridge.client._ws.send.assert_not_called()

    bridge.client.advertise.side_effect = None
    response = client.post("/api/mcp/execution-control", json={**ref, "action": "pause"})
    assert response.status_code == 200 and response.json["outcome"] == "transmitted"
    bridge.client._ws.send.assert_called_once()


@pytest.mark.parametrize("interruption", ["unknown", "sending"])
def test_verified_control_review_can_release_an_unknown_attempt(archive, intent, monkeypatch, interruption):
    from mcp.mock.mock_rosbridge_server import _make_sys_status

    builder, task_dir = archive
    builder.persist(intent)
    first = _bridge(task_dir)
    task_id = first.dispatch_intent(intent)
    if interruption == "sending":
        first.journal.begin_control(intent, "pause", 0x800FF)
    else:
        first.client._ws.send.side_effect = TimeoutError("control write interrupted")
        with pytest.raises(DispatchOutcomeUnknown):
            first.control_archived_task(intent, "pause")
    restarted = _bridge(task_dir)
    monkeypatch.setattr(web_backend, "_shared_mcp_bridge", restarted)
    client = _operator_client()
    ref = {"intent_id": intent["intent_id"]}
    receipt = client.get("/api/mcp/dispatch", query_string=ref).json
    assert receipt["control_receipt"]["outcome"] == "unknown"
    ref["expected_confirmation_token"] = receipt["confirmation_token"]
    assert client.post("/api/mcp/execution-control", json={**ref, "action": "pause"}).status_code == 409

    check = {**ref, "expected_control_token": receipt["control_receipt"]["verification_token"],
             "verdict": "not_applied", "evidence": "端侧台架日志确认原控制编号未接收"}
    assert client.post("/api/mcp/execution-control/reconcile", json=check).status_code == 409
    row = {"task": {"task_id": task_id, "task_type": first.journal.get(intent)["task_type"]}, "status": 3}
    restarted.tracker._on_sys_status(_make_sys_status([row]))
    assert client.post("/api/mcp/execution-control/reconcile",
                       json={**check, "expected_control_token": "stale"}).status_code == 409
    accepted = client.post("/api/mcp/execution-control/reconcile", json=check)
    assert accepted.status_code == 200 and accepted.json["outcome"] == "not_applied"
    restarted.client._ws.send.assert_not_called()
    assert client.post("/api/mcp/execution-control", json={**ref, "action": "pause"}).status_code == 200
    restarted.client._ws.send.assert_called_once()
    with closing(sqlite3.connect(restarted.journal.path)) as db:
        assert db.execute("SELECT verdict FROM dispatch_control_reviews").fetchone() == ("not_applied",)


def test_real_clock_and_trusted_telemetry_are_independent_of_simulation(archive, monkeypatch):
    import shutil
    from src.exceptions import StateSnapshotValidationError
    from src.simulated_time import system_clock_scope

    _, task_dir = archive
    monkeypatch.setenv("SEAGENT_ROS_SITE_MODE", "real")
    monkeypatch.setenv("SEAGENT_OFFLINE_MOCK", "1")
    monkeypatch.setenv("SEAGENT_ROS_OPERATOR_TOKEN", "operator-fixture")
    monkeypatch.setenv("SEAGENT_ROS_TELEMETRY_TOKEN", "telemetry-fixture")
    clock = Mock()
    clock.get_current_time.return_value = datetime.fromisoformat("2000-01-01T12:00:00+08:00")
    monkeypatch.setattr(web_backend, "get_simulated_time", lambda: clock)
    kb = web_backend._shared_kb
    kb.state_info.state_file = task_dir.parent / "state.yaml"
    shutil.copy2("config/state.yaml", kb.state_info.state_file)
    client = web_backend.app.test_client()
    operator = {"X-ROS-Operator-Token": "operator-fixture"}
    assert client.post("/api/time/set", json={"time": "2000-01-01T12:00:00+08:00"}, headers=operator).status_code == 403
    current = datetime.fromisoformat(client.get("/api/time/current").json["current_time"])
    assert abs((current - datetime.now(timezone.utc)).total_seconds()) < 10
    clock.set_current_time.assert_not_called()
    unit = "OBSROV-75-001"
    kb.state_info.set_status(unit, {"water_current_velocity": 9, "_telemetry_source": "registered_ros_ingress"})
    with system_clock_scope(True), pytest.raises(StateSnapshotValidationError, match="受信 ROS 遥测"):
        kb.get_unit_state_snapshot(unit)
    request = {"robot_name": unit, "params": {"water_turbidity": 4}}
    assert client.post("/api/robot/set-state-info", json=request, headers=operator).status_code == 403
    state = client.post("/api/robot/set-state-info", json=request,
                        headers={"X-ROS-Telemetry-Token": "telemetry-fixture"})
    assert state.status_code == 200
    with system_clock_scope(True):
        snapshot = kb.get_unit_state_snapshot(unit)
    assert snapshot["state"].get("water_current_velocity") != 9
    trusted = datetime.fromisoformat(snapshot["updated_at"])
    assert abs((trusted - datetime.now(timezone.utc)).total_seconds()) < 10


def _schedule_review_event(intent, now):
    intent["time"] = {"start": now.isoformat(), "end": (now + timedelta(minutes=30)).isoformat()}
    intent["conditions"]["runtime_validation"] = {
        "required": True, "status": "pending_runtime_validation", "task_state": {"equipment_unit_id": "OBSROV-75-001"},
    }


def test_due_review_event_is_durable_and_consumable(archive, intent, monkeypatch):
    from src.review_events import scan_due_reviews

    builder, task_dir = archive
    now = datetime.fromisoformat("2026-07-21T10:00:00+08:00")
    _schedule_review_event(intent, now)
    builder.persist(intent)
    journal = DispatchJournal(task_dir)
    assert scan_due_reviews(journal, builder.kb.task_schemas, now - timedelta(seconds=1)) == 0
    assert scan_due_reviews(journal, builder.kb.task_schemas, now) == 1
    assert scan_due_reviews(DispatchJournal(task_dir), builder.kb.task_schemas, now) == 0
    assert journal.get(intent)["state"] == "PENDING"
    assert journal.get(intent)["task_id"] is None

    monkeypatch.setattr(web_backend, "_shared_mcp_bridge", None)
    monkeypatch.setattr(web_backend, "_execution_now", lambda: now)
    url = "/api/mcp/execution-review-events"
    assert web_backend.app.test_client().get(url).status_code == 403
    client = _operator_client()
    response = client.get(url).get_json()
    event, = response["events"]
    assert event["intent_id"] == intent["intent_id"]
    assert datetime.fromisoformat(event["scheduled_for"]) == now
    assert event["review_url"] == f"/dashboard?intent_id={intent['intent_id']}"
    assert "confirmation_token" not in event
    assert client.get(url, query_string={"after_id": response["next_cursor"]}).json["events"] == []
    assert client.get(url, query_string={"after_id": "-1"}).status_code == 400
    journal.control_pending(intent, "cancel")
    assert client.get(url).json["events"] == []


@pytest.mark.parametrize("scenario", ["expired", "cancelled", "paused", "unconfirmed", "tampered", "immediate"])
def test_due_review_scan_ignores_ineligible_orders(archive, intent, scenario):
    from src.review_events import scan_due_reviews

    builder, task_dir = archive
    due = datetime.fromisoformat("2026-07-21T10:00:00+08:00")
    now = due + timedelta(minutes=30) if scenario == "expired" else due
    if scenario != "immediate":
        _schedule_review_event(intent, due)
    persisted = task_dir / builder.persist(intent)
    journal = DispatchJournal(task_dir)
    if scenario in {"cancelled", "paused"}:
        journal.control_pending(intent, {"cancelled": "cancel", "paused": "pause"}[scenario])
    elif scenario == "unconfirmed":
        with closing(sqlite3.connect(journal.path)) as db, db:
            db.execute("DELETE FROM dispatch_archives")
    elif scenario == "tampered":
        persisted.write_text(json.dumps({**intent, "priority": 1}))
    assert scan_due_reviews(journal, builder.kb.task_schemas, now) == 0
    assert journal.review_events(now) == []


def test_simultaneous_review_event_scans_emit_once(archive, intent):
    from src.review_events import scan_due_reviews

    builder, task_dir = archive
    now = datetime.fromisoformat("2026-07-21T10:00:00+08:00")
    _schedule_review_event(intent, now)
    builder.persist(intent)
    with ThreadPoolExecutor(max_workers=4) as executor:
        runs = [executor.submit(scan_due_reviews, DispatchJournal(task_dir), builder.kb.task_schemas, now) for _ in range(4)]
    assert sum(run.result() for run in runs) == 1
    assert len(DispatchJournal(task_dir).review_events(now)) == 1


def test_review_worker_finds_due_order_without_a_request(archive, intent):
    from src.review_events import review_event_worker, scan_due_reviews

    builder, task_dir = archive
    now = datetime.fromisoformat("2026-07-21T10:00:00+08:00")
    _schedule_review_event(intent, now)
    builder.persist(intent)
    journal = DispatchJournal(task_dir)
    finished = threading.Event()

    def scan():
        created = scan_due_reviews(journal, builder.kb.task_schemas, now)
        finished.set()
        return created

    with review_event_worker(scan):
        assert finished.wait(5)
    assert len(journal.review_events(now)) == 1
    assert journal.review_events(now + timedelta(minutes=30)) == []
    assert journal.get(intent)["task_id"] is None


def test_resume_allows_first_review_reminder_after_start(archive, intent):
    from src.review_events import scan_due_reviews

    builder, task_dir = archive
    now = datetime.fromisoformat("2026-07-21T10:00:00+08:00")
    _schedule_review_event(intent, now)
    builder.persist(intent)
    journal = DispatchJournal(task_dir)
    journal.control_pending(intent, "pause")
    assert scan_due_reviews(journal, builder.kb.task_schemas, now) == 0
    journal.control_pending(intent, "resume")
    assert scan_due_reviews(journal, builder.kb.task_schemas, now) == 1
    journal.control_pending(intent, "pause")
    assert journal.review_events(now) == []
    journal.control_pending(intent, "resume")
    assert scan_due_reviews(journal, builder.kb.task_schemas, now) == 0


def test_restored_workbench_reports_latest_durable_dispatch(archive, intent, monkeypatch):
    builder, task_dir = archive
    builder.persist(intent)
    bridge = _bridge(task_dir)
    bridge.journal.note_preflight_failure(intent["intent_id"], "模拟桥接中断")
    monkeypatch.setattr(web_backend, "_shared_mcp_bridge", bridge)
    manager = SimpleNamespace(
        phase="done", mode="normal", _last_built_json={"intent_id": intent["intent_id"]},
        _last_missing=[], task_state={"task_type_key": "pipeline_inspection"},
        task_id_preview=None, conversation_history=[], _session_lock=threading.RLock(),
    )
    monkeypatch.setattr(web_backend, "_sessions_manager", {"restored": manager})
    monkeypatch.setattr(web_backend, "build_frontend_ui_state", lambda _manager: {"phase": "done"})
    client = _operator_client()

    pending = client.get("/api/session/state?session_id=restored").get_json()["ros2_dispatch"]
    assert pending == {"state": "PENDING", "intent_id": intent["intent_id"], "error": "模拟桥接中断"}

    response = client.post("/api/mcp/dispatch", json={"intent_id": intent["intent_id"]})
    assert response.status_code == 200
    refreshed = client.get("/api/session/state?session_id=restored").get_json()["ros2_dispatch"]
    assert refreshed["state"] == "SENT"
    assert refreshed["task_id_hex"] == response.get_json()["task_id_hex"]
    assert "error" not in refreshed


@pytest.mark.parametrize("start", [
    "2026-08-31T09:00:00+08:00", "2026-08-31T01:00:00Z", "2026-08-30T20:00:00-05:00",
])
def test_review_feed_uses_the_same_instant_for_legacy_archives(archive, intent, start):
    from src.review_events import scan_due_reviews
    from src.task_intent_builder import load_published_intent

    builder, task_dir = archive
    intent["time"] = {"start": start, "end": "2026-08-31T10:00:00"}
    intent["conditions"]["runtime_validation"]["required"] = True
    builder.persist(intent)
    filename = task_dir / f"task_intent_{intent['intent_id']}.json"
    stored = filename.read_bytes()
    journal = DispatchJournal(task_dir)
    exact_start = datetime.fromisoformat("2026-08-31T01:00:00+00:00")

    assert scan_due_reviews(journal, builder.kb.task_schemas, exact_start - timedelta(seconds=1)) == 0
    assert scan_due_reviews(journal, builder.kb.task_schemas, exact_start) == 1
    assert journal.review_events(exact_start)[0]["scheduled_for"] == "2026-08-31T01:00:00.000000+00:00"
    assert load_published_intent(intent["intent_id"], builder.kb.task_schemas) == intent
    assert filename.read_bytes() == stored
