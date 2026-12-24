"""Project an authorized edit and keep any independent question read-only."""
from __future__ import annotations

from dataclasses import dataclass, replace

from .draft_turn import explicit_current_draft_edits, has_business_question, requires_existing_draft, turn_segments
from .interaction_plan import InteractionPlan
from .parameter_intent import ParameterDecision
from .types import IntentRouteResult


@dataclass(frozen=True)
class DraftRoute:
    route: IntentRouteResult
    strict: bool
    edit_ids: tuple[int, ...]
    needs_draft: bool
    followup: InteractionPlan | None


def _remaining_question(text, plan, edits):
    parts = turn_segments(text)
    reads = tuple(
        number for number in plan.read_segments
        if number not in edits and (
            has_business_question(parts.get(number, "")) or parts.get(number, "").endswith(("?", "？"))
        )
    )
    return replace(plan, read_segments=reads) if reads else None


def project_draft_route(text, route, decision: ParameterDecision, *, has_draft, strict, off_topic):
    """An explicit field instruction can replace a plan, never extend its permissions."""
    plan = route.interaction_plan
    if decision.write and (
        decision.strict or decision.fields or not plan or plan.operation != "WRITE"
        or plan.request_scope in {"off_topic", "reported"}
    ):
        route = IntentRouteResult("WRITE", 1.0, "explicit_parameter_instruction", source="intake_evidence")
        plan = None
        strict = strict or decision.strict

    edits = explicit_current_draft_edits(text)
    followup = None
    if edits and plan and plan.operation == "READ":
        followup = _remaining_question(text, plan, edits)
        if has_draft:
            plan = replace(
                plan, operation="WRITE", dialogue_mode="task_collection", query_intent=None,
                request_scope="mixed_off_topic" if off_topic else "mixed",
                write_segments=edits, read_followup=followup,
            )
            route = plan.to_intent_route_result()

    needs_draft = bool(edits) or bool(
        plan and plan.request_scope not in {"off_topic", "reported"}
        and plan.operation in {"WRITE", "CLARIFY"} and requires_existing_draft(text)
    )
    return DraftRoute(route, strict, edits, needs_draft, followup)
