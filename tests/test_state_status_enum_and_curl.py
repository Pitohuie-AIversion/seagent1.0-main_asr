"""Contract tests for *_status enum validation, I13 refresh, and scripts/state_curl_ops.sh."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from werkzeug.serving import make_server

import web_backend
from src.dialogue_manager import DialogueManager
from src.exceptions import StateVersionConflict
from src.knowledge_retriever import KnowledgeBase
from tests.test_slot_consistency import seed_complete_valid_pipeline_task
from src.state_info import (
    AVAILABLE_STATUSES,
    BUSY_STATUSES,
    OFFLINE_STATUSES,
    SUBSYSTEM_STATUS_FIELDS,
    RobotStateInfo,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
CURL_SCRIPT = REPO_ROOT / "scripts" / "state_curl_ops.sh"


def _make_store(tmp_dir: Path) -> RobotStateInfo:
    state_path = tmp_dir / "state.yaml"
    shutil.copy2(REPO_ROOT / "config" / "state.yaml", state_path)
    return RobotStateInfo(state_file=state_path)


@pytest.mark.parametrize("field", [*SUBSYSTEM_STATUS_FIELDS, "tether_connection_status", "overall_status", "status"])
@pytest.mark.parametrize("bad_value", ["bnormal", None, True, False, 1, 0])
def test_set_status_rejects_invalid_enum_and_types(tmp_path, field, bad_value):
    store = _make_store(tmp_path)
    before = store.get_unit_state_snapshot("OBSROV-75-001")

    with pytest.raises(ValueError):
        store.set_status("OBSROV-75-001", {field: bad_value})

    after = store.get_unit_state_snapshot("OBSROV-75-001")
    assert after["state_version"] == before["state_version"]
    assert after["state"].get(field) == before["state"].get(field)


@pytest.mark.parametrize("field", SUBSYSTEM_STATUS_FIELDS)
def test_subsystem_fields_reject_weak_and_normalize_case(tmp_path, field):
    store = _make_store(tmp_path)

    with pytest.raises(ValueError):
        store.set_status("OBSROV-75-001", {field: "weak"})

    res_ab = store.set_status("OBSROV-75-001", {field: " ABNORMAL "})
    assert res_ab["state"][field] == "abnormal"

    res_ok = store.set_status("OBSROV-75-001", {field: "Normal"})
    assert res_ok["state"][field] == "normal"


def test_tether_connection_status_accepts_weak_and_normalizes_case(tmp_path):
    store = _make_store(tmp_path)

    res = store.set_status("OBSROV-75-001", {"tether_connection_status": " WEAK "})
    assert res["state"]["tether_connection_status"] == "weak"

    res_norm = store.set_status("OBSROV-75-001", {"tether_connection_status": "Normal"})
    assert res_norm["state"]["tether_connection_status"] == "normal"


@pytest.mark.parametrize(
    "raw_status",
    sorted(AVAILABLE_STATUSES | BUSY_STATUSES | OFFLINE_STATUSES),
)
def test_overall_status_and_status_sync_and_case_normalize(tmp_path, raw_status):
    store = _make_store(tmp_path)

    res = store.set_status("OBSROV-75-001", {"overall_status": f" {raw_status.upper()} "})
    assert res["state"]["overall_status"] == raw_status
    assert res["state"]["status"] == raw_status

    res2 = store.set_status("OBSROV-75-001", {"status": f" {raw_status.upper()} "})
    assert res2["state"]["status"] == raw_status
    assert res2["state"]["overall_status"] == raw_status


def test_mismatched_overall_status_and_status_rejected(tmp_path):
    store = _make_store(tmp_path)

    with pytest.raises(ValueError):
        store.set_status(
            "OBSROV-75-001",
            {"overall_status": "available", "status": "busy"},
        )


def test_system_owned_fields_skipped_and_expected_version_conflict_preserved(tmp_path):
    store = _make_store(tmp_path)
    snap0 = store.get_unit_state_snapshot("LROV-150-002")
    ver0 = snap0["state_version"]

    res = store.set_status(
        "LROV-150-002",
        {
            "vision_status": "abnormal",
            "update_timestamp": None,
            "updated_at": None,
            "version": 99999,
            "store_version": 99999,
        },
        expected_version=ver0,
    )
    assert res["version"] == ver0 + 1
    assert res["state"]["vision_status"] == "abnormal"
    assert res["state"]["update_timestamp"] == res["updated_at"]
    assert res["updated_at"] is not None

    with pytest.raises(StateVersionConflict):
        store.set_status(
            "LROV-150-002",
            {"vision_status": "normal"},
            expected_version=ver0,
        )


def test_http_set_state_info_enum_guard_and_i13_session_refresh(tmp_path, monkeypatch):
    store = _make_store(tmp_path)
    kb = KnowledgeBase()
    kb.state_info = store

    monkeypatch.setattr(web_backend, "_shared_kb", kb)
    monkeypatch.delenv("SEAGENT_ROS_TELEMETRY_TOKEN", raising=False)
    monkeypatch.setattr(web_backend, "_live_ros_policy", lambda _bridge=None: False)

    web_backend.app.testing = True
    client = web_backend.app.test_client()

    # 1. Invalid enum ("bnormal") and explicit None must return HTTP 400 without mutating state
    before = store.get_unit_state_snapshot("OBSROV-75-001")
    for bad_payload in (
        {"robot_name": "OBSROV-75-001", "params": {"vision_status": "bnormal"}},
        {"robot_name": "OBSROV-75-001", "params": {"vision_status": None}},
        {"robot_name": "OBSROV-75-001", "params": {"overall_status": None}},
    ):
        resp = client.post("/api/robot/set-state-info", json=bad_payload)
        assert resp.status_code == 400, resp.get_data(as_text=True)
        assert store.get_unit_state_snapshot("OBSROV-75-001")["state_version"] == before["state_version"]

    # 2. tether_connection_status: "WEAK" -> HTTP 200 normalized lowercase "weak"
    ok_resp = client.post(
        "/api/robot/set-state-info",
        json={"robot_name": "OBSROV-75-001", "params": {"tether_connection_status": "WEAK"}},
    )
    assert ok_resp.status_code == 200, ok_resp.get_data(as_text=True)
    assert ok_resp.get_json()["state"]["tether_connection_status"] == "weak"

    # 3. I13 integration: state update triggers refresh_external_state_constraints on active session
    mgr = DialogueManager(kb=kb)
    seed_complete_valid_pipeline_task(mgr, kb)
    unit_id = mgr.task_state["equipment_unit_id"]
    mgr.phase = "confirming"
    sid = "sess_i13_enum_test"
    with web_backend._sessions_lock:
        old_sessions = dict(web_backend._sessions_manager)
        web_backend._sessions_manager[sid] = mgr
    try:
        fault_resp = client.post(
            "/api/robot/set-state-info",
            json={"robot_name": unit_id, "params": {"vision_status": "abnormal"}},
        )
        assert fault_resp.status_code == 200, fault_resp.get_data(as_text=True)
        entry = next(item for item in fault_resp.get_json().get("refreshed_sessions", []) if item["session_id"] == sid)
        assert entry["soft_violations"] >= 1
        assert mgr.phase == "blocked_soft"
        assert any(
            getattr(v, "constraint_id", None) == "C025"
            for v in (mgr.slot_store.validation_result.violations or [])
        )

        offline_resp = client.post(
            "/api/robot/set-state-info",
            json={"robot_name": unit_id, "params": {"overall_status": "offline"}},
        )
        assert offline_resp.status_code == 200, offline_resp.get_data(as_text=True)
        off_entry = next(item for item in offline_resp.get_json().get("refreshed_sessions", []) if item["session_id"] == sid)
        assert off_entry["hard_violations"] >= 1
        assert mgr.phase == "blocked_hard"
        assert any(
            getattr(v, "constraint_id", None) == "C020"
            for v in (mgr.slot_store.validation_result.violations or [])
        )

        clear_resp = client.post(
            "/api/robot/set-state-info",
            json={"robot_name": unit_id, "params": {"vision_status": "normal", "overall_status": "available"}},
        )
        assert clear_resp.status_code == 200
        clear_entry = next(item for item in clear_resp.get_json().get("refreshed_sessions", []) if item["session_id"] == sid)
        assert clear_entry["hard_violations"] == 0
        assert clear_entry["soft_violations"] == 0
        assert mgr.phase == "confirming"
        assert not any(
            getattr(v, "constraint_id", None) in ("C020", "C025")
            for v in (mgr.slot_store.validation_result.violations or [])
        )
    finally:
        with web_backend._sessions_lock:
            web_backend._sessions_manager.clear()
            web_backend._sessions_manager.update(old_sessions)


def test_state_curl_ops_script_end_to_end(monkeypatch):
    iso_dir = Path(tempfile.mkdtemp(prefix="seagent-curl-test-", dir="/tmp"))
    os.chmod(iso_dir, 0o700)
    assert stat.S_IMODE(iso_dir.stat().st_mode) == 0o700

    store = _make_store(iso_dir)
    kb = SimpleNamespace(state_info=store)

    monkeypatch.setattr(web_backend, "_shared_kb", kb)
    monkeypatch.setattr(web_backend, "_live_ros_policy", lambda _bridge=None: False)
    monkeypatch.setattr(web_backend, "_ros_operator_allowed", lambda _bridge=None, selecting_real=False: True)
    monkeypatch.delenv("SEAGENT_ROS_TELEMETRY_TOKEN", raising=False)
    monkeypatch.delenv("SEAGENT_ROS_OPERATOR_TOKEN", raising=False)

    server = make_server("127.0.0.1", 0, web_backend.app, threaded=True)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    env = dict(os.environ)
    env["SEAGENT_URL"] = f"http://127.0.0.1:{port}"
    env["SEAGENT_PYTHON"] = sys.executable

    def run_ops(*args: str) -> dict:
        proc = subprocess.run(
            ["bash", str(CURL_SCRIPT), *args],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        )
        return json.loads(proc.stdout)

    try:
        tel = run_ops("telemetry")
        assert tel["code"] == 200 and "snapshot" in tel

        gw = run_ops("gateway")
        assert gw["code"] == 200 and gw["ok"] is True

        drv = run_ops("drivers")
        assert drv["code"] == 200 and drv["ok"] is True and isinstance(drv["drivers"], list)

        tm = run_ops("time")
        assert "current_time" in tm or "time" in tm or tm.get("code") == 200

        # Special chars in JSON payload (quotes, Chinese, $, &, %) via set
        special_params = json.dumps(
            {
                "tether_connection_status": "weak",
                "water_turbidity": 3.5,
                "operator_note": "南海17-2 '测试' \"$100% & OK\"",
            },
            ensure_ascii=False,
        )
        res_set = run_ops("set", "OBSROV-75-001", special_params)
        assert res_set["code"] == 200
        assert res_set["state"]["tether_connection_status"] == "weak"
        assert res_set["state"]["operator_note"] == "南海17-2 '测试' \"$100% & OK\""

        # set-safe with current version succeeds, stale version returns 409, "bnormal" returns 400
        ver = str(res_set["version"])
        res_safe = run_ops("set-safe", "OBSROV-75-001", ver, '{"tether_connection_status":"normal"}')
        assert res_safe["code"] == 200
        assert res_safe["version"] == int(ver) + 1
        assert res_safe["state"]["tether_connection_status"] == "normal"

        res_stale = run_ops("set-safe", "OBSROV-75-001", ver, '{"vision_status":"normal"}')
        assert res_stale["code"] == 409 and res_stale["error"] == "StateVersionConflict"

        res_bad = run_ops("set", "OBSROV-75-001", '{"vision_status":"bnormal"}')
        assert res_bad["code"] == 400
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        shutil.rmtree(iso_dir, ignore_errors=True)
