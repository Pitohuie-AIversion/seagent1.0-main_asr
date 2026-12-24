"""A catalogue answer must never be a task edit, admission decision or command."""
from copy import deepcopy

import pytest

from src.knowledge_retriever import KnowledgeBase
from src.publication_review import draft_version, publication_token
from src.ui_state_builder import build_frontend_ui_state
from tests.interaction_plan_support import make_plan, extraction_result, slot_candidate
from tests.test_trial_intent_decisions import manager, restored
from tests.test_workspace_continuity import workspace


@pytest.fixture(scope="module")
def kb():
    return KnowledgeBase()


@pytest.fixture(scope="module")
def inspection(kb):
    dm = manager(kb)
    dm.process("创建管缆巡检任务，水深300米。")
    dm.process("指定机器人编号OBSROV-75-001")
    assert dm.task_state["equipment_unit_id"] == "OBSROV-75-001"
    return dm


def test_legacy_class_rating_never_selects_a_model_or_overrides_a_new_subject(kb):
    dm = manager(kb)
    dm.task_state.update(task_type_key="pipeline_inspection", equipment_name="观察级ROV")
    answer = ask(dm, "它最大能下潜多少米？")
    assert "观察级深海机器人" in answer and "轻型工作级深海机器人" in answer
    assert "600 米" in answer and "3000 米" not in answer
    assert "凤凰座" in ask(dm, "凤凰座是什么？")
    assert "3000 米" in ask(dm, "它最大能下潜多少米？")
    dm.conversation_history.append({"role": "assistant", "content": "继续补充任务参数"})
    assert "请说明" in ask(dm, "它最大能下潜多少米？")


def business_state(dm):
    return deepcopy((dm.slot_store.export_snapshot(), dm.task_state, dm._last_built_json, dm._last_missing,
                     dm.phase, dm.mode, draft_version(dm), publication_token(dm, "test"),
                     dm._pending_urgency, dm.pending_fields, dm._job_choices, dm._pending_rov_candidates,
                     dm._blocking_violations, dm.final_result, dm.control_state, dm.last_control_request))


def ask(dm, text):
    before = business_state(dm)
    calls = len(dm.llm.extract_calls)
    reply = dm.process(text)
    assert before == business_state(dm)
    assert not dm.turn_control_request and len(dm.llm.extract_calls) == calls
    return reply


@pytest.mark.parametrize("phase", ["collecting", "confirming", "blocked_hard", "blocked_soft", "done", "rejected"])
@pytest.mark.parametrize("op", ["READ", "WRITE", "CLARIFY", "CONTROL"])
def test_identity_at_any_stage(inspection, phase, op):
    dm = restored(inspection)
    dm.phase = phase
    dm.llm.default_plan = make_plan(op)
    dm.llm.default_extraction = extraction_result(slot_candidate("water_depth", 3000))
    answer = ask(dm, "凤凰座是什么")
    assert all(word in answer for word in ("凤凰座", "特种工作级深海机器人", "600HP", "管缆埋设"))
    assert "已发布" not in answer
    assert build_frontend_ui_state(dm)["phase"] == phase


def test_catalogue_and_advice_in_same_draft(inspection):
    dm = restored(inspection)
    assert "600HP" in ask(dm, "请介绍一下凤凰座。")
    assert "3000 米" in ask(dm, "它最大能潜多深？")
    dm = restored(dm)
    tools = ask(dm, "它有哪些工具？")
    assert "凤凰座" in tools and "固有" in tools
    reply = ask(dm, "凤凰座适合本次管缆巡检吗？")
    assert "管缆巡检" in reply and "不" in reply and "不支持该维度" not in reply
    assert "600HP" in ask(dm, "系统有哪些机器人？")
    dm.process("把机器人换成凤凰座。")
    assert dm.task_state["equipment_unit_id"] == "OBSROV-75-001"


def test_other_pending_decisions_survive(kb):
    dm = manager(kb)
    dm.process("创建管缆巡检，水深220米，另外安排管缆埋设，水深310米")
    assert dm._job_choices
    ask(dm, "凤凰座是什么？")
    dm.process("第二个")
    assert dm.task_state["task_type_key"] == "pipeline_burial" and dm.task_state["water_depth"] == 310
    dm = manager(kb)
    dm._pending_urgency = True
    dm.pending_fields = {"water_depth": "300米"}
    assert "600HP" in ask(dm, "介绍一下凤凰座")


def test_explicit_status_target_wins_over_selected_unit(inspection, monkeypatch):
    dm = restored(inspection)
    seen = []
    monkeypatch.setattr(dm.kb, "get_robot_state_dict", lambda unit: seen.append(unit) or {})
    reply = ask(dm, "凤凰座一号机现在在线吗？")
    assert seen == ["SPECIAL-600-001"]
    assert "无法" in reply or "不可用" in reply


def test_mixed_explicit_edit_and_read(inspection):
    dm = restored(inspection)
    reply = dm.process("水深改为320米，顺便介绍一下凤凰座。")
    assert "320" in reply and "600HP" in reply
    assert dm.task_state["water_depth"] == 320 and dm.task_state["equipment_unit_id"] == "OBSROV-75-001"
    assert "凤凰座" not in str(dm.llm.extract_calls)
    assert dm.conversation_history[-2]["content"] == "水深改为320米，顺便介绍一下凤凰座。"


def test_control_with_question_never_publishes(inspection):
    dm = restored(inspection)
    dm.phase = "confirming"
    assert "600HP" in ask(dm, "凤凰座是什么？顺便帮我确认发布。")


def test_direct_query_does_not_inherit_admission(kb):
    context = dict(task_type_key="pipeline_inspection", equipment_type="观察级深海机器人 75HP",
                   subject_type="device", subject_text="凤凰座", relation="definition")
    for category in ("DEVICE_CAPABILITY", "KNOWLEDGE_QA"):
        response = kb.execute_typed_query(category, "凤凰座是什么", context)
        assert [v["max_depth_m"] for v in response["results"]] == [3000]
    assert not kb.execute_typed_query("DEVICE_CAPABILITY", "凤凰座适合本次管缆巡检吗？", context)["found"]
    assert not any(v["full_name"].endswith("600HP") for v in kb.get_task_allowed_robot_variants("pipeline_inspection"))


@pytest.mark.parametrize("message", ["它是什么？", "这个设备的功率是多少", "它的额定水深是多少"])
def test_unbound_followup_cannot_use_arbitrary_catalogue_row(kb, message):
    dm = manager(kb)
    reply = ask(dm, message)
    assert "请" in reply and "600HP" not in reply


def test_knowledge_list_cannot_authorize_device_choice(inspection):
    dm = restored(inspection)
    ask(dm, "系统有哪些机器人？")
    dm.llm.default_extraction = extraction_result(slot_candidate("equipment_unit_id", "LROV-150-001"))
    reply = dm.process("第一个")
    assert dm.task_state["equipment_unit_id"] == "OBSROV-75-001"
    assert "机号" in reply or "明确" in reply


def test_query_cannot_pollute_subsequent_task_prompt(inspection):
    dm = restored(inspection)
    ask(dm, "介绍一下凤凰座")
    dm = restored(dm)
    dm.process("水深改为310米。")
    assert dm.task_state["water_depth"] == 310
    assert "凤凰座" not in str(dm.llm.extract_calls) and "3000 米" not in str(dm.llm.extract_calls)


def test_stale_device_query_never_invents_availability(inspection, monkeypatch):
    dm = restored(inspection)
    monkeypatch.setattr(dm.kb, "get_robot_state_dict", lambda unit: {
        "overall_status": "available", "is_online": True, "update_timestamp": "2020-01-01T05:30:00+08:00",
    })
    dm.llm.default_reply = "已在线，可以立即下发。"
    reply = ask(dm, "凤凰座一号机现在在线吗？")
    assert "过期" in reply and "2020-01-01" in reply and "可以立即" not in reply


def test_mistaken_unit_does_not_fall_back_to_draft(inspection, monkeypatch):
    dm = restored(inspection)
    monkeypatch.setattr(dm.kb, "get_robot_state_dict", lambda unit: pytest.fail("wrong telemetry source"))
    for question in ("凤凰座九十九号机是什么？", "凤凰座九十九号机现在在线吗？"):
        assert "机号" in ask(dm, question)


def test_only_explicit_area_question_not_task_location(inspection):
    dm = restored(inspection)
    reply = ask(dm, "陵水17-2气田在哪里？")
    assert "陵水17-2气田" in reply and "纬度" in reply
    answer = ask(dm, "凤凰座能在500米水深作业吗？")
    assert "3000" in answer and "500" in answer and "准入" in answer


@pytest.mark.parametrize("text", ["你们有哪些机器人", "介绍一下凤凰座", "凤凰座最大作业水深是多少？"])
def test_locked_archive_exposes_only_separate_catalogue_reads(workspace, text):
    client, dm = workspace
    dm.archive_review_id = "TI2026063001"
    before = dm.export_snapshot()
    result = client.post("/api/chat", json={"session_id": "current", "message": text,
                                            "expected_slot_version": draft_version(dm)})
    assert result.status_code == 200 and result.json["catalogue_only"]
    assert result.json["reply"] and not result.json.get("publication_token")
    assert result.json["archive_review_id"] == dm.archive_review_id
    assert not any(result.json["ui_state"]["actions"].values())
    for value in ("确认发布", "介绍一下凤凰座，水深改为300米", "凤凰座是什么，确认发布"):
        response = client.post("/api/chat", json={"session_id": "current", "message": value,
                                                  "expected_slot_version": draft_version(dm)})
        assert response.status_code == 409 and response.json["error"] == "ArchiveReviewRequired"
    assert before == dm.export_snapshot()


@pytest.mark.parametrize("question", ["你好", "水下作业中声呐是怎样工作的？"])
def test_planned_question_preserves_pending_decisions(kb, question):
    dm = manager(kb)
    dm.process("创建管缆巡检，水深220米，另外安排管缆埋设，水深310米")
    assert dm._job_choices
    dm.llm.default_plan = make_plan("READ", query_intent="KNOWLEDGE_QA",
                                    subject_type="system_rule", relation="describe", source_policy="project_kb")
    ask(dm, question)
    assert dm.conversation_history[-1].get("knowledge_read")
    dm.llm.default_plan = make_plan("WRITE")
    dm.process("第二个")
    assert dm.task_state["task_type_key"] == "pipeline_burial" and dm.task_state["water_depth"] == 310


def test_current_task_is_explicit_not_implicit(inspection):
    dm = restored(inspection)
    eligible = ask(dm, "当前任务有哪些可选机器人？")
    assert "75HP" in eligible and "600HP" not in eligible
    assert "600HP" in ask(dm, "管缆埋设有哪些机器人？")
    assert "600HP" in ask(dm, "所有的机器人型号")
    assert "600 米" in ask(dm, "当前任务的机器人最大作业水深是多少？")
    assert "3000 米" in ask(dm, "凤凰座的额定水深是多少？")


def test_live_boolean_answers_require_their_own_observation(inspection, monkeypatch):
    from datetime import datetime
    from src.simulated_time import evaluate_at
    from src.telemetry_observations import OBSERVATIONS

    dm = restored(inspection)
    seen = []
    now = datetime.fromisoformat("2026-12-23T18:00:00+08:00")
    fresh = dict(quality="good", source="test", observed_at=now.isoformat())
    samples = {"overall_status": fresh, "is_online": dict(fresh), "is_busy": dict(fresh)}
    state = {"overall_status": "available", "is_online": False, "is_busy": True, OBSERVATIONS: samples}
    monkeypatch.setattr(dm.kb, "get_robot_state_dict", lambda unit: seen.append(unit) or state)
    dm.llm.default_reply = "当前设备在线且空闲，可以直接下发。"
    with evaluate_at(now):
        assert "离线" in ask(dm, "凤凰座一号机在线吗？")
        assert "忙碌" in ask(dm, "它现在空闲吗？")
        samples["is_online"]["observed_at"] = "2020-01-01T01:00:00+08:00"
        assert "过期" in ask(dm, "凤凰座一号机在线吗？")
        del samples["is_online"]
        assert "无法确认" in ask(dm, "凤凰座一号机在线吗？")
        assert "无法确认" in ask(dm, "凤凰座一号机的电量还剩多少？")
    assert seen == ["SPECIAL-600-001"] * 5 and not dm.llm.chat_calls


def test_multiple_facts_with_no_unique_subject_do_not_select_one(inspection):
    dm = restored(inspection)
    reply = ask(dm, "比较一下金牛座和凤凰座")
    assert "1600HP" in reply and "600HP" in reply
    assert "请说明" in ask(dm, "它的功率是多少？")


def test_multiple_status_clauses_keep_their_own_target_and_field(inspection, monkeypatch):
    from src.simulated_time import get_current_datetime

    dm = restored(inspection)
    now = get_current_datetime().isoformat()
    states = {
        "SPECIAL-600-001": {"is_online": False, "update_timestamp": now},
        "CRAWLER-1600-001": {"is_busy": True, "update_timestamp": now},
    }
    monkeypatch.setattr(dm.kb, "get_robot_state_dict", states.__getitem__)
    reply = ask(dm, "凤凰座一号机在线吗？金牛座一号机现在空闲吗？")
    assert "SPECIAL-600-001" in reply and "离线" in reply
    assert "CRAWLER-1600-001" in reply and "忙碌" in reply


def test_named_risk_area_is_project_data(inspection):
    dm = restored(inspection)
    reply = ask(dm, "南海北部陆坡DVL底锁风险区在哪里？")
    assert "18.0" in reply and "19.0" in reply and "内部模拟" in reply


def test_device_class_prompt_excludes_unrelated_draft(inspection):
    from src.interaction_plan import validate_interaction_plan

    dm = restored(inspection)
    plan = make_plan("READ", query_intent="DEVICE_CAPABILITY", subject_type="device_class",
                     subject_text="观察级ROV", relation="describe", source_policy="project_kb")
    dm._build_grounded_device_class_answer("观察级ROV的特点是什么？",
                                           validate_interaction_plan(plan).to_intent_route_result())
    prompt = str(dm.llm.chat_calls[-1])
    assert "观察级ROV" in prompt and "OBSROV-75-001" not in prompt and "pipeline_inspection" not in prompt


@pytest.mark.parametrize("text", [
    "你知道凤凰座吗？", "凤凰座是个啥？", "凤凰座是干嘛的", "凤凰座能干啥活儿？", "凤凰座给我介绍一下",
    "给我讲讲凤凰座吧", "帮我看看凤凰座的基本参数。", "凤凰座有什么用途？", "凤凰座是什么样的机器人？",
])
def test_colloquial_descriptions(inspection, text):
    dm = restored(inspection)
    assert "600HP" in ask(dm, text)
    assert "3000 米" in ask(dm, "它能潜多深？")


def test_same_message_followup_supersedes_previous_subject(inspection):
    dm = restored(inspection)
    ask(dm, "介绍一下金牛座")
    reply = ask(dm, "凤凰座是什么，它能潜多深？")
    assert "600HP" in reply and "1600HP" not in reply and reply.count("3000 米") == 2
    assert "600HP" in ask(dm, "它有哪些工具？")


def test_current_device_question_uses_result_of_validated_edit(inspection):
    dm = restored(inspection)
    reply = dm.process("把机器人换成凤凰座，当前任务的设备是什么？")
    assert dm.task_state["equipment_unit_id"] == "OBSROV-75-001"
    assert "75HP" in reply.split("\n\n")[-1]
