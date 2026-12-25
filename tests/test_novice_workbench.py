from datetime import datetime

import pytest

from src import payload_editor, time_decision, worksheet_options
from src.coord_parser import parse_coord_value
from src.intake_evidence import inspect_form
from src.knowledge_retriever import KnowledgeBase
from src.output_builder import OutputBuilder
from tests.test_trial_intent_decisions import manager


@pytest.fixture(scope="module")
def kb():
    return KnowledgeBase()


def test_admin_depth_tools_and_model_selection(kb):
    dm = manager(kb)
    dm.process("创建管缆埋设任务")
    dm.process("水深600米")
    before = dm.slot_store.version
    for question in ("可携带工具有哪些？", "当前任务和设备支持的选配工具有哪些？"):
        dm.process(question)
        tools = worksheet_options.visible_menu(dm)["items"]
        allowed = kb.get_rov("特种工作级深海机器人 600HP")["supported_payloads"]
        assert set(tools) == set(allowed)
        assert "单目水下成像系统" not in tools
    dm.process("支持当前任务的作业机器人系列有哪些")
    assert worksheet_options.visible_menu(dm)["items"] == ["特种工作级深海机器人"]
    reply = dm.process("那就选履带式海底重载作业机器人 1600HP")
    assert all(s in reply for s in ("600", "500", "特种工作级深海机器人"))
    assert dm.slot_store.version == before
    dm.process("携带激光标尺 机械扫描声呐")
    assert dm.task_state["payload"] == ["激光标尺", "机械扫描声呐"]
    reply = dm.process("那就选特种工作级深海机器人 600HP")
    assert "特种工作级深海机器人" in reply and "携带工具未变化" not in reply
    assert dm.task_state["equipment_type"] == "特种工作级深海机器人 600HP"
    assert dm.task_state["payload"] == ["激光标尺", "机械扫描声呐"]


@pytest.mark.parametrize("model,task,text,expected", [
    ("轻型工作级深海机器人 150HP", "pipeline_inspection",
     "其他传感器 → 电磁检测传感器。所有替换项维持默认不替换，声学传感器、导航传感器、作业工具、独立采样器均不添加。", ["电磁检测传感器"]),
    ("通用工作级深海机器人 250HP", "tree_valve_operation",
     "末端执行器（替换）替换目标选阀门扭矩工具；其他传感器勾选六维力/力矩传感器。", ["阀门扭矩工具", "六维力 / 力矩传感器"]),
    ("通用工作级深海机器人 250HP", "tree_valve_operation", "六维力 / 力矩传感器", ["六维力 / 力矩传感器"]),
])
def test_novice_payload_selection(kb, model, task, text, expected):
    field = next(f for f in OutputBuilder(kb).get_required(task, "normal", {"equipment_type":model}) if f["key"]=="payload")
    catalog = kb.assets["payload_catalog"]
    request = payload_editor.parse_request(text, catalog)
    if not request.edits:
        request = payload_editor.selection_reply(text, "这次准备携带哪些工具？", field, catalog)
    assert payload_editor.evaluate(request.edits, [], field, catalog) == expected


def test_explicit_point_and_calendar(kb):
    msg = ("你好，我需要创建一个新的作业工单。作业目标是取出陵水17-2气田A03井井口采油树控制面板，"
           "作业点坐标(17.52,110.15)，水深800米，计划后天上午十点开工，预计作业时长4小时。")
    assert inspect_form(msg, kb).task == "采油树控制面板拔出"
    assert parse_coord_value("23E56N") == {"lat":56, "lon":23}
    now = datetime(2026,12,25,18)
    decision = time_decision.decide("计划明天（12月26日）上午九点开工，预计作业时长2小时。", {}, now)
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


def test_catalogue_availability_uses_only_registered_units(kb):
    dm = manager(kb)
    reply = dm.process("请帮我查一下通用工作级深海机器人系列下，明天上午有哪些可用的单机，最好能列出编号和当前状态。")
    assert "WROV-250-001" in reply and "起止时间" in reply
    assert "WROV-250-002" not in reply and "WROV-250-003" not in reply
    assert not dm.task_state.get("equipment_unit_id")
