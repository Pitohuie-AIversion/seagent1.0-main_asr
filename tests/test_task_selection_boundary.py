"""DG40: a new draft must get only its task selectors from the first extraction."""
import json

import pytest

from src import dialogue_manager
from src.extractor import ParameterExtractor
from src.knowledge_retriever import KnowledgeBase
from tests.interaction_plan_support import ScriptedLLM, extraction_result, slot_candidate
from tests.test_trial_intent_decisions import manager

TASK = slot_candidate("task_type", "管缆巡检")
KEY = slot_candidate("task_type_key", "pipeline_inspection")
OBS = "OBSROV-75-001"
OTHER = "LROV-150-002"
BAD = slot_candidate("equipment_unit_id", OTHER)
MODEL = slot_candidate("equipment_type", "轻型工作级深海机器人 150HP")
FAMILY = slot_candidate("equipment_family", "轻型工作级深海机器人")
TOOL = "多波束声呐系统"
CREATE = "创建管缆巡检，水深300米"


@pytest.fixture(scope="module")
def kb():
    return KnowledgeBase()


@pytest.fixture(params=[False, True], ids=["legacy", "v2"])
def mode(monkeypatch, request):
    monkeypatch.setattr(dialogue_manager, "is_task_patch_v2_enabled", lambda: request.param)
    monkeypatch.setattr(dialogue_manager, "is_normalization_contract_v2_enabled", lambda: request.param)


def select(raw):
    llm = ScriptedLLM(extractions=[raw])
    result = ParameterExtractor(llm).extract_updates(CREATE, {}, None, {"管缆巡检": "pipeline_inspection"})
    assert len(llm.extract_calls) == 1
    assert not result["list_mutations"] and not result["unresolved"]
    assert not result.get("rejected_device")
    return {item["canonical_key"]: item["normalized_value"] for item in result["slot_candidates"]}


@pytest.mark.parametrize("field,value", [
    ("equipment_class", "work_rov"), ("equipment_family", FAMILY["normalized_value"]),
    ("equipment_type", MODEL["normalized_value"]), ("equipment_model", MODEL["normalized_value"]),
    ("equipment_unit_id", OTHER), ("equipment_name", "轻型工作级深海机器人150HP-002"),
    ("rov_description", "工作级机器人"), ("raw_oilfield_name", "流花油田"),
    ("oilfield_name", "流花油田"), ("payload", [TOOL]), ("water_depth", 900),
    ("start_time", "2030-01-01T03:00:00+08:00"),
])
def test_only_task_selectors_reach_normalized_output(field, value):
    assert select(extraction_result(TASK, slot_candidate(field, value), KEY)) == {
        "task_type": "管缆巡检", "task_type_key": "pipeline_inspection",
    }


@pytest.mark.parametrize("raw,expected", [
    ({"task_type": "管缆巡检", "equipment_unit_id": OTHER}, {"task_type": "管缆巡检"}),
    ([KEY, BAD], {"task_type_key": "pipeline_inspection"}),
    ({"slot_candidates": BAD}, {}),
    (extraction_result(TASK, list_mutations=[{"action": "add", "field": "payload", "value": TOOL}]),
     {"task_type": "管缆巡检"}),
], ids=["flat", "array", "singleton", "mutation"])
def test_selection_response_shapes(raw, expected):
    assert select(raw) == expected


@pytest.mark.parametrize("with_task", [True, False], ids=["explicit", "fallback"])
def test_transaction_boundary_even_if_extractor_bypassed(kb, mode, monkeypatch, with_task):
    dm = manager(kb)
    extract = dm.extractor.extract_updates
    stages = []

    def bypass(message, state, **kwargs):
        stages.append(kwargs["task_type_key"])
        if kwargs["task_type_key"] is None:
            return extraction_result(*([TASK] if with_task else []), BAD,
                                     list_mutations=[{"action": "add", "field": "payload", "value": TOOL}])
        assert not any(key.startswith("equipment_") for key in state)
        return extract(message, state, **kwargs)

    monkeypatch.setattr(dm.extractor, "extract_updates", bypass)
    reply = dm.process(CREATE)
    assert stages == [None, "pipeline_inspection"]
    assert dm.task_state["water_depth"] == 300
    assert not dm.task_state.get("payload") and OTHER not in reply
    assert not dm.task_state.get("equipment_unit_id")


@pytest.mark.parametrize("other", [
    slot_candidate("task_type", "管缆埋设"),
    slot_candidate("task_type_key", "pipeline_burial"),
], ids=["duplicate", "mismatched-key"])
def test_conflicting_selectors_stop_before_business_extraction(kb, mode, other):
    dm = manager(kb, results=[extraction_result(TASK, BAD, other)])
    reply = dm.process(CREATE)
    assert "冲突" in reply and OTHER not in reply
    assert len(dm.llm.extract_calls) == 1
    assert not dm.pending_fields and dm.slot_store.version == 0
    assert not dm.last_turn_result["committed"]
    assert not dm.task_state.get("task_type_key") and not dm.task_state.get("water_depth")


@pytest.mark.parametrize("first,second", [
    ((TASK, BAD), ()),
    ((BAD,), (BAD,)),
    ((TASK, BAD), (slot_candidate("equipment_unit_id", OBS),)),
    ((KEY, MODEL), (BAD,)),
    ((TASK, FAMILY), ()),
    ((TASK,), (BAD,)),
], ids=["first", "both-fallback", "second-correct", "model-and-id", "family", "second-only"])
@pytest.mark.parametrize("tools", [True, False], ids=["DG40", "no-tools"])
def test_dg40_phase_faults(kb, mode, first, second, tools):
    dm = manager(kb, results=[extraction_result(*first), extraction_result(*second)])
    text = f"创建管缆巡检，机器人编号{OBS}，水深300米"
    if tools:
        text += f"，携带工具为{TOOL}"
    reply = dm.process(text, request_id="dg40")
    assert len(dm.llm.extract_calls) == 2
    assert OTHER not in dm.llm.extract_calls[1][0]["content"]
    assert OBS in reply and OTHER not in reply and "冲突" not in reply
    state = dm.task_state
    assert state["equipment_unit_id"] == OBS
    assert state["equipment_type"] == "观察级深海机器人 75HP"
    assert state["equipment_family"] == "观察级深海机器人"
    assert state["water_depth"] == 300 and state["task_type_key"] == "pipeline_inspection"
    assert (state.get("payload") or []) == ([TOOL] if tools else [])
    assert dm.slot_store.version == 1 and not dm.final_result and not dm.turn_control_request
    restored = manager(kb)
    restored.load_snapshot(json.loads(json.dumps(dm.export_snapshot())), resume_draft=True)
    assert restored.task_state == state and restored.slot_store.version == 1
