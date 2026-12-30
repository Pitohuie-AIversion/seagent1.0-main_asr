from datetime import datetime

from src.simulated_time import get_business_timezone
from src.time_decision import decide


def test_two_relative_boundary_edits_are_applied_atomically():
    now = datetime(2026, 12, 30, 22, 0, tzinfo=get_business_timezone())
    state = {
        "start_time": "2026-12-31T23:40:00",
        "end_time": "2027-01-01T01:10:00",
    }

    decision = decide(
        "把开始时间提前25分钟，结束时间推迟20分钟，其余不变。",
        state,
        now,
    )

    assert decision is not None
    assert decision.operation == "set_window"
    values = {item["canonical_key"]: item["normalized_value"] for item in decision.candidates}
    assert values == {
        "start_time": "2026-12-31T23:15:00",
        "end_time": "2027-01-01T01:30:00",
    }


def test_two_relative_boundary_edits_reject_an_invalid_window_atomically():
    now = datetime(2026, 12, 30, 22, 0, tzinfo=get_business_timezone())
    state = {
        "start_time": "2026-12-31T23:40:00",
        "end_time": "2027-01-01T01:10:00",
    }

    decision = decide(
        "开始时间推迟90分钟，结束时间提前60分钟。",
        state,
        now,
    )

    assert decision is not None
    assert decision.operation == "clarify"
    assert decision.issue
    assert not decision.candidates
