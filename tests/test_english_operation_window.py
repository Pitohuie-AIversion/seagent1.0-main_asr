from datetime import datetime, timezone

import pytest

from src.temporal.context.time_range_engine import parse_time_range
from src.temporal.temporal_parser import TemporalParser


@pytest.mark.parametrize('requested', [
    'on 1 December 2026, from 10:00 to 12:00 UTC',
    'on 1 December 2026, starting at 10:00 UTC and ending at 12:00 UTC',
    'on December 1, 2026 from 10:00 GMT until 12:00 GMT',
    'Work window: 2026-12-01T10:00:00Z to 2026-12-01T12:00:00Z',
    'Work window: 2026-12-01T14:00:00+04:00 to 2026-12-01T12:00:00Z',
])
def test_original_window_overrides_wrong_model_clocks(requested, monkeypatch):
    monkeypatch.setenv('SEAGENT_TIMEZONE', 'Asia/Shanghai')
    fields = {'start_time', 'end_time'}
    wrong = [dict(canonical_key=k, raw_value='10:00' if k=='start_time' else '12:00',
                  normalized_value='2026-11-30T10:00:00') for k in fields]
    slots, unresolved = TemporalParser.materialize_time_relation(
        wrong, None, {}, fields, 'Create a pipeline inspection '+requested+'. Use LROV-150-001.',
    )
    assert not unresolved
    assert {item['canonical_key']: item['normalized_value'] for item in slots} == {
        'start_time': '2026-12-01T18:00:00', 'end_time': '2026-12-01T20:00:00',
    }


@pytest.mark.parametrize('end,expected', [
    ('01:00', '2026-12-02T09:00:00'), ('01:00 UTC', '2026-12-02T09:00:00'),
    ('2026-12-02T04:00:00+03:00', '2026-12-02T09:00:00'),
])
def test_utc_midnight_and_shared_timezone(end, expected):
    result = parse_time_range('2026-12-01T22:00:00Z', None, end)
    assert result.success
    assert result.start_time.iso_string == '2026-12-02T06:00:00'
    assert result.end_time.iso_string == expected


def test_offset_aware_history_and_explicit_duration():
    old = datetime(2026, 12, 1, 10, tzinfo=timezone.utc)
    result = parse_time_range(None, '2小时', None, previous_start=old)
    assert result.success
    assert result.start_time.iso_string == '2026-12-01T18:00:00'
    assert result.end_time.iso_string == '2026-12-01T20:00:00'


@pytest.mark.parametrize('bad', [
    '31 February 2026 from 10:00 to 12:00 UTC',
    '1 December 2026 from 10:00 to 12:00 CST',
    '2026-12-01T10:00:00Z to 2026-11-30T12:00:00Z',
])
def test_unclear_or_impossible_window_needs_clarification(bad):
    slots, unresolved = TemporalParser.materialize_time_relation(
        [], None, {}, {'start_time','end_time'}, 'Schedule the inspection for '+bad+'.',
    )
    assert unresolved
    assert slots == []


def test_discussed_window_is_not_written():
    slots, _ = TemporalParser.materialize_time_relation([], None, {}, {'start_time','end_time'},
        'Add side-scan sonar. The previous inspection ran on 1 December 2026 from 10:00 to 12:00 UTC.')
    assert slots == []


@pytest.mark.parametrize(("window", "expected_start", "expected_end"), [
    ("1 December 2026 from 10:00 to 12:00 (UTC)", "2026-12-01T18:00:00", "2026-12-01T20:00:00"),
    ("1 December 2026 from 10:00 to 12:00 Europe/London", "2026-12-01T18:00:00", "2026-12-01T20:00:00"),
    ("1 July 2026 from 10:00 to 12:00 Europe/London", "2026-07-01T17:00:00", "2026-07-01T19:00:00"),
    ("1 December 2026 from 10:00 to 12:00 Asia/Tokyo", "2026-12-01T09:00:00", "2026-12-01T11:00:00"),
    ("1 December 2026 from 10:00 to 12:00 UTC+4", "2026-12-01T14:00:00", "2026-12-01T16:00:00"),
    ("1 December 2026 from 23:00 to 01:00 on 3 December 2026 UTC", "2026-12-02T07:00:00", "2026-12-03T09:00:00"),
    ("1 December 2026 from 23:00 to 3 December 2026 at 01:00 UTC", "2026-12-02T07:00:00", "2026-12-03T09:00:00"),
    ("1 December 2026 from 10:00 to 12:00 on the same day UTC", "2026-12-01T18:00:00", "2026-12-01T20:00:00"),
])
def test_shared_zone_and_explicit_calendar_date(window, expected_start, expected_end, monkeypatch):
    monkeypatch.setenv("SEAGENT_TIMEZONE", "Asia/Shanghai")
    slots, unresolved = TemporalParser.materialize_time_relation(
        [], None, {}, {"start_time", "end_time"}, f"Schedule the inspection for {window}.",
    )
    assert not unresolved
    assert {slot["canonical_key"]: slot["normalized_value"] for slot in slots} == {
        "start_time": expected_start, "end_time": expected_end,
    }


@pytest.mark.parametrize("window", [
    "1 July 2026 from 10:00 to 12:00 bst",
    "1 December 2026 from 10:00 to 12:00 Mars/Jezero",
    "1 December 2026 from 23:00 to 01:00 on the same day UTC",
    "1 December 2026 from 23:00 to 01:00 on 1 December 2026 UTC",
    "29 March 2026 from 01:30 to 03:00 Europe/London",
    "25 October 2026 from 01:30 to 03:00 Europe/London",
])
def test_uncertain_source_zone_or_impossible_local_clock_requires_clarification(window, monkeypatch):
    monkeypatch.setenv("SEAGENT_TIMEZONE", "Asia/Shanghai")
    slots, unresolved = TemporalParser.materialize_time_relation(
        [], None, {}, {"start_time", "end_time"}, f"Schedule the inspection for {window}.",
    )
    assert unresolved
    assert slots == []
