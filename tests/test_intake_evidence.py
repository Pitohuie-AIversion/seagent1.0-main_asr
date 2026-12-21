"""Task intake must not depend on one lucky model classification."""
import pytest

from src.dialogue_manager import DialogueManager
from src.knowledge_retriever import KnowledgeBase
from tests.interaction_plan_support import make_plan, extraction_result, slot_candidate
from tests.test_verified_draft import model

TREE = "采油树控制面板插入"
ORIGINAL = TREE + "，陵水17-2气田井口B07，机器人编号WROV-250-001，作业水深1.2千米。"


@pytest.fixture(scope="module")
def kb():
    return KnowledgeBase()


def routed(kb, plan, *candidates):
    llm = model(extraction_result(*candidates))
    if plan == "timeout":
        def fail(*args, **kwargs):
            raise TimeoutError("private routing failure")
        llm.classify_interaction = fail
    else:
        llm.default_plan = plan
    return DialogueManager(llm, kb)


BAD_PLANS = [
    make_plan("CLARIFY", clarification_reason="has_task=false"),
    make_plan("READ", query_intent="KNOWLEDGE_QA"),
    dict(make_plan("READ"), request_scope="reported"),
    dict(make_plan("READ"), request_scope="off_topic"),
    dict(make_plan("WRITE"), request_scope="mixed", write_segments=[1]),
    dict(make_plan("WRITE"), request_scope="reported"),
    make_plan("WRITE", confidence=0.1),
    make_plan("CONTROL", emergency_action="stop"),
    {"operation": "invalid"}, None, "timeout",
]


@pytest.mark.parametrize("plan", BAD_PLANS)
def test_original_int15_uses_entire_request(kb, plan):
    dm = routed(kb, plan)
    reply = dm.process(ORIGINAL)
    assert dm.task_state.get("task_type") == TREE
    assert dm.task_state["water_depth"] == 1200
    assert dm.task_state["equipment_unit_id"] == "WROV-250-001"
    assert dm.task_state["wellhead_id"] == "B07"
    assert dm.phase == "collecting" and dm.mode == "normal"
    assert "has_task" not in reply and "private routing" not in reply


@pytest.mark.parametrize("task", ["管缆巡检", "管缆埋设", TREE, "采油树控制面板拔出"])
@pytest.mark.parametrize("sep", ["，", "; ", "\n", "。"])
def test_exact_operation_and_schema(kb, task, sep):
    dm = routed(kb, make_plan("READ"))
    tree = task.startswith("采油树")
    dm.process(sep.join([task, "水深320米", "井口编号B08" if tree else "管缆类型电力电缆"]))
    assert dm.task_state.get("task_type") == task
    assert dm.task_state["water_depth"] == 320
    assert dm.task_state["wellhead_id" if tree else "cable_type"] == ("B08" if tree else "电力电缆")


@pytest.mark.parametrize("fragment", [
    "只咨询", "请先解释一下", "是否可行", "能不能做", "请评估风险", "合适吗？",
    "先不要创建", "暂不建单", "不要写入", "等领导批准再建", "仅供参考", "仅作示例",
    "以上是转述", "这是昨天的记录", "先别安排", "不需要创建", "请比较一下", "仅作假设",
])
def test_even_an_incorrect_write_cannot_start_a_read_only_form(kb, fragment):
    dm = routed(kb, dict(make_plan("WRITE"), write_segments=[1, 2, 3, 4]),
                slot_candidate("task_type", TREE))
    reply = dm.process(ORIGINAL.rstrip("。")+"，"+fragment)
    assert not dm.task_state.get("task_type_key")
    assert not dm.pending_fields and not dm.llm.extract_calls
    assert "已记录" not in reply


@pytest.mark.parametrize("text", [
    "假如"+ORIGINAL, "如果"+ORIGINAL, "老板说："+ORIGINAL, "“"+ORIGINAL+"”", "举例："+ORIGINAL,
    "请问"+ORIGINAL+"可行吗？", ORIGINAL+"以及管缆巡检，水深300米。",
])
def test_non_action_or_multiple_operations(kb, text):
    dm = routed(kb, make_plan("WRITE"), slot_candidate("task_type", TREE))
    dm.process(text)
    assert not dm.task_state.get("task_type_key") and not dm.pending_fields


@pytest.mark.parametrize("text", [
    TREE, TREE+"，井口B07", TREE+"，水深1.2千米，水深1200米", TREE+"，井口B07，井口C09",
    TREE+"，水深300米，管缆类型电力电缆", "管缆巡检，井口B07，水深300米",
    TREE+"，井口B07，水深约300米", TREE+"，井口B07，机器人编号FAKE-1-123",
    TREE+"，井口B07，距离300米", TREE+"，井口B07，水深1200米，更多信息稍后确认",
])
def test_do_not_upgrade_weak_evidence(kb, text):
    dm = routed(kb, make_plan("CLARIFY"))
    dm.process(text)
    assert not dm.task_state.get("task_type_key") and not dm.pending_fields


def test_no_implicit_switch_when_draft_exists(kb):
    dm = routed(kb, make_plan("WRITE"), slot_candidate("task_type", "管缆巡检"))
    dm.process("创建管缆巡检，水深300米")
    before = dm.task_state.copy()
    assert before["water_depth"] == 300
    dm.llm.default_plan = make_plan("CLARIFY")
    dm.process(ORIGINAL)
    assert dm.task_state == before


@pytest.mark.parametrize("wrong", ["管缆巡检", "采油树控制面板拔出"])
def test_extractor_cannot_redirect_named_operation(kb, wrong):
    dm = routed(kb, make_plan("READ"), slot_candidate("task_type", wrong))
    dm.process(ORIGINAL)
    assert dm.task_state.get("task_type") == TREE
    assert dm.task_state["water_depth"] == 1200


def test_frozen_intake_expectations():
    import json
    from regression.seagent1.intake_cases import DATA, generate
    cases = list(map(json.loads, DATA.read_text(encoding="utf-8").splitlines()))
    assert cases == generate()
    assert len(cases) == len({x["text"] for x in cases}) == 500
    assert sum(bool(x["fault"]) for x in cases) == 100
    assert cases[0]["text"] == ORIGINAL


@pytest.mark.parametrize("suffix", ["仅作示例", "请勿创建", "仅作参考", "不要建单", "等批准后再建", "勿写入"])
def test_explicit_hold_gets_a_factual_receipt_even_on_read(kb, suffix):
    dm = routed(kb, make_plan("READ", query_intent="KNOWLEDGE_QA"))
    reply = dm.process(ORIGINAL + suffix)
    assert "未创建或修改任务" in reply
    assert not dm.llm.chat_calls and not dm.task_state


@pytest.mark.parametrize("prefix", ["请勿创建，", "仅供参考，", "别创建，", "请问，"])
def test_projected_write_cannot_strip_front_qualifier(kb, prefix):
    dm = routed(kb, dict(make_plan("WRITE"), request_scope="mixed", write_segments=[2, 3, 4, 5]),
                slot_candidate("task_type", TREE))
    dm.process(prefix + ORIGINAL)
    assert not dm.task_state and not dm.llm.extract_calls


@pytest.mark.parametrize("task,unit", [("管缆巡检", "OBSROV-75-001"), ("管缆埋设", "CRAWLER-1600-001")])
def test_explicit_catalog_number_in_form_survives_empty_extraction(kb, task, unit):
    dm = routed(kb, make_plan("READ"))
    dm.process(f"{task}，水深212米，管缆类型电力电缆，机器人编号{unit}。")
    assert dm.task_state.get("equipment_unit_id") == unit
    assert dm.task_state.get("cable_type") == "电力电缆"


@pytest.mark.parametrize("op", ["WRITE", "READ", "CLARIFY", "CONTROL"])
@pytest.mark.parametrize("question", ["是否可行？", "请评估风险", "能不能做", "这样可以吗？"])
def test_feasibility_questions_are_read_only_and_bounded(kb, op, question):
    dm = routed(kb, make_plan(op, emergency_action="stop" if op == "CONTROL" else None))
    reply = dm.process(ORIGINAL + question)
    assert not dm.task_state and not dm.llm.extract_calls and not dm.llm.chat_calls
    assert "1200 米" in reply and "3000 米" in reply
    assert "未进行完整准入" in reply and "未创建或修改任务" in reply


@pytest.mark.parametrize("depth", ["501米", "0.501千米"])
def test_depth_limit_question_rejects_out_of_range(kb, depth):
    dm = routed(kb, make_plan("WRITE"))
    reply = dm.process(f"管缆埋设，管缆类型电力电缆，水深{depth}，机器人编号CRAWLER-1600-001，是否可行？")
    assert "超出" in reply and "500 米" in reply and not dm.task_state


def test_incompatible_unit_cannot_receive_approval(kb):
    dm = routed(kb, make_plan("READ"))
    reply = dm.process(ORIGINAL.replace("WROV-250-001", "CRAWLER-1600-001") + "是否可行？")
    assert "不在" in reply and "未进行完整准入" in reply and not dm.task_state


def test_tool_consultation_uses_the_requested_task(kb):
    dm = routed(kb, make_plan("WRITE"))
    reply = dm.process(ORIGINAL + "需要什么工具？")
    assert "液压飞线插拔工具" in reply and "未创建或修改任务" in reply
    assert not dm.task_state and not dm.llm.extract_calls


def test_repeated_parameter_never_uses_last_depth_to_approve(kb):
    dm = routed(kb, make_plan("READ"))
    reply = dm.process(ORIGINAL + "水深300米，是否可行？")
    assert "核对重复或冲突" in reply and not dm.task_state


PIPE_REQUEST = "请准备一条海底油气管道巡检。机器人编号 OBSROV-75-001。"


@pytest.mark.parametrize("plan", [make_plan("WRITE"), *BAD_PLANS])
def test_cable_operation_with_registered_unit_survives_dropped_task(kb, plan):
    dm = routed(kb, plan)
    dm.process(PIPE_REQUEST)
    before = dm.task_state.copy()
    assert "水深" in dm.process("确认并发布。")
    assert dm.task_state == before
    assert dm.task_state.get("task_type") == "管缆巡检"
    assert dm.task_state.get("cable_type") == "海底油气管道"
    assert dm.task_state.get("equipment_unit_id") == "OBSROV-75-001"
    assert not dm.task_state.get("water_depth")
    assert dm.phase == "collecting"


@pytest.mark.parametrize("suffix", ["是否可行？", "先不要创建", "仅作示例", "等我确认再建"])
def test_cable_operation_does_not_override_questions_or_holds(kb, suffix):
    dm = routed(kb, make_plan("WRITE"))
    dm.process(PIPE_REQUEST + suffix)
    assert not dm.task_state.get("task_type")
    assert not dm.slot_store.version


@pytest.mark.parametrize("text", [
    "请准备一条海底油气管道巡检。",
    "请准备一条未知管线巡检。机器人编号 OBSROV-75-001。",
    PIPE_REQUEST.replace("OBSROV-75-001", "UNREGISTERED-0"),
    PIPE_REQUEST + "管缆类型电力电缆。",
    PIPE_REQUEST + "请创建管缆埋设。",
    "不要" + PIPE_REQUEST,
    "假设" + PIPE_REQUEST,
])
def test_ambiguous_or_incomplete_cable_requests_are_not_forced(kb, text):
    from src.intake_evidence import inspect_form
    assert not inspect_form(text, kb).task


@pytest.mark.parametrize("operation", ["巡检", "埋设"])
@pytest.mark.parametrize("cable", ["电力电缆", "光纤通信缆", "海底油气管道"])
def test_cable_request_uses_catalog_and_independent_assignment(kb, operation, cable):
    dm = routed(kb, make_plan("READ"))
    dm.process(f"作业水深210米，请安排一次{cable}{operation}任务。")
    assert dm.task_state.get("task_type") == "管缆" + operation
    assert dm.task_state.get("cable_type") == cable
    assert dm.task_state.get("water_depth") == 210
    assert dm.phase == "collecting"


def restored_pipeline(kb, plan):
    dm = routed(kb, make_plan("WRITE"), slot_candidate("task_type", "管缆巡检"))
    dm.process("创建管缆巡检，水深300米")
    restored = routed(kb, plan)
    restored.load_snapshot(dm.export_snapshot())
    assert restored.task_state["water_depth"] == 300
    return restored


@pytest.mark.parametrize("plan", BAD_PLANS)
def test_dt060_single_depth_on_restored_draft_beats_bad_route(kb, plan):
    dm = restored_pipeline(kb, plan)
    version = dm.slot_store.version
    reply = dm.process("水深210米", request_id="depth-update")
    assert dm.task_state["water_depth"] == 210
    assert dm.slot_store.version == version + 1
    assert dm.last_turn_result["committed"]["water_depth"] == 210
    assert dm.last_turn_result["request_id"] == "depth-update"
    assert "210" in reply and "转述" not in reply and dm.phase == "collecting"


@pytest.mark.parametrize("text", [
    "水深210米？", "水深210米合适吗", "如果水深210米", "水深210米，先不要保存",
    "举例：水深210米", "“水深210米”", "上次水深210米", "水深210米或220米",
    "据说水深210米", "水深210米，水深220米", "水深210", "210米", "水深210米仅供参考",
])
def test_dt060_cannot_upgrade_uncertain_input(kb, text):
    dm = restored_pipeline(kb, dict(make_plan("READ"), request_scope="reported"))
    before = dm.task_state.copy()
    dm.process(text)
    assert dm.task_state == before
