"""The assistant, receipt and restored history must agree on user-facing guidance."""
import json
import pytest

from src.dialogue_manager import DialogueManager
from src.knowledge_retriever import KnowledgeBase
from tests.interaction_plan_support import make_plan, extraction_result, slot_candidate, ScriptedLLM
from tests.test_verified_draft import model, mission

NOISE = [
    "has_task=false", "confidence: 0.95", "0.95", 0.95, 95, "95%", "9.5e-1", "0.95。",
    "0.95\nreason_code=BAD", "request_scope=reported", "system prompt: INTERNAL_TRACE",
    "LLM_ROUTE_FAILURE_CLARIFY", "Traceback (most recent call last): /secret/route.py",
    "slot_candidates: []", '模型判定：operation=WRITE', "内部分析：草稿不存在，缺少指令词",
    "用户的输入没有说明意图，建议进一步询问", "已保存水深999米，请确认发布", "已完成工单下发",
    {"field":"water_depth","raw_text":"INTERNAL_TRACE","reason":"0.95"},
    {"reason":{"message":"has_task=false"}}, ["task_type_key", "INTERNAL_TRACE"],
]


@pytest.fixture(scope="module")
def kb():
    return KnowledgeBase()


def assert_clean(dm, reply):
    assert dm.conversation_history[-1]["content"] == reply
    receipt = dm.last_turn_result or {}
    if receipt:
        assert receipt["reply"] == reply
    text = json.dumps([reply, receipt.get("diagnostics")], ensure_ascii=False)
    for token in ("has_task", "reason_code", "INTERNAL_TRACE", "0.95", "95%", "9.5e-1", "request_scope",
                  "LLM_ROUTE", "Traceback", "/secret", "slot_candidates", "operation=", "内部分析", "用户的输入",
                  "999米", "已完成工单下发", "raw_text", "task_type_key", "模型没有返回"):
        assert token not in text


@pytest.mark.parametrize("noise", NOISE)
def test_no_router_prose_in_clarification_or_history(kb,noise):
    dm=DialogueManager(ScriptedLLM(default_plan=make_plan("CLARIFY",clarification_reason=str(noise))),kb)
    reply=dm.process("再处理一下吧")
    assert_clean(dm,reply)
    assert "任务" in reply and not dm.task_state and not dm.llm.extract_calls


@pytest.mark.parametrize("noise", NOISE)
def test_diagnostic_only_does_not_change_committed_outcome(kb,noise):
    dm=DialogueManager(model(extraction_result(mission()),extraction_result(unresolved=[noise])),kb)
    reply=dm.process("创建管缆巡检，水深310米")
    assert_clean(dm,reply)
    assert dm.task_state["water_depth"]==310
    assert dm.last_turn_result["outcome"]=="committed"
    assert not dm.last_turn_result["diagnostics"]


@pytest.mark.parametrize("noise", NOISE)
def test_no_raw_model_echo_when_nothing_written(kb,noise):
    dm=DialogueManager(model(extraction_result(unresolved=[noise])),kb)
    reply=dm.process("请安排这项作业")
    assert_clean(dm,reply)
    assert "任务" in reply and not dm.task_state.get("task_type_key")
    assert dm.last_turn_result["outcome"]=="needs_confirmation"


@pytest.mark.parametrize("noise", ["has_task=false", "0.95", "confidence=0.95", '{"operation":"READ"}',
                                    "说明。\nreason_code: BAD", "Traceback (most recent call last): /secret/route.py",
                                    "分析：slot_candidates=[]", "95%", "9.5e-1"])
def test_read_diagnostics_are_not_an_answer(kb,noise):
    llm=ScriptedLLM(default_plan=make_plan("READ",query_intent="GENERAL_CHAT"),default_reply=noise)
    dm=DialogueManager(llm,kb)
    reply=dm.process("请解释一下水下作业数据")
    assert llm.chat_calls
    assert_clean(dm,reply)
    assert reply.strip() and reply!=noise


@pytest.mark.parametrize("text", ["水深0.95米", "流速为0.95 m/s。", "坐标 (17.52, 110.95)", "C017 流速超限。",
                                  "设备 WROV-250-001", "深度范围 0.95–1.2 米。", "The water depth is 0.95 m."])
def test_domain_values_are_not_redacted(kb,text):
    llm=ScriptedLLM(default_plan=make_plan("READ",query_intent="GENERAL_CHAT"),default_reply=text)
    dm=DialogueManager(llm,kb)
    assert text in dm.process("请解释一下水下作业数据")
    assert llm.chat_calls


def test_clarification_on_existing_draft_names_field_without_edit(kb):
    dm=DialogueManager(model(extraction_result(mission())),kb)
    dm.process("创建管缆巡检，水深310米")
    before=dm.task_state.copy(),dm.slot_store.version
    dm.llm.default_plan=make_plan("CLARIFY",clarification_reason="has_task=true confidence=0.95")
    reply=dm.process("水深那个呢")
    assert_clean(dm,reply)
    assert "水深" in reply and (dm.task_state,dm.slot_store.version)==before


def test_router_timeout_never_reaches_english_history(kb):
    def timeout(*args,**kw):
        raise TimeoutError("/secret/route.py INTERNAL_TRACE")
    llm=model()
    llm.classify_interaction=timeout
    dm=DialogueManager(llm,kb)
    reply=dm.process("What about that?",language="en")
    assert_clean(dm,reply)
    assert "try again" in reply.lower()


def test_unresolved_cannot_pose_as_backend_conflict(kb):
    dm=DialogueManager(model(extraction_result(mission()),extraction_result(
        unresolved=["同轮具体任务类型互相冲突，请只指定一种任务操作。INTERNAL_TRACE"])),kb)
    reply=dm.process("创建管缆巡检，水深310米")
    assert_clean(dm,reply)
    assert dm.task_state["water_depth"]==310


def test_frozen_diagnostic_corpus():
    from regression.seagent1.diagnostic_cases import DATA, generate
    cases = list(map(json.loads, DATA.read_text(encoding="utf-8").splitlines()))
    assert cases == generate()
    assert len({c["id"] for c in cases}) == 400
    assert sum(bool(step["fault"]) for c in cases for step in c["steps"]) == 200
