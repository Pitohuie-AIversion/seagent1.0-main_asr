from datetime import datetime, timedelta, timezone

import pytest

import web_backend
from src.knowledge_retriever import KnowledgeBase
from src.simulated_time import evaluate_at
from src.state_info import RobotStateInfo
from src.validator import TaskValidator


NOW = datetime(2026, 12, 10, tzinfo=timezone.utc)
UNIT = "OBSROV-75-001"


def observation(group, at=NOW):
    return {"group": group, "source": "fixture-collector", "observed_at": at.isoformat()}


@pytest.fixture
def kb(tmp_path):
    kb = KnowledgeBase()
    kb.state_info = RobotStateInfo(state_file=tmp_path / "state.yaml")
    return kb


def test_device_observation_preserves_environment_with_original_sample_time(kb):
    store = kb.state_info
    earlier = NOW - timedelta(minutes=31)
    with evaluate_at(earlier):
        store.set_status(UNIT, {"turbidity": 15}, trusted_ros=True,
                         observation=observation("environment", earlier))
    with evaluate_at(NOW):
        store.set_status(UNIT, {"overall_status": "available"}, trusted_ros=True,
                         observation=observation("device"))
        state = kb.get_unit_state_snapshot(UNIT)["state"]
    assert state["water_turbidity"] == 15
    assert state["_observations"]["water_turbidity"]["observed_at"] == earlier.isoformat()
    assert state["_observations"]["overall_status"]["received_at"] == NOW.isoformat()


def test_repeated_sample_is_idempotent_and_late_sample_is_rejected(kb):
    store = kb.state_info
    with evaluate_at(NOW):
        first = store.set_status(UNIT, {"turbidity": 4}, observation=observation("environment"))
    with evaluate_at(NOW + timedelta(seconds=2)):
        repeated = store.set_status(UNIT, {"turbidity": 4}, observation=observation("environment"))
        with pytest.raises(ValueError, match="older"):
            store.set_status(UNIT, {"turbidity": 2},
                             observation=observation("environment", NOW - timedelta(seconds=1)))
    assert first["observation_applied"] is True
    assert repeated["observation_applied"] is False
    assert repeated["version"] == first["version"]
    assert repeated["updated_at"] == first["updated_at"]
    assert kb.get_unit_state_snapshot(UNIT)["state"]["water_turbidity"] == 4


def test_http_ingress_checks_observation_group_and_uses_source_timestamp(kb, monkeypatch):
    monkeypatch.setattr(web_backend, "_shared_kb", kb)
    monkeypatch.setattr(web_backend, "_shared_mcp_bridge", None)
    client = web_backend.app.test_client()
    at = NOW - timedelta(seconds=2)
    with evaluate_at(NOW):
        bad = client.post("/api/robot/set-state-info", json={
            "robot_name": UNIT, "params": {"water_turbidity": 4}, "observation": observation("device", at),
        })
        response = client.post("/api/robot/set-state-info", json={
            "robot_name": UNIT, "params": {"water_turbidity": 4}, "observation": observation("environment", at),
        })
    assert bad.status_code == 400
    assert response.status_code == 200
    assert response.json["observation_applied"] is True
    assert response.json["state"]["_observations"]["water_turbidity"]["observed_at"] == at.isoformat()


def test_fresh_device_state_does_not_bypass_expired_environment_at_publish(kb):
    task = {"task_type_key": "pipeline_inspection", "equipment_unit_id": UNIT,
            "start_time": NOW.isoformat(), "end_time": (NOW + timedelta(hours=2)).isoformat()}
    earlier = NOW - timedelta(seconds=1801)
    with evaluate_at(earlier):
        kb.state_info.set_status(UNIT, {"water_current_velocity": 0.3, "water_turbidity": 4},
                                 observation=observation("environment", earlier))
    with evaluate_at(NOW):
        kb.state_info.set_status(UNIT, {"overall_status": "available"}, observation=observation("device"))
        validator = TaskValidator(kb)
        assert not any(v.constraint_id == "C019" for v in validator.validate_task(task).violations)
        result = validator.validate_task(task, purpose="publish")
        assert any(v.constraint_id == "C019" for v in result.violations)
        planned = {**task, "start_time": (NOW + timedelta(seconds=3601)).isoformat()}
        assert validator.validate_task(planned, purpose="publish").overall_status == "pending_runtime_validation"


def test_missing_observations_are_allowed_while_collecting(kb):
    task = {"task_type_key": "pipeline_inspection", "equipment_unit_id": UNIT,
            "start_time": NOW.isoformat(), "end_time": (NOW + timedelta(hours=1)).isoformat()}
    with evaluate_at(NOW):
        result = TaskValidator(kb).validate_task(task)
    assert result.error is None
    assert not any(v.constraint_id == "C019" for v in result.violations)


def test_device_expiry_and_refresh_use_device_clock_not_environment_clock(kb):
    store = kb.state_info
    store.device_max_age_seconds = 5  # A test threshold, not the deployment default.
    with evaluate_at(NOW):
        store.set_status(UNIT, {"overall_status": "available"}, observation=observation("device"))
    with evaluate_at(NOW + timedelta(seconds=5)):
        assert store.check_runtime_availability(UNIT)["available"]
    later = NOW + timedelta(seconds=6)
    with evaluate_at(later):
        store.set_status(UNIT, {"water_turbidity": 4}, observation=observation("environment", later))
        assert store.check_runtime_availability(UNIT)["reason_code"] == "STATE_EXPIRED"
        store.set_status(UNIT, {"overall_status": "available"}, observation=observation("device", later))
        assert store.check_runtime_availability(UNIT)["available"]


def test_scheduled_execution_requires_fresh_observation_and_recovers(kb):
    from src.ros_execution import ExecutionReviewRequired, review_scheduled

    start, end = NOW.isoformat(), (NOW + timedelta(hours=1)).isoformat()
    task = {"task_type_key": "pipeline_inspection", "equipment_unit_id": UNIT, "start_time": start, "end_time": end,
            "water_depth": 300, "start_point": {"lat": 17.6, "lon": 111.0}, "end_point": {"lat": 17.7, "lon": 111.1},
            "cable_type": "海底油气管道", "payload": ["多波束声呐系统"]}
    intent = {"intent_id": "TI2026121001", "task_type": "pipeline_inspection", "time": {"start": start, "end": end},
              "conditions": {"runtime_validation": {"required": True, "task_state": task}}}
    earlier = NOW - timedelta(seconds=1801)
    with evaluate_at(earlier):
        kb.state_info.set_status(UNIT, {"water_current_velocity": 0.3, "water_turbidity": 4},
                                 observation=observation("environment", earlier))
    with evaluate_at(NOW):
        kb.state_info.set_status(UNIT, {"overall_status": "available"}, observation=observation("device"))
        with pytest.raises(ExecutionReviewRequired, match="状态信息已过期"):
            review_scheduled(intent, kb, NOW)
        kb.state_info.set_status(UNIT, {"water_current_velocity": 0.3, "water_turbidity": 4},
                                 observation=observation("environment"))
        assert review_scheduled(intent, kb, NOW)["risk_token"] is None


def test_dispatch_accepts_same_facts_refresh_and_checks_each_field_age(kb):
    from src.dispatch_journal import DispatchPreflightBlocked
    from src.ros_execution import validate_current_intent

    with evaluate_at(NOW):
        kb.state_info.set_status(UNIT, {"water_current_velocity": 0.3, "water_turbidity": 4},
                                 observation=observation("environment"))
        kb.state_info.set_status(UNIT, {"overall_status": "available"}, observation=observation("device"))
        task = {"task_type_key": "pipeline_inspection", "equipment_unit_id": UNIT, "start_time": NOW.isoformat(),
                "end_time": (NOW + timedelta(hours=2)).isoformat(), "water_depth": 300,
                "start_point": {"lat": 17.6, "lon": 111.0}, "end_point": {"lat": 17.7, "lon": 111.1},
                "cable_type": "海底油气管道", "payload": ["多波束声呐系统"]}
        review = TaskValidator(kb).validate_task(task, purpose="publish", require_complete=True)
    intent = {"task_type": "pipeline_inspection", "time": {"start": NOW.isoformat(), "end": (NOW + timedelta(hours=2)).isoformat()},
              "conditions": {"validation": review.to_dict()}}
    later = NOW + timedelta(seconds=1)
    with evaluate_at(later):
        kb.state_info.set_status(UNIT, {"overall_status": "available"}, observation=observation("device", later))
        validate_current_intent(intent, kb, later)
    later = NOW + timedelta(seconds=1801)
    with evaluate_at(later):
        kb.state_info.set_status(UNIT, {"overall_status": "available"}, observation=observation("device", later))
        with pytest.raises(DispatchPreflightBlocked, match="water_turbidity"):
            validate_current_intent(intent, kb, later)


def test_structured_unit_cannot_be_refreshed_by_legacy_patch(kb):
    with evaluate_at(NOW):
        kb.state_info.set_status(UNIT, {"overall_status": "available"}, observation=observation("device"))
        with pytest.raises(ValueError, match="sample metadata"):
            kb.state_info.set_status(UNIT, {"overall_status": "busy"})
        assert kb.get_unit_state_snapshot(UNIT)["state"]["overall_status"] == "available"


def test_publish_version_guard_holds_shared_file_lock(kb):
    import fcntl

    store = kb.state_info
    with evaluate_at(NOW):
        written = store.set_status(UNIT, {"overall_status": "available"}, observation=observation("device"))
    with store.guard_unit_state_version(UNIT, written["version"]), store.lock_file.open("rb") as other_writer:
        # A separate file description simulates a competing writer, without a timed wait.
        with pytest.raises(BlockingIOError):
            fcntl.flock(other_writer, fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_environment_location_and_quality_are_kept_with_observation(kb):
    metadata = {**observation("environment"), "quality": "bad",
                "location": {"latitude": 17.6, "longitude": 111.0, "depth_m": 300}}
    with evaluate_at(NOW):
        kb.state_info.set_status(UNIT, {"water_turbidity": 4}, observation=metadata)
        state = kb.get_unit_state_snapshot(UNIT)["state"]
    stored = state["_observations"]["water_turbidity"]
    assert stored["quality"] == "bad"
    assert stored["location"] == metadata["location"]
