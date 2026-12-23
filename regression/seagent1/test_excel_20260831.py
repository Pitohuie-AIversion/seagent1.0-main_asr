"""Dialogue regressions for the numbered Excel rows, including empty model output."""
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from src.knowledge_retriever import KnowledgeBase
from src.prompts import PUBLIC_IDENTITY_REPLY
from src.simulated_time import evaluate_at
from src.turn_decisions import device_intent
from src.ui_state_builder import build_frontend_ui_state
from tests.interaction_plan_support import make_plan
from tests.test_trial_intent_decisions import manager, restored


@pytest.fixture(scope="module")
def kb():
    return KnowledgeBase()


def pipeline(kb):
    dm = manager(kb)
    dm.process("创建管缆巡检任务，水深300米。")
    return dm


def payload(dm):
    return next(s for s in build_frontend_ui_state(dm)["slots"] if s["key"] == "payload")


@pytest.mark.parametrize("name", ["观察级ROV", "观察级 rov", "观察级机器人"])
def test_x01_class_does_not_select_first_family(kb, name):
    dm = pipeline(kb)
    message = "用" + name + "。"
    intent = device_intent(message, kb)
    assert intent.robot_class == "observation_rov" and not intent.family
    assert kb._find_query_entity_targets(name)[1] == ["class:observation_rov"]
    answer = dm.process(message)
    assert "观察级深海机器人" in answer and "轻型工作级深海机器人" in answer
    assert not {"equipment_family", "equipment_type", "equipment_unit_id"} & dm.task_state.keys()
    dm.process("指定机器人编号OBSROV-75-001")
    assert dm.task_state["equipment_unit_id"] == "OBSROV-75-001"


@pytest.mark.parametrize("text", ["你好", "你具备什么样的能力", "你具备什么能力？", "系统能干什么"])
def test_x06_x16_short_answer_never_extracts_or_generates(kb, text):
    dm = manager(kb)
    assert dm.process(text) == PUBLIC_IDENTITY_REPLY
    assert len(dm.llm.classify_calls) <= 1
    assert not dm.llm.chat_calls and not dm.llm.extract_calls
    assert not dm.task_state.get("task_type_key")


@pytest.mark.parametrize("seconds,near", [(3599, True), (3600, True), (3601, False)])
def test_x08_one_hour_boundary(kb, seconds, near):
    now = datetime(2026, 8, 31, 23, 35)
    with evaluate_at(now):
        assert manager(kb).validator._is_task_start_now(
            {"start_time": (now + timedelta(seconds=seconds)).isoformat()}) is near


def test_x14_named_then_custom_area_survives_refresh(kb):
    dm = manager(kb)
    dm.process("创建采油树控制面板插入任务，油田为陵水17-2气田。")
    state = restored(dm).task_state
    assert state["oilfield_name"] == "陵水17-2气田"
    assert state["oilfield_coordinates"] == dm.oilfield_linker.evaluate_context(
        entity_id="lingshui_17_2").default_coordinates
    dm = restored(dm)
    dm.process("海域改为试验海域，油田经纬度为(17.89,111.45)。")
    state = restored(dm).task_state
    assert state["oilfield_name"] == "试验海域" and not state.get("oilfield_entity_id")
    assert state["oilfield_coordinates"] == {"lat": 17.89, "lon": 111.45}


def test_x14_known_alias_on_active_draft(kb):
    dm = manager(kb)
    dm.process("创建采油树控制面板插入任务。")
    dm.process("油田名称为LH11-1。")
    assert dm.task_state["oilfield_name"] == "流花11-1油田"
    assert dm.task_state["oilfield_coordinates"] == {"lat": 20.815, "lon": 115.735}


@pytest.mark.parametrize("message", ["修改携带工具", "需要修改携带工具。", "请重新选择载荷"])
def test_x02_x03_x18_x20_reopen_with_previous_selection(kb, message):
    dm = pipeline(kb)
    dm.process("指定机器人编号OBSROV-75-001")
    dm.process("添加侧扫声呐系统")
    before = dm.task_state.copy()
    assert before["payload"] == ["侧扫声呐系统"]
    answer = dm.process(message)
    assert "卡片" in answer and dm.task_state == before
    slot = payload(restored(dm))
    assert slot["selection_requested"] and slot["value"] == before["payload"]
    assert slot["onboard_payload_groups"] and "激光标尺" in slot["allowed_values"]
    dm.process("确认选择携带工具：侧扫声呐系统、激光标尺")
    assert set(restored(dm).task_state["payload"]) == {"侧扫声呐系统", "激光标尺"}
    assert not payload(dm).get("selection_requested")


def test_x04_x12_recommendation_and_incomplete_publish(kb):
    dm = pipeline(kb)
    before = dm.task_state.copy()
    reply = dm.process("请推荐一台合适的机器人。")
    domain = kb.get_feasible_robot_selection_domain("pipeline_inspection", before)
    expected = {u["unit_id"] for group in domain["classes"] for family in group["families"]
                for variant in family["variants"] for u in variant["units"]}
    assert len(expected) > 1 and {s.split(". ", 1)[1] for s in reply.splitlines() if ". " in s} == expected
    assert dm.task_state == before
    assert "补齐" in dm.process("确认发布")
    assert dm.phase == "collecting" and not build_frontend_ui_state(dm)["actions"]["can_publish"]


@pytest.mark.parametrize("age", [1799, 1800, 1801])
def test_x08_x10_field_expiry(age):
    from src.telemetry_observations import DEFAULT_MAX_AGE_SECONDS, observation_problems
    now = datetime.fromisoformat("2026-08-31T23:35:00+08:00")
    values = {"water_current_velocity": 0.1, "water_turbidity": 1}
    values["_observations"] = {
        k: dict(source="sensor", quality="good", received_at=now.isoformat(),
                observed_at=(now - timedelta(seconds=age if k == "water_turbidity" else 0)).isoformat())
        for k in values
    }
    issues = observation_problems(values, now, {"environment": DEFAULT_MAX_AGE_SECONDS})
    assert set(issues) == ({"water_turbidity"} if age > 1800 else set())


@pytest.mark.parametrize("text", ["不要改油田为流花11-1油田", "油田为陵水17-2气田吗？",
                                 "如果油田为流花11-1油田", "区域为A区，坐标(91,110)", "海域改为A区，坐标(15,181)"])
def test_x14_x19_area_assignment_requires_complete_in_range_evidence(kb, text):
    assert not manager(kb).oilfield_linker.explicit_area(text)


@pytest.mark.parametrize("text", ["请帮我创建水下婚纱摄影任务。", "帮我订两张明天去北京的机票",
                                 "新建一项海底旅拍任务", "给我预订一张高铁票"])
@pytest.mark.parametrize("operation", ["READ", "WRITE"])
def test_x17_redirect_outside_templates(kb, text, operation):
    dm = manager(kb, make_plan(operation))
    answer = dm.process(text)
    assert "水下" in answer and "请描述" in answer
    assert not dm.task_state.get("task_type_key")


def test_x20_reopen_requires_explicit_instruction(kb):
    from src.payload_editor import requests_selector
    for text in ("不要修改工具", "怎么修改载荷？", "修改载荷为激光标尺", "如果修改载荷"):
        assert not requests_selector(text)


def test_excel_register_covers_every_row():
    from scripts.test_pipeline import EXCEL_ROWS, MAINTAINED
    root = Path(__file__).resolve().parents[2]
    assert [int(row[0]) for row in EXCEL_ROWS] == list(range(1, 21))
    for _, title, expected, files in EXCEL_ROWS:
        assert title and expected and files
        for name in files.split():
            path = f"tests/test_{name}.py"
            assert path in MAINTAINED and (root / path).is_file()


def test_x14_later_non_location_edit_preserves_explicit_point(kb):
    dm = manager(kb)
    dm.process("创建采油树控制面板插入任务。")
    dm.process("油田为流花11-1油田，坐标(20.812,115.732)。")
    point = {"lat": 20.812, "lon": 115.732}
    assert dm.task_state["oilfield_coordinates"] == point
    dm = restored(dm)
    dm.process("水深改为300米。")
    assert dm.task_state["water_depth"] == 300
    assert dm.task_state["oilfield_coordinates"] == point
    dm.process("油田改为陵水17-2气田。")
    assert dm.task_state["oilfield_coordinates"] == {"lat": 17.525, "lon": 110.15}
