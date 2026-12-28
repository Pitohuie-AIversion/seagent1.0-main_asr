from datetime import datetime
import json
from pathlib import Path

import pytest

from regression.seagent1.novice_traces.read import read_sessions
from src.simulated_time import evaluate_at
from src import payload_editor, time_decision, worksheet_options
from src.coord_parser import parse_coord_value
from src.knowledge_retriever import KnowledgeBase
from src.output_builder import OutputBuilder
from tests.test_trial_intent_decisions import manager


@pytest.fixture(scope="module")
def kb():
    return KnowledgeBase()


def test_admin_depth_tools_and_model_selection(kb):
    archive = Path(__file__).resolve().parents[1] / "regression/seagent1/human_reports/admin-0d58426.json"
    turns = json.loads(archive.read_text(encoding="utf-8"))
    model_choice = turns["req_2aca7db8793d198f"]["message"]
    dm = manager(kb)
    dm.process("创建管缆埋设任务")
    dm.process("水深600米")
    before = dm.slot_store.version
    for request_id in ("req_0721882c72aa7db3", "req_e7c434383e69e511"):
        reply = dm.process(turns[request_id]["message"])
        tools = worksheet_options.visible_menu(dm)["items"]
        allowed = kb.get_rov("特种工作级深海机器人 600HP")["supported_payloads"]
        displayed = [row.partition(". ")[2] for row in reply.splitlines() if row.partition(". ")[0].isdigit()]
        assert set(displayed) == set(tools) == set(allowed)
        assert "单目水下成像系统" not in tools
    reply = dm.process(turns["req_0554ae8cb11eb314"]["message"])
    assert "特种工作级深海机器人" in reply and "履带式" not in reply
    assert worksheet_options.visible_menu(dm)["items"] == ["特种工作级深海机器人"]
    reply = dm.process(model_choice)
    assert all(s in reply for s in ("600", "500", "特种工作级深海机器人"))
    assert "单目水下成像系统" not in reply and dm.slot_store.version == before
    dm.process(turns["req_cc3f8604ef20621c"]["message"])
    assert dm.task_state["payload"] == ["激光标尺", "机械扫描声呐"]
    reply = dm.process("那就选特种工作级深海机器人 600HP")
    assert "特种工作级深海机器人" in reply and "携带工具未变化" not in reply
    assert dm.task_state["equipment_type"] == "特种工作级深海机器人 600HP"
    assert dm.task_state["payload"] == ["激光标尺", "机械扫描声呐"]

    dm.process("水深改为400米")
    reply = dm.process(model_choice)
    assert "1600HP" in reply and "单目水下成像系统" not in reply
    assert dm.task_state["equipment_type"] == "履带式海底重载作业机器人 1600HP"
    assert dm.task_state["payload"] == ["激光标尺", "机械扫描声呐"]


@pytest.fixture(scope="module")
def trials():
    wanted = {"01-1", "01-3", "01-4", "01-5", "02-2", "06-5", "07-2", "08-4", "13-4"}
    return {entry["session"]: list(map(json.loads, raw.splitlines())) for entry, raw in read_sessions()
            if entry["session"] in wanted}


@pytest.mark.parametrize("session,expected", [
    ("01-1", ["腐蚀检测探头", "双目水下成像系统", "侧扫声呐系统", "电磁检测传感器"]),
    ("01-3", ["六维力 / 力矩传感器"]),
    ("01-4", ["电磁检测传感器"]),
    ("01-5", ["阀门扭矩工具", "六维力 / 力矩传感器"]),
])
def test_novice_payload_selection(kb, trials, session, expected):
    turn = trials[session][-1]
    state = turn["before"]
    field = next(f for f in OutputBuilder(kb).get_required(state["task_type_key"], "normal", state)
                 if f["key"] == "payload")
    text = turn["message"]
    catalog = kb.assets["payload_catalog"]
    request = payload_editor.parse_request(text, catalog)
    if not request.edits:
        request = payload_editor.selection_reply(text, "这次准备携带哪些工具？", field, catalog)
    assert set(payload_editor.evaluate(request.edits, state.get("payload") or [], field, catalog)) == set(expected)


@pytest.mark.parametrize("session", ["06-5", "07-2", "13-4"])
def test_explicit_worksite_in_first_message(kb, trials, session):
    dm = manager(kb)
    with evaluate_at(datetime(2026, 12, 25, 18)):
        dm.process(trials[session][0]["message"])
    assert dm.task_state["task_type"] == "采油树控制面板拔出"
    assert dm.task_state["oilfield_coordinates"] == {"lat": 17.52, "lon": 110.15}
    assert dm.task_state["water_depth"] == 800


def test_explicit_point_and_calendar(trials):
    assert parse_coord_value("23E56N") == {"lat":56, "lon":23}
    now = datetime(2026,12,25,18)
    decision = time_decision.decide(trials["08-4"][0]["message"], {}, now)
    assert [c["normalized_value"] for c in decision.candidates] == ["2026-12-26T09:00:00", "2026-12-26T11:00:00"]
    assert time_decision.decide("明天（12月27日）上午九点开工", {}, now).issue
    for text in ("明天2026-12-26上午九点开工，持续两小时", "明天2026年12月26日上午九点开工，持续两小时"):
        assert time_decision.decide(text, {}, now).candidates[0]["normalized_value"] == "2026-12-26T09:00:00"


def test_named_tools_with_explanation_and_joined_selection(kb):
    state = {"equipment_type": "轻型工作级深海机器人 150HP"}
    field = next(f for f in OutputBuilder(kb).get_required("pipeline_inspection", "normal", state) if f["key"]=="payload")
    catalog = kb.assets["payload_catalog"]
    text = "携带工具方面，我需要侧扫声呐系统用于海底管线扫描，以及电磁检测传感器用于检测管道腐蚀情况。"
    req = payload_editor.parse_request(text,catalog)
    assert payload_editor.evaluate(req.edits, [], field, catalog) == ["侧扫声呐系统","电磁检测传感器"]


def test_catalogue_availability_uses_only_registered_units(kb, trials):
    dm = manager(kb)
    reply = dm.process(trials["02-2"][8]["message"])
    assert "WROV-250-001" in reply and "起止时间" in reply
    assert "WROV-250-002" not in reply and "WROV-250-003" not in reply
    assert not dm.task_state.get("equipment_unit_id")
