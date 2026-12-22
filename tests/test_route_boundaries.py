"""Route punctuation must not consume a date or authorize a different field."""
import json

import pytest

from regression.seagent1.coordinate_cases import DATA
from src.coord_parser import inspect_route
from tests.test_coordinate_evidence import END, OTHER, START, draft, inject, kb

PAIR = {"start_point": START, "end_point": END}
WEST = {"lat": -17.6, "lon": -111.0}


@pytest.mark.parametrize("separator,ending", [
    (". ", "."), (". ", ""), ("; ", "."), ("; ", ""), ("。", "。"), (", ", ""),
])
@pytest.mark.parametrize("first,second,start", [
    ("Start point: 17.60 S, 111.00 W", "End point: 111.10 E, 17.70 N", WEST),
    ("End point: 111.10 E, 17.70 N", "Start point: 17.60 S, 111.00 W", WEST),
    ("起点(17.6,111)", "终点(17.7,111.1)", START),
])
def test_punctuation_permutations(first, second, start, separator, ending):
    edit = inspect_route(first + separator + second + ending, {})
    assert edit.standalone and edit.points == {"start_point": start, "end_point": END}


@pytest.mark.parametrize("label", ["start point", "end point", "starting position", "ending coordinates"])
@pytest.mark.parametrize("link", [" to ", ": ", " TO "])
@pytest.mark.parametrize("ending", ["", "."])
def test_named_endpoint_owns_its_connector(label, link, ending):
    key = "start_point" if label.startswith("start") else "end_point"
    edit = inspect_route(f"Change the {label}{link}(17.70,111.10){ending}", PAIR)
    assert edit.standalone and edit.points == {key: END}


@pytest.mark.parametrize("separator", ["， ", "；", " ", ", ", "; ", ". ", "。", "\n"])
@pytest.mark.parametrize("when", ["2026年12月25日10点05分开始，当天15点结束。",
                                  "2030-10-10T09:00:00", "2030/10/10 13:00"])
def test_next_date_belongs_to_the_time_parser(separator, when):
    edit = inspect_route("起点(17.6,111)，终点(17.7,111.1)" + separator + when, {})
    assert edit.points == PAIR and not edit.standalone


@pytest.mark.parametrize("text", [
    "from (17.6,111) to (17.7,111.1).",
    "Start point (17.6,111) to (17.7,111.1).",
    "起点(17.6,111).终点(17.7,111.1).",
    "起点17.6,111.0. 终点17.7,111.1.",
])
def test_connectors_between_two_values_are_preserved(text):
    edit = inspect_route(text, {})
    assert edit.standalone and edit.points == PAIR


@pytest.mark.parametrize("suffix", [
    ".2", "..", ". (18,112)", "，17.8,111.3", " 2026", "，2026-12", "，2026年12月",
    "，2026-12-251", "2026年12月25日", "，2026-12/25", "，-18", "，+120", "，纬度18，经度112",
    "，(17.8,111.2)", "，终点(17.8,111.2)", ". 终点(91,111)", ". 终点不变",
])
def test_extra_numbers_or_conflicts_still_reject_the_whole_route(suffix):
    edit = inspect_route("起点(17.6,111)，终点(17.7,111.1)" + suffix, {})
    assert edit.issue and not edit.points


@pytest.mark.parametrize("plan", ["READ", "WRITE", "partial", "CLARIFY", "reported"])
@pytest.mark.parametrize("which", ["start", "end"])
def test_english_edit_keeps_other_fields_and_survives_refresh(kb, plan, which):
    dm = draft(kb)
    dm.process("起点(17.6,111)，终点(17.6,111)")
    before = dm.slot_store.version
    inject(dm, plan, ("start_point", OTHER), ("end_point", OTHER), ("water_depth", 700))
    dm.process(f"Change the {which} point to (17.70,111.10).", request_id="edit-route")
    expected = dict.fromkeys(PAIR, START)
    key = which + "_point"
    expected[key] = END
    assert dm.slot_store.version == before + 1
    assert dm.last_turn_result["committed"] == {key: END}
    assert dm.last_turn_result["request_id"] == "edit-route"
    restored = draft(kb)
    restored.load_snapshot(json.loads(json.dumps(dm.export_snapshot())), resume_draft=True)
    assert {k: restored.task_state[k] for k in PAIR} == expected
    assert restored.task_state["water_depth"] == 300


@pytest.mark.parametrize("text", [
    "Change the end point to (17.70,111.10)?",
    "Do not change the end point to (17.70,111.10).",
    "If you change the start point to (17.70,111.10).",
    "起点(17.6,111). 终点(17.7,111.1). 先别改",
    "起点(17.6,111). 终点(17.7,111.1). 19,110",
])
def test_misleading_write_plan_leaves_draft_unchanged(kb, text):
    dm = draft(kb)
    before = dm.task_state.copy(), dm.slot_store.version
    inject(dm, "WRITE", ("start_point", OTHER), ("end_point", OTHER))
    dm.process(text)
    assert (dm.task_state, dm.slot_store.version) == before


def test_existing_500_coordinates_against_frozen_expected_state():
    for line in DATA.read_text(encoding="utf-8").splitlines():
        case = json.loads(line)
        setup = case["setup"]
        initial = inspect_route(setup, {}).points if isinstance(setup, str) else {}
        edit = inspect_route(case["text"], initial)
        if case["kind"] in {"invalid", "hold"}:
            assert not edit.points, case["id"]
        assert initial | edit.points == case["expected"], case["id"]
