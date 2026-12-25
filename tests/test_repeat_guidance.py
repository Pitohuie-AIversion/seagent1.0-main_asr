import pytest

from src.knowledge_retriever import KnowledgeBase
from src.ui_state_builder import build_frontend_ui_state
from tests.test_trial_intent_decisions import manager
from tests.interaction_plan_support import make_plan


@pytest.fixture
def dm():
    dm = manager(KnowledgeBase(), make_plan("READ", query_intent="TOOL_QUERY", subject_type="device",
                                            subject_text="机器人编号"))
    dm.process("创建采油树控制面板插入，机号待定")
    return dm


def test_repeated_registration_error_restore_and_success(dm):
    invalid = "指定机器人编号 GWROV-250-001"
    before = dm.task_state.copy(), dm.slot_store.version
    first = dm.process(invalid, request_id="one")
    assert "登记" in first and "目录里的单机编号" not in first
    other = manager(dm.kb)
    other.load_snapshot(dm.export_snapshot(), resume_draft=True)
    assert "目录里的单机编号" not in other.process(invalid, request_id="one")
    reply = other.process(invalid, request_id="two")
    assert "目录里的单机编号" in reply and "WROV-250-001" in reply
    assert build_frontend_ui_state(other)["robot_candidates"]["expanded"]
    assert (other.task_state, other.slot_store.version) == before
    assert "目录里的单机编号" not in dm.process("指定机器人编号 LROV-150-001")
    other.process("指定机器人编号 WROV-250-001")
    assert other.task_state["equipment_unit_id"] == "WROV-250-001"
    assert "目录里的单机编号" not in other.process(invalid)


def test_reasons_are_distinct_and_stale_choices_do_not_count(dm, monkeypatch):
    unknown, wrong = "指定机器人编号 GWROV-250-001", "指定机器人编号 LROV-150-001"
    dm.process(unknown)
    dm.process(wrong)
    assert "目录里的单机编号" not in dm.process(unknown)
    assert "点卡片选入" not in dm.process(wrong)
    assert "作业能力和本单要求不匹配" in dm.process(wrong)
    before = dm.export_snapshot()["field_attempts"]
    dm.process("LROV-150-001", unit_card=True)
    with monkeypatch.context() as patch:
        def offline(*args):
            raise OSError("unavailable")
        patch.setattr(dm.kb, "get_feasible_robot_selection_domain", offline)
        dm.process("WROV-250-001", unit_card=True)
    assert dm.export_snapshot()["field_attempts"] == before
    separate = manager(dm.kb)
    separate.process("创建采油树控制面板插入")
    assert "field_attempts" not in separate.export_snapshot()
    assert "目录里的单机编号" in separate.process("机号怎么填？")
    assert build_frontend_ui_state(separate)["robot_candidates"]["expanded"]


def test_time_help_reopens_even_when_old_end_is_filled(dm):
    dm.process("开始时间改为2027-01-12T09:00，持续2小时")
    msg = "结束时间改为2027-01-12T08:00"
    dm.process(msg)
    reply = dm.process(msg)
    assert "跨过午夜" in reply
    end = next(s for s in build_frontend_ui_state(dm)["slots"] if s["key"] == "end_time")
    assert end["repair"]["kind"] == "window" and end["value"].startswith("2027-01-12T11:00")
    dm.process("开始时间改为2027-01-12T09:00，结束时间改为2027-01-12T14:00")
    assert dm.task_state["end_time"].startswith("2027-01-12T14:00")
    assert "end_time" not in dm.field_attempts


def test_conflicting_depths_open_measurement_help(dm):
    message = "水深改为300米，水深改为400米"
    dm.process(message)
    assert "垂直距离" in dm.process(message)
    assert "water_depth" not in dm.task_state
    dm.process("水深改为300米")
    assert dm.task_state["water_depth"] == 300 and "water_depth" not in dm.field_attempts


def test_http_replay_is_one_attempt(dm, monkeypatch, tmp_path):
    from uuid import uuid4
    import web_backend

    sid = uuid4().hex
    monkeypatch.setenv("SEAGENT_DRAFT_DB", str(tmp_path / "draft.db"))
    session = web_backend.DialogueManager(dm.llm, dm.kb, session_id=sid)
    monkeypatch.setitem(web_backend._sessions_manager, sid, session)
    client = web_backend.app.test_client()
    client.post("/api/chat", json=dict(session_id=sid, message="创建采油树控制面板插入，机号待定"))
    data = dict(session_id=sid, message="指定机器人编号 GWROV-250-001", client_turn_id=uuid4().hex)
    for _ in range(2):
        reply = client.post("/api/chat", json=data)
        assert reply.status_code == 200 and "目录里的单机编号" not in reply.json["reply"]
    assert session.field_attempts["equipment_unit_id"]["count"] == 1
    reply = client.post("/api/chat", json=dict(data, client_turn_id=uuid4().hex))
    assert "目录里的单机编号" in reply.json["reply"]
    session.reset()
    assert not session.field_attempts


@pytest.mark.parametrize(("task", "field", "input_text", "kind"), [
    ("管缆巡检", "cable_type", "管缆类型为电力电缆，管缆类型为海底油气管道", "enum"),
    ("采油树控制面板插入", "wellhead_id", "井口编号B07，井口编号C08", "wellhead"),
])
def test_conflicting_assignments_have_field_specific_controls(task, field, input_text, kind):
    dm = manager(KnowledgeBase())
    dm.process("创建" + task)
    dm.process(input_text)
    dm.process(input_text)
    slot = next(s for s in build_frontend_ui_state(dm)["slots"] if s["key"] == field)
    assert slot["repair"]["kind"] == kind and not slot["value"]
