"""Bug 01: a tool lookup cannot authorize a fleet ID or its live status."""
import re

import pytest

from src.device_authorization import menu
from src.knowledge_retriever import KnowledgeBase
from tests.interaction_plan_support import make_plan
from tests.test_trial_intent_decisions import manager

ORIGINAL = "有哪些匹配且可以选择的机器人编号？"
REGISTERED = "WROV-250-001"
FABRICATED = "1. GWROV-250-001 可用；2. OROV-75-001 可用。"


@pytest.fixture
def dm():
    plan = make_plan("READ", query_intent="TOOL_QUERY", subject_type="device",
                     subject_text="具体机器人编号")
    dm = manager(KnowledgeBase(), plan)
    dm.llm.default_reply = FABRICATED
    dm.process("创建采油树控制面板插入，水深300米，机号待定")
    assert dm.task_state["task_type_key"] == "tree_valve_operation"
    return dm


@pytest.mark.parametrize("question", [pytest.param(ORIGINAL, id="reported"), "这单能用哪几台？", "给我列出能选的机号"])
def test_displayed_unit_round_trip(dm, question):
    before = dm.task_state.copy(), dm.slot_store.version
    reply = dm.process(question)
    assert reply == menu([REGISTERED])
    assert (dm.task_state, dm.slot_store.version) == before
    unit = re.search(r"^1\. (\S+)$", reply, re.M)[1]
    dm.process(unit)
    assert dm.task_state["equipment_unit_id"] == unit
    assert not dm.final_result and not dm.turn_control_request


@pytest.mark.parametrize("choice", [REGISTERED, "第一台", "就用刚才那台"])
def test_withdrawn_candidate_requires_reselection(dm, monkeypatch, choice):
    assert dm.process("请推荐一台机器人") == menu([REGISTERED])
    fleet = dm.kb.robot_fleet
    monkeypatch.setitem(fleet, "fleet_units", [u for u in fleet["fleet_units"] if u["unit_id"] != REGISTERED])
    before = dm.task_state.copy(), dm.slot_store.version
    assert "重新选择" in dm.process(choice)
    assert (dm.task_state, dm.slot_store.version) == before


def test_restored_menu_accepts_unique_reference(dm):
    dm.process(ORIGINAL)
    restored = manager(dm.kb)
    restored.load_snapshot(dm.export_snapshot(), resume_draft=True)
    restored.process("就用刚才那台")
    assert restored.task_state.get("equipment_unit_id") == REGISTERED


def test_partial_hierarchy_narrows_candidates(dm):
    from src.turn_decisions import compatible_units

    task = "pipeline_inspection"
    light = {"equipment_family": "轻型工作级深海机器人"}
    assert compatible_units(dm.kb, task, light) == ["LROV-150-001", "LROV-150-002"]
    assert compatible_units(dm.kb, task, dict(light, equipment_class="AUV")) == []


def test_query_without_active_draft(dm):
    empty = manager(dm.kb)
    assert "请先创建任务" in empty.process(ORIGINAL)
    assert not empty.task_state.get("task_type_key")


def test_empty_menu_and_catalogue_read_error(dm, monkeypatch):
    monkeypatch.setitem(dm.kb.robot_fleet, "fleet_units", [])
    assert "暂无可选设备" in dm.process(ORIGINAL)

    def unavailable(*args):
        raise OSError("test catalogue unavailable")

    monkeypatch.setattr(dm.kb, "get_feasible_robot_selection_domain", unavailable)
    assert "暂时无法获取设备候选" in dm.process(ORIGINAL)
    assert not dm.task_state.get("equipment_unit_id")


def test_tool_evidence_cannot_generate_unit_status(dm):
    reply = dm.process("麻烦展开讲讲", request_id="wrong-route-tool-evidence")
    assert "TSS管缆跟踪系统" in reply
    assert "GWROV" not in reply and "可用" not in reply


def test_explicit_edit_before_listing(dm):
    reply = dm.process("把水深改为315米，再列出能选的机号")
    assert dm.task_state["water_depth"] == 315
    assert REGISTERED in reply and not dm.task_state.get("equipment_unit_id")


def test_http_menu_round_trip(dm, monkeypatch, tmp_path):
    import web_backend

    sid = "bug01-isolated-http"
    monkeypatch.setenv("SEAGENT_RESULT_DIR", str(tmp_path))
    monkeypatch.setenv("SEAGENT_DRAFT_DB", str(tmp_path / "draft.db"))
    dm = web_backend.DialogueManager(dm.llm, dm.kb, session_id=sid)
    monkeypatch.setitem(web_backend._sessions_manager, sid, dm)
    client = web_backend.app.test_client()

    def chat(message):
        response = client.post("/api/chat", json={"session_id": sid, "message": message})
        assert response.status_code == 200
        return response.get_json()

    initial = chat("创建采油树控制面板插入，水深300米，机号待定")
    version = initial["ui_state"]["slot_version"]
    listed = chat(ORIGINAL)
    assert listed["reply"] == menu([REGISTERED])
    assert listed["ui_state"]["slot_version"] == version
    assert listed["ui_state"]["slots"] == initial["ui_state"]["slots"]
    selected = chat(listed["reply"].splitlines()[1].split()[1])
    assert REGISTERED in selected["reply"]
    slot = next(s for s in selected["ui_state"]["slots"] if s["key"] == "equipment_unit_id")
    assert slot["value"] == REGISTERED and selected["ui_state"]["slot_version"] > version
    assert not dm.final_result and not dm.turn_control_request


def test_literal_from_edit_receipt_is_rechecked(dm, monkeypatch):
    reply = dm.process("把水深改为315米，再列出能选的机号")
    assert REGISTERED in reply
    fleet = dm.kb.robot_fleet
    monkeypatch.setitem(fleet, "fleet_units", [u for u in fleet["fleet_units"] if u["unit_id"] != REGISTERED])
    before = dm.slot_store.version
    assert "重新选择" in dm.process(REGISTERED)
    assert dm.slot_store.version == before and not dm.task_state.get("equipment_unit_id")
