"""Boundary conditions for the pure decisions used by the draft transaction."""
import pytest

from src.draft_routing import project_draft_route
from src.draft_transition import DraftProgress, changed_parameters, constraint_scope, plan_progress
from src.interaction_plan import validate_interaction_plan
from src.parameter_intent import ParameterDecision
from src.slot_store import Slot
from tests.interaction_plan_support import make_plan


@pytest.mark.parametrize("exists", [False, True])
def test_misclassified_question_preserves_only_independent_read(exists):
    text = "把当前草稿水深改为350米。凤凰座的最大作业水深是多少？"
    plan = validate_interaction_plan(dict(make_plan("READ"), read_segments=[1, 2]))
    result = project_draft_route(text, plan.to_intent_route_result(), ParameterDecision(),
                                 has_draft=exists, strict=False, off_topic=False)
    assert result.needs_draft and result.edit_ids == (1,)
    assert result.followup.read_segments == (2,)
    assert plan.operation == "READ" and plan.read_segments == (1, 2)
    if exists:
        assert result.route.interaction_plan.write_segments == (1,)
        assert result.route.interaction_plan.read_followup == result.followup
    else:
        assert result.route.interaction_plan == plan


@pytest.mark.parametrize("phase,status,mode_changed,intent,expected", [
    ("collecting", "valid", False, False, DraftProgress("confirming", False, True)),
    ("collecting", "valid", False, True, DraftProgress("confirming", False, False)),
    ("blocked_soft", "valid", False, True, DraftProgress("blocked_soft", False, False)),
    ("blocked_hard", "valid", False, True, DraftProgress("blocked_hard", False, False)),
    ("confirming", "conflict", False, True, DraftProgress("collecting", True, False)),
    ("confirming", "missing", True, False, DraftProgress("collecting", False, False)),
    ("done", "missing", False, True, DraftProgress("collecting", False, True)),
    ("done", "valid", False, True, DraftProgress("confirming", False, True)),
])
def test_plan_progress(phase, status, mode_changed, intent, expected):
    schema = [dict(key="water_depth", type="number"), dict(key="intent_id", type="auto"),
              dict(key="constant", type="fixed")]
    slots = {"water_depth": Slot("water_depth", status=status, value=300 if status == "valid" else None)}
    if intent:
        slots["intent_id"] = Slot("intent_id", status="valid", value="previous")
    assert plan_progress(slots, [], schema, task_key="pipeline_inspection", phase=phase,
                         revising=phase == "done", mode_changed=mode_changed) == expected


def test_scope_ignores_identical_or_absent_values_and_rechecks_hard_block():
    slots = {"water_depth": Slot("water_depth", status="valid", value=300)}
    updates = dict(water_depth=300, payload=[], emergency_mode=True, start_time=None, end_time="")
    changed = changed_parameters(slots, updates)
    assert changed == {"payload"}
    assert constraint_scope("collecting", ["start_time"], changed) == (changed, "interactive")
    assert constraint_scope("blocked_soft", [], changed) == (changed, "preview")
    fields, purpose = constraint_scope("blocked_hard", [], changed)
    assert purpose == "preview" and {"payload", "equipment_unit_id", "water_depth"} <= fields
    assert constraint_scope("confirming", [], changed) == (fields, purpose)
