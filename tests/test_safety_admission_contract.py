"""Regression for missing checks that previously looked like clean approvals."""
from datetime import timedelta
from unittest.mock import patch

import pytest

from src.knowledge_retriever import KnowledgeBase
from src.simulated_time import get_current_datetime
from src.trial_metrics import classify_validation
from src.validator import TaskValidator, ValidationResult


@pytest.fixture()
def case():
    kb = KnowledgeBase()
    now = get_current_datetime()
    task = dict(task_type_key="pipeline_inspection", equipment_unit_id="OBSROV-75-001",
                equipment_type=kb.resolve_robot_unit("OBSROV-75-001", "pipeline_inspection")["robot"]["full_name"], cable_type="海底油气管道", payload=["多波束声呐系统"],
                start_point=dict(lat=17.6, lon=111.), end_point=dict(lat=17.7, lon=111.1),
                start_time=(now + timedelta(minutes=5)).isoformat(),
                end_time=(now + timedelta(hours=2)).isoformat(), water_depth=300)
    return kb, task


@pytest.mark.parametrize("purpose", ["preview", "publish", "runtime_execution"])
@pytest.mark.parametrize("damage", ["missing", "downgraded", "wrong_type", "wrong_scope"])
def test_required_current_check_cannot_disappear(case, purpose, damage):
    kb, task = case
    rules = [dict(r) for r in kb.get_constraints()]
    rule = next(r for r in rules if r["id"] == "C017")
    if damage == "missing":
        rules.remove(rule)
    else:
        rule.update({"downgraded": {"severity": "soft"}, "wrong_type": {"check_type": "turbidity"},
                     "wrong_scope": {"applies_to": ["tree_valve_operation"]}}[damage])
    with patch.object(kb, "get_constraints", return_value=rules):
        result = TaskValidator(kb).validate_task(task, purpose=purpose)
    assert result.overall_status == "validation_error"
    assert "C017" in result.error["message"]
    assert any(v.severity == "hard" for v in result.violations)


def test_collection_does_not_report_success(case):
    kb, _ = case
    result = TaskValidator(kb).validate_task({"task_type_key": "pipeline_inspection"})
    assert classify_validation(result) == ("attention", "missing")
    assert ValidationResult.from_dict(result.to_dict()).purpose == "interactive"


def test_future_defers_current_but_execution_must_check(case):
    kb, task = case
    now = get_current_datetime()
    task.update(start_time=(now + timedelta(hours=3)).isoformat(), end_time=(now + timedelta(hours=4)).isoformat())
    validator = TaskValidator(kb)
    plan = validator.validate_task(task, purpose="publish")
    assert plan.checks["C017"] == "deferred"
    snap = kb.get_unit_state_snapshot(task["equipment_unit_id"])
    with patch.object(kb, "get_unit_state_snapshot", return_value=snap):
        for speed, status in [(1.21, "hard"), (0.4, "passed")]:
            snap["state"].update(water_current_velocity=speed, current_velocity=speed)
            result = validator.validate_task(task, purpose="runtime_execution")
            assert result.checks["C017"] == status
            assert ValidationResult.from_dict(result.to_dict()).checks == result.checks
