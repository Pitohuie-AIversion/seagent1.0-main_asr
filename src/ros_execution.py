"""Pre-execution review for an immutable, archived ROS work order."""

from datetime import datetime
from hmac import compare_digest

from mcp.core.sealien_protocol import ProtocolValidationError, validate_valve_operation
from src.dispatch_journal import DispatchPreflightBlocked, DispatchStateError, intent_digest
from src.exceptions import StateSelectorError, StateSnapshotValidationError
from src.ros_policy import live_ros_policy  # compatibility export
from src.safety_checks import verify_immediate_checks
from src.simulated_time import evaluate_at, uses_system_clock
from src.task_intent_builder import needs_runtime_validation
from src.task_time import task_instant
from src.telemetry_observations import (
    OBSERVATIONS, observation_age_limits, observation_problem_message, observation_problems,
)
from src.validator import TaskValidator, is_telemetry_readiness



class ExecutionReviewRequired(DispatchPreflightBlocked):
    def __init__(self, message: str, *, state: str = "BLOCKED", **details):
        super().__init__(message)
        self.details = {"state": state, "message": message, **details}


def task_time(intent: dict, field: str) -> datetime | None:
    value = (intent.get("time") or {}).get(field)
    if value is None:
        return None
    return task_instant(value)


def _check_valve_operation(intent: dict) -> None:
    try:
        validate_valve_operation(intent)
    except ProtocolValidationError as exc:
        raise ExecutionReviewRequired(str(exc), retry_allowed=False) from exc


def check_schedule(intent: dict, now: datetime) -> None:
    _check_valve_operation(intent)
    now = task_instant(now)
    start, end = task_time(intent, "start"), task_time(intent, "end")
    if end is not None and now >= end:
        raise ExecutionReviewRequired("任务时间窗口已经结束，请重新规划", retry_allowed=False)
    if start is not None and now < start:
        raise ExecutionReviewRequired("任务已归档，须在计划时间到达后显式复检并下发",
                                      state="SCHEDULED", scheduled_for=start.isoformat(), retry_allowed=True)


def review_scheduled(intent: dict, kb, now: datetime) -> dict:
    """Revalidate the original plan against current registered resources."""
    check_schedule(intent, now)
    runtime = intent["conditions"]["runtime_validation"]
    task_state = runtime.get("task_state")
    if not isinstance(task_state, dict) or not task_state:
        raise ExecutionReviewRequired("历史工单缺少可核验的执行上下文", state="DEFERRED", retry_allowed=False)
    with evaluate_at(now):
        result = TaskValidator(kb).validate_task(task_state, purpose="runtime_execution", require_complete=True)
    violations = [violation.to_dict() for violation in result.violations or []]
    hard = result.overall_status not in {"valid", "warning", "blocked_soft"} or any(
        v["severity"] == "hard" for v in violations
    )
    review = {
        "intent_id": intent["intent_id"],
        "validation_fingerprint": result.validation_fingerprint,
        "checks": result.checks,
        "state_snapshot": result.state_snapshot,
        "violations": violations,
    }
    readiness = [violation.message for violation in result.violations if is_telemetry_readiness(violation)]
    if readiness:
        raise ExecutionReviewRequired("\n".join(readiness), review=review, retry_allowed=True)
    if hard:
        raise ExecutionReviewRequired("执行前校验未通过", review=review, retry_allowed=True)
    # C030 renders the current clock in its message. The observed start time,
    # threshold and all other structured fields still bind the decision.
    soft = [_risk_evidence(v) for v in violations if v["severity"] == "soft"]
    snapshot = result.state_snapshot or {}
    # A repeat measurement has fresh provenance but does not change the risk the operator saw.
    risk = {"intent_id": intent["intent_id"], "unit_id": snapshot.get("unit_id"),
            "status_ref": snapshot.get("status_ref"), "violations": soft}
    return {"review": review, "risk_token": intent_digest(risk) if soft else None}


def _risk_evidence(violation):
    if violation.get("check_type") == "start_time_not_in_past" and violation.get("observed_value"):
        return {key: value for key, value in violation.items() if key != "message"}
    return violation


def trial_validation_evidence(review):
    """Ignore only the simulator's repeated sample bookkeeping, after fresh validation."""
    snapshot = review.get("state_snapshot") or {}
    state = snapshot.get("state") or {}
    observations = state.get(OBSERVATIONS)
    if not observations or not all(item.get("source") == "internal_beta_simulator"
                                   for item in observations.values()):
        return review.get("validation_fingerprint")
    measurements = {key: value for key, value in state.items()
                    if key not in {OBSERVATIONS, "version", "updated_at", "update_timestamp"}}
    provenance = {field: {key: value for key, value in item.items()
                          if key not in {"observed_at", "received_at"}}
                  for field, item in observations.items()}
    return {"unit": snapshot.get("unit_id"), "ref": snapshot.get("status_ref"),
            "measurements": measurements, "provenance": provenance,
            "violations": [_risk_evidence(v) for v in review.get("violations", [])]}


def check_review_token(intent: dict, supplied: str | None) -> None:
    token = intent_digest(intent)
    if not isinstance(supplied, str) or not supplied.isascii() or not compare_digest(token, supplied):
        raise ExecutionReviewRequired("请先核对最新工单摘要并确认", confirmation_token=token, retry_allowed=True)


def validate_current_intent(intent: dict, kb, now: datetime) -> None:
    # Keep the freshness check immediately before writing the task frame.
    if needs_runtime_validation(intent):
        raise DispatchPreflightBlocked("执行前准入待完成")
    now = task_instant(now)
    start = task_time(intent, "start")
    if start is not None and start > now:
        raise DispatchPreflightBlocked("任务未到计划时间")
    _check_valve_operation(intent)
    end = task_time(intent, "end")
    if end is not None and end <= now:
        raise DispatchPreflightBlocked("任务时间窗口已经结束，请重新规划")
    validation = (intent.get("conditions") or {}).get("validation") or {}
    try:
        verify_immediate_checks(validation, intent.get("task_type"), kb.get_constraints())
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise DispatchPreflightBlocked(f"安全校验记录不完整，请重新准入：{exc}") from exc
    validated = validation.get("state_snapshot") or {}
    unit_id = validated.get("unit_id")
    if uses_system_clock() and (not unit_id or validated.get("state_version") is None):
        raise DispatchPreflightBlocked("实机工单缺少已核验的单机遥测快照，请重新准入")
    if unit_id and validated.get("state_version") is not None:
        try:
            with evaluate_at(now):
                current = kb.get_unit_state_snapshot(unit_id) or {}
        except (OSError, StateSelectorError, StateSnapshotValidationError) as exc:
            raise DispatchStateError("无法核对单机遥测，请重新校验任务后下发") from exc
        if current.get("status_ref") != validated.get("status_ref"):
            raise DispatchPreflightBlocked("单机遥测已变更，请重新校验任务后下发")
        state = current.get("state") or {}
        if OBSERVATIONS in state or uses_system_clock():
            problems = observation_problems(state, now, observation_age_limits(kb.constraints))
            if problems:
                raise DispatchPreflightBlocked(observation_problem_message(problems))
            archived_state = validated.get("state") or {}
            if OBSERVATIONS not in archived_state or _observation_values(state) != _observation_values(archived_state):
                raise DispatchPreflightBlocked("单机遥测已变更，请重新校验任务后下发")
            return
        if current.get("state_version") != validated["state_version"]:
            raise DispatchPreflightBlocked("单机遥测已变更，请重新校验任务后下发")
        if validated.get("updated_at") and current.get("updated_at") != validated["updated_at"]:
            raise DispatchPreflightBlocked("单机遥测时间戳已变更，请重新校验任务后下发")
        max_age = next((constraint.get("thresholds", {}).get("max_age_seconds")
                        for constraint in kb.constraints if constraint.get("id") == "C019"), None)
        if max_age is not None:
            try:
                updated_at = task_instant(current["updated_at"])
            except (KeyError, TypeError, ValueError) as exc:
                raise DispatchPreflightBlocked("缺少有效的单机遥测时间戳，请重新校验任务后下发") from exc
            if (now - updated_at).total_seconds() > max_age:
                raise DispatchPreflightBlocked("单机遥测已过期，请重新校验任务后下发")


def _observation_values(state):
    return {
        field: (state.get(field), item.get("source"), item.get("quality"), item.get("location"))
        for field, item in state[OBSERVATIONS].items()
    }
