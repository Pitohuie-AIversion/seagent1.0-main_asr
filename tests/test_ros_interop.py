"""ROS integration tests on isolated loopback and synthetic fixtures."""

import os
from pathlib import Path
import stat
import time

from pytest import fixture, mark, raises
import yaml

from mcp.core.bridge_service import SEAgentMCPBridgeService
from mcp.core.rosbridge_client import RosbridgeClient, intent_to_syscmd
from mcp.core.runtime_config import Ros2RuntimeConfigError
from mcp.core.sealien_protocol import ProtocolValidationError
from mcp.core.task_status_tracker import TaskStatusTracker
from mcp.mock.mock_rosbridge_server import MockRosbridgeServer, _make_sys_status
from src.robot_gateway import ROS2BridgeDriver, RobotGateway
from src.task_intent_builder import TaskIntentBuilder

ROOT = Path(__file__).resolve().parents[1]


@fixture
def external_gateway_startup(tmp_path, monkeypatch):
    import run
    import web_backend

    runtime = tmp_path / "ros2_runtime.yaml"
    config = yaml.safe_load((ROOT / "config/ros2_runtime.yaml").read_text())
    config["reload"]["mode"] = "manual"
    for name in ("MCP_HOST", "MCP_PORT", "MCP_MODE", "SEAGENT_ROS_SITE_MODE", "SEAGENT_ROS_OPERATOR_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ENABLE_MCP", "1")
    monkeypatch.setenv("MCP_EMBEDDED_MOCK", "0")
    monkeypatch.setenv("SEAGENT_ROS2_RUNTIME_CONFIG", str(runtime))
    monkeypatch.setenv("SEAGENT_RESULT_DIR", str(tmp_path))
    monkeypatch.setenv("SEAGENT_ROS2_ID_DIR", str(tmp_path))
    monkeypatch.setattr(web_backend, "_shared_mcp_bridge", None)

    def restart():
        current = web_backend.get_mcp_bridge()
        if current is not None:
            current.stop()
            web_backend.init_mcp_bridge_service(None)
        run._init_mcp_service_if_requested(None, is_mock=True)
        bridge = web_backend.get_mcp_bridge()
        assert bridge is not None and bridge.is_healthy()
        return bridge

    first, second = MockRosbridgeServer(0), MockRosbridgeServer(0)
    try:
        first.start()
        second.start()
        yield web_backend.app.test_client(), restart, runtime, config, first.port, second.port
    finally:
        current = web_backend.get_mcp_bridge()
        if current is not None:
            current.stop()
            web_backend.init_mcp_bridge_service(None)
        second.stop()
        first.stop()


def test_gateway_port_override_rejects_changes_and_keeps_yaml_default(external_gateway_startup, monkeypatch):
    client, restart, runtime, config, first, second = external_gateway_startup
    default = {"host": "127.0.0.1", "port": second, "mode": "mock"}
    runtime.write_text(yaml.safe_dump({**config, "gateway": default}))
    monkeypatch.setenv("MCP_PORT", str(first))
    bridge = restart()
    original_client = bridge.client
    before = runtime.read_bytes()

    rejected = client.post("/api/mcp/gateway", json=default)
    assert rejected.status_code == 409, rejected.get_json()
    assert rejected.get_json()["locked_fields"] == ["port"]
    assert client.get("/api/mcp/gateway").get_json()["gateway"]["locked_fields"] == ["port"]
    assert bridge.port == first and bridge.client is original_client
    assert runtime.read_bytes() == before

    allowed = client.post("/api/mcp/gateway", json={**default, "host": "localhost", "port": first})
    assert allowed.status_code == 200, allowed.get_json()
    assert yaml.safe_load(runtime.read_bytes())["gateway"] == {**default, "host": "localhost"}
    restarted = restart()
    assert (restarted.host, restarted.port) == ("localhost", first)
    monkeypatch.delenv("MCP_PORT")
    assert restart().port == second


def test_gateway_mode_override_leaves_yaml_address_reloadable(external_gateway_startup, monkeypatch):
    client, restart, runtime, config, first, second = external_gateway_startup
    default = {"host": "127.0.0.1", "port": first, "mode": "real"}
    runtime.write_text(yaml.safe_dump({**config, "gateway": default}))
    monkeypatch.setenv("MCP_MODE", "mock")
    bridge = restart()
    assert bridge.gateway_mode == "mock"

    runtime.write_text(yaml.safe_dump({**config, "gateway": {**default, "port": second}}))
    reloaded = client.post("/api/mcp/runtime/reload")
    assert reloaded.status_code == 200, reloaded.get_json()
    assert reloaded.get_json()["changed"] is True
    assert bridge.port == second and bridge.gateway_mode == "mock"

    saved = client.post("/api/mcp/gateway", json={**default, "mode": "mock"})
    assert saved.status_code == 200, saved.get_json()
    assert saved.get_json()["gateway"]["locked_fields"] == ["mode"]
    assert yaml.safe_load(runtime.read_bytes())["gateway"] == default
    restarted = restart()
    assert restarted.port == first and restarted.gateway_mode == "mock"


def test_runtime_sensor_subscription_and_failed_reload_preserves_gateway(tmp_path):
    runtime = tmp_path / "ros2_runtime.yaml"
    config = yaml.safe_load((ROOT / "config/ros2_runtime.yaml").read_text())
    simulator = MockRosbridgeServer(0)
    simulator.start()
    try:
        config["gateway"]["port"] = simulator.port
        config["reload"]["mode"] = "manual"
        runtime.write_text(yaml.safe_dump(config))
        bridge = SEAgentMCPBridgeService(runtime_config_path=runtime)
        with bridge:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                views = bridge.runtime_snapshot()["dynamic_subscriptions"]
                if all(view["message_count"] > 0 for view in views):
                    break
                time.sleep(0.02)
            assert all(view["message_count"] > 0 for view in views)
            assert {view["id"] for view in views} >= {"depth_status", "imu_dvl_status", "thruster_status", "heartbeat_status"}
            config["subscriptions"][0]["topic"] = "/wrong"
            runtime.write_text(yaml.safe_dump(config))
            with raises(Ros2RuntimeConfigError):
                bridge.reload_runtime_config()
            assert bridge.is_healthy()
            config["subscriptions"][0]["topic"] = "/task/system_status"
            config["subscriptions"][1]["enabled"] = False
            runtime.write_text(yaml.safe_dump(config))
            assert bridge.reload_runtime_config()
            assert all(view["id"] != "depth_status" for view in bridge.runtime_snapshot()["dynamic_subscriptions"])
    finally:
        simulator.stop()


@mark.parametrize("fault", ["publish_sync", "finalize_sync", "restore_rename"])
def test_gateway_persistence_failure_preserves_active_and_restart_gateway(tmp_path, monkeypatch, fault):
    import web_backend

    first, candidate = MockRosbridgeServer(0), MockRosbridgeServer(0)
    runtime = tmp_path / "ros2_runtime.yaml"
    rollback = tmp_path / ".ros2_runtime.yaml.gateway-rollback"
    fsync, replace = os.fsync, os.replace
    first.start()
    try:
        candidate.start()
        config = yaml.safe_load((ROOT / "config/ros2_runtime.yaml").read_text())
        config["gateway"] = {"host": "127.0.0.1", "port": first.port, "mode": "mock"}
        config["reload"] = {"mode": "automatic", "check_interval_seconds": 0.25}
        previous = ("# keep original bytes\n" + yaml.safe_dump(config)).encode()
        runtime.write_bytes(previous)
        runtime.chmod(0o640)

        with SEAgentMCPBridgeService(runtime_config_path=runtime) as bridge:
            initial_client = bridge.client
            sync_count = 0

            def fail_directory_sync(fd):
                nonlocal sync_count
                if os.path.samestat(os.fstat(fd), tmp_path.stat()):
                    sync_count += 1
                    if sync_count == (3 if fault == "finalize_sync" else 2):
                        assert bridge.client is initial_client
                        assert yaml.safe_load(runtime.read_bytes())["gateway"]["port"] == candidate.port
                        raise OSError("injected gateway directory sync failure")
                return fsync(fd)

            def fail_restore(source, destination):
                if destination == runtime and sync_count >= 2:
                    raise OSError("injected gateway rollback rename failure")
                return replace(source, destination)

            monkeypatch.setattr(web_backend, "_shared_mcp_bridge", bridge)
            monkeypatch.delenv("SEAGENT_ROS_SITE_MODE", raising=False)
            monkeypatch.delenv("MCP_MODE", raising=False)
            monkeypatch.delenv("SEAGENT_ROS_OPERATOR_TOKEN", raising=False)
            client = web_backend.app.test_client()
            selection = {"host": "127.0.0.1", "port": candidate.port, "mode": "mock"}
            with monkeypatch.context() as injected:
                injected.setattr(os, "fsync", fail_directory_sync)
                if fault == "restore_rename":
                    injected.setattr(os, "replace", fail_restore)
                response = client.post("/api/mcp/gateway", json=selection)
                assert response.status_code == 502
                assert "injected gateway directory sync failure" in response.get_json()["msg"]
            if fault == "restore_rename":
                assert rollback.read_bytes() == previous
            else:
                assert runtime.read_bytes() == previous
                assert not rollback.exists()

            deadline = time.monotonic() + 2
            while bridge._runtime_config_mtime_ns != runtime.stat().st_mtime_ns and time.monotonic() < deadline:
                time.sleep(0.02)
            assert bridge._runtime_config_mtime_ns == runtime.stat().st_mtime_ns
            assert not bridge.reload_runtime_config()
            assert bridge.client is initial_client
            assert client.get("/api/mcp/gateway").get_json()["gateway"]["port"] == first.port
            with SEAgentMCPBridgeService(runtime_config_path=runtime) as restarted:
                assert restarted.port == first.port
                assert restarted.is_healthy()

            assert client.post("/api/mcp/gateway", json=selection).status_code == 200
            assert bridge.client is not initial_client
            assert bridge.port == candidate.port and bridge.is_healthy()
            assert not rollback.exists()
            assert stat.S_IMODE(runtime.stat().st_mode) == 0o640
            assert yaml.safe_load(runtime.read_bytes()) == {**config, "gateway": selection}
            assert first.get_received_publishes() == candidate.get_received_publishes() == []
    finally:
        candidate.stop()
        first.stop()


def test_idle_mock_gateway_keeps_core_telemetry_fresh():
    simulator = MockRosbridgeServer(0)
    simulator.start()
    try:
        with SEAgentMCPBridgeService(port=simulator.port) as bridge:
            deadline = time.monotonic() + 2
            while not bridge.runtime_snapshot()["telemetry_fresh"] and time.monotonic() < deadline:
                time.sleep(0.02)
            assert bridge.runtime_snapshot()["telemetry_fresh"]
            initial = bridge.tracker.message_count
            time.sleep(bridge.TELEMETRY_MAX_AGE_SECONDS + 0.15)
            assert bridge.runtime_snapshot()["telemetry_fresh"]
            assert bridge.tracker.message_count > initial
            assert simulator.get_received_publishes() == []
    finally:
        simulator.stop()


def _valve_intent(operation):
    return {"schema_version": 2, "task_type": "valve_operation", "priority": 7,
            "task": {"type": "valve_operation", "details": {"operation": operation,
                     "target": {"latitude": 20.0, "longitude": 115.0}}},
            "location": {"water_depth_m": 300}}


def test_insert_keeps_existing_opcode_and_withdrawal_is_never_encoded():
    insert = intent_to_syscmd(_valve_intent("insert"), task_id=0x80051)
    assert insert.task_type == 4
    assert insert.params == []
    with raises(ProtocolValidationError, match="拔出"):
        intent_to_syscmd(_valve_intent("withdraw"), task_id=0x80052)
    with raises(ProtocolValidationError, match="未明确"):
        intent_to_syscmd(_valve_intent(None), task_id=0x80053)


def test_valve_builder_preserves_conversation_action():
    builder = TaskIntentBuilder(None)
    assert builder._build_tree_valve_operation_details(
        {}, {"task_type": "采油树控制面板拔出"})["operation"] == "withdraw"


def test_fleet_driver_can_read_mock_gateway_and_blocks_unverified_submission():
    simulator = MockRosbridgeServer(0)
    simulator.start()
    try:
        with SEAgentMCPBridgeService(port=simulator.port) as bridge:
            gateway = RobotGateway()
            driver = ROS2BridgeDriver("ROV-001", bridge=bridge)
            gateway.register_driver(driver)
            assert gateway.list_drivers()[0]["is_connected"]
            assert gateway.poll_fleet_telemetry()["ROV-001"].unit_id == "ROV-001"
            assert gateway.dispatch_task(_valve_intent("insert"), "ROV-001").status.value == "FAILED"
            assert simulator.get_received_publishes() == []
    finally:
        simulator.stop()


def test_scheduled_review_uses_live_constraints_and_original_planning_inputs(tmp_path, monkeypatch):
    from datetime import datetime
    import shutil

    from src.knowledge_retriever import KnowledgeBase
    from src.ros_execution import ExecutionReviewRequired, review_scheduled

    doc = yaml.safe_load((ROOT / "regression/seagent1/cases.yaml").read_text())
    fixture = doc["fixtures"]["inspection"]
    unit_id = fixture["unit_id"]
    now = datetime.fromisoformat(doc["clock"])
    monkeypatch.setattr("src.state_info.get_current_datetime", lambda: now)
    monkeypatch.setattr("src.validator.get_current_datetime", lambda: now)
    kb = KnowledgeBase()
    kb.state_info.state_file = tmp_path / "state.yaml"
    shutil.copy2(ROOT / "config/state.yaml", kb.state_info.state_file)
    kb.state_info.set_status(unit_id, doc["normal_telemetry"])
    task_state = {"task_type_key": fixture["task_type_key"],
                  "equipment_type": kb.resolve_robot_unit(unit_id, fixture["task_type_key"])["robot"]["full_name"],
                  "equipment_unit_id": unit_id, "start_time": doc["clock"],
                  "end_time": "2026-08-31T12:00:00+08:00", **fixture["task"]}
    intent = {"intent_id": "TI2026083101", "task_type": "pipeline_inspection",
              "time": {"start": task_state["start_time"], "end": task_state["end_time"]},
              "conditions": {"runtime_validation": {"required": True, "task_state": task_state}}}
    passed = review_scheduled(intent, kb, now)
    assert passed["risk_token"] is None
    kb.state_info.set_status(unit_id, {"water_turbidity": 15})
    warned = review_scheduled(intent, kb, now)
    assert warned["risk_token"]
    assert any(v["severity"] == "soft" for v in warned["review"]["violations"])
    kb.state_info.set_status(unit_id, {"water_turbidity": 15})
    assert review_scheduled(intent, kb, now)["risk_token"] == warned["risk_token"]
    kb.state_info.set_status(unit_id, {"water_turbidity": 18})
    assert review_scheduled(intent, kb, now)["risk_token"] != warned["risk_token"]
    kb.state_info.set_status(unit_id, {"is_online": False})
    with raises(ExecutionReviewRequired):
        review_scheduled(intent, kb, now)


def test_invalid_status_is_ignored_and_identical_history_is_deduplicated():
    tracker = TaskStatusTracker(RosbridgeClient())
    tracker._on_sys_status({})
    assert tracker.latest_telemetry() is None
    row = {"task": {"task_id": 0x80001, "task_type": 2}, "status": 3}
    for _ in range(500):
        tracker._on_sys_status(_make_sys_status([row]))
    assert tracker.message_count == 500
    assert len(tracker._task_history[0x80001]) == 1
    invalid = {"task": row["task"]}
    tracker._on_sys_status(_make_sys_status([invalid]))
    assert tracker.message_count == 500
    assert tracker.latest_telemetry().task_list[0].status == 3
    for offset in range(300):
        entry = {"task": {"task_id": 0x80002 + offset, "task_type": 2}, "status": 3}
        tracker._on_sys_status(_make_sys_status([entry]))
    assert len(tracker._task_history) == tracker.HISTORY_TASK_LIMIT
    assert 0x80001 not in tracker._task_history


def test_gateway_restart_automatically_restores_sys_status_and_sensors(tmp_path):
    runtime = tmp_path / "ros2_runtime.yaml"
    config = yaml.safe_load((ROOT / "config/ros2_runtime.yaml").read_text())
    config["reload"]["mode"] = "manual"
    first = MockRosbridgeServer(0)
    first.start()
    second = None
    try:
        config["gateway"]["port"] = first.port
        runtime.write_text(yaml.safe_dump(config))
        with SEAgentMCPBridgeService(runtime_config_path=runtime, connect_timeout=0.3) as bridge:
            first_client = bridge.client
            first.stop()
            second = MockRosbridgeServer(first.port)
            second.start()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                snapshot = bridge.runtime_snapshot()
                if (bridge.client is not first_client and snapshot["telemetry_fresh"]
                        and all(item["message_count"] > 0 for item in snapshot["dynamic_subscriptions"])):
                    break
                time.sleep(0.04)
            else:
                raise AssertionError("automatic reconnect and subscription restore did not finish")
            assert second.get_received_publishes() == []
    finally:
        if second is not None:
            second.stop()
        first.stop()


def test_live_profile_requires_trusted_ingress_before_real_policy_loopback(tmp_path, monkeypatch):
    """Use a real-policy backend and an isolated rosbridge which drives no hardware."""
    from datetime import datetime, timedelta
    import shutil
    import uuid

    import web_backend
    from src.dispatch_journal import DispatchJournal
    from src.knowledge_retriever import KnowledgeBase
    from src.simulated_time import get_business_timezone
    from src.telemetry_observations import GROUP_FIELDS

    for key, value in {
        "SEAGENT_RESULT_DIR": str(tmp_path), "SEAGENT_ROS2_ID_DIR": str(tmp_path),
        "SEAGENT_ROS_SITE_MODE": "real", "SEAGENT_ROS_OPERATOR_TOKEN": "fixture-operator",
        "SEAGENT_DISPATCH_RECOVERY_TOKEN": "fixture-recovery", "SEAGENT_ROS_TELEMETRY_TOKEN": "fixture-telemetry",
    }.items():
        monkeypatch.setenv(key, value)
    dataset = yaml.safe_load((ROOT / "regression/seagent1/cases.yaml").read_text())
    fixture = dataset["fixtures"]["inspection"]
    unit, kind = fixture["unit_id"], fixture["task_type_key"]
    kb = KnowledgeBase()
    kb.state_info.state_file = tmp_path / "state.yaml"
    shutil.copy2(ROOT / "config/state.yaml", kb.state_info.state_file)
    kb.state_info.set_status(unit, dataset["normal_telemetry"])
    monkeypatch.setattr(web_backend, "_shared_kb", kb)

    due = datetime.now(get_business_timezone())
    date = due.strftime("%Y%m%d")
    draft = {
        **fixture["task"], "task_type_key": kind, "equipment_unit_id": unit,
        "equipment_type": kb.resolve_robot_unit(unit, kind)["robot"]["full_name"],
        "internal_id": str(uuid.uuid4()), "task_id": f"PI-{date}-001",
        "start_time": due.isoformat(), "end_time": (due + timedelta(hours=2)).isoformat(),
    }
    builder = TaskIntentBuilder(kb)
    with monkeypatch.context() as planning:
        planning.setattr("src.task_intent_builder.get_current_datetime", lambda: due - timedelta(hours=1))
        intent = builder.prepare(draft, draft, "normal", kind, f"TI{date}01")
        archive_path = tmp_path / "task" / builder.persist(intent)
    archive_bytes = archive_path.read_bytes()

    gateway = MockRosbridgeServer(0)
    gateway.start()
    try:
        location = {"latitude": draft["start_point"]["lat"], "longitude": draft["start_point"]["lon"],
                    "depth_m": draft["water_depth"]}
        runtime = tmp_path / "live-runtime.yaml"
        policy = yaml.safe_load((ROOT / "config/ros2_runtime.yaml").read_text())
        policy["gateway"] = {"host": "127.0.0.1", "port": gateway.port, "mode": "real"}
        policy["live_dispatch"] = {
            "routes": [{"unit_id": unit, "host": "127.0.0.1", "port": gateway.port, "namespace": ""}],
            "coordinates": {"input_type": "wgs84", "frame_id": "odom", "depth_direction": "negative_z",
                            "origin": {"latitude": location["latitude"], "longitude": location["longitude"], "altitude": 0},
                            "max_distance_m": 25000, "max_depth_m": 500},
            "telemetry": {"device_max_age_seconds": 90, "environment_max_age_seconds": 120,
                          "environment_radius_m": 20000, "environment_depth_tolerance_m": 10},
        }
        runtime.write_text(yaml.safe_dump(policy))
        with SEAgentMCPBridgeService(runtime_config_path=runtime, state_info=kb.state_info,
                                    journal=DispatchJournal(tmp_path / "task")) as bridge:
            monkeypatch.setattr(web_backend, "_shared_mcp_bridge", bridge)
            client = web_backend.app.test_client()
            headers = {"X-ROS-Operator-Token": "fixture-operator", "X-Dispatch-Recovery-Token": "fixture-recovery"}
            ref = {"intent_id": intent["intent_id"]}
            status = client.get("/api/mcp/dispatch", query_string=ref, headers=headers)
            ref["expected_confirmation_token"] = status.json["confirmation_token"]
            assert client.post("/api/mcp/execution-review", json=ref, headers=headers).status_code == 409
            assert gateway.get_received_publishes() == []

            ingress = client.post("/api/robot/set-state-info",
                json={"robot_name": unit, "params": dataset["normal_telemetry"]},
                headers={"X-ROS-Telemetry-Token": "fixture-telemetry"})
            assert ingress.status_code == 200, ingress.json
            assert client.post("/api/mcp/execution-review", json=ref, headers=headers).status_code == 409
            for group, fields in GROUP_FIELDS.items():
                observation = {"group": group, "source": "fixture-collector", "observed_at": due.isoformat()}
                if group == "environment":
                    observation["location"] = location
                ingress = client.post(
                    "/api/robot/set-state-info",
                    json={"robot_name": unit,
                          "params": {key: value for key, value in dataset["normal_telemetry"].items() if key in fields},
                          "observation": observation},
                    headers={"X-ROS-Telemetry-Token": "fixture-telemetry"},
                )
                assert ingress.status_code == 200, ingress.json
            reviewed = client.post("/api/mcp/execution-review", json=ref, headers=headers)
            assert reviewed.status_code == 200 and reviewed.json["risk_token"] is None, reviewed.json
            sent = client.post("/api/mcp/dispatch", json=ref, headers=headers)
            assert sent.status_code == 200 and sent.json["dispatch_state"] == "SENT", sent.json
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                status = client.get("/api/mcp/dispatch", query_string={"intent_id": ref["intent_id"]}, headers=headers)
                if status.json["dispatch_state"] == "CONFIRMED":
                    break
                time.sleep(0.02)
            else:
                raise AssertionError("expected a validated rosbridge receipt")
            assert client.post("/api/mcp/dispatch", json=ref, headers=headers).json["task_id"] == sent.json["task_id"]
            assert len([row for row in gateway.get_received_publishes() if row["topic"] == "/task_cmd"]) == 1
            assert archive_path.read_bytes() == archive_bytes
    finally:
        gateway.stop()
