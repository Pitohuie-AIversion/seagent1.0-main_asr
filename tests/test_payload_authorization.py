"""Check persisted state even when the extractor proposes an allowed but unrequested tool."""
import json

import pytest

from regression.seagent1.payload_authorization_cases import generate, MULTI, SIDE, OBS
from src.knowledge_retriever import KnowledgeBase
from tests.interaction_plan_support import extraction_result, slot_candidate
from tests.test_trial_intent_decisions import manager

CASES = generate()


@pytest.fixture(scope="module")
def kb():
    return KnowledgeBase()


def test_authorization_matrix():
    assert len(CASES) == len({case["id"] for case in CASES}) == 150
    assert len({(case["setup"], case["text"]) for case in CASES}) == 150


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["id"])
def test_payload_authorization(kb, case):
    dm = manager(kb)
    dm.process(case["setup"])
    assert dm.task_state.get("task_type_key")
    if case["prompt"]:
        dm.conversation_history[-1]["content"] = case["prompt"]
    before = dm.slot_store.version
    fault = case["fault"]
    if fault == "candidate":
        proposal = extraction_result(slot_candidate("payload", case["items"]))
    else:
        proposal = extraction_result(list_mutations=[dict(
            field="payload", operation=fault, items=case["items"], raw_text=case["text"],
            target_items=[MULTI] if fault == "replace" else [], confidence=1.0, source="user_input",
        )])
    dm.llm.default_extraction = proposal
    reply = dm.process(case["text"], request_id=case["id"])
    assert dm.task_state.get("equipment_unit_id") == case["unit"], reply
    assert dm.task_state.get("water_depth") == case["depth"], reply
    assert (dm.task_state.get("payload") or []) == case["expected"], reply
    assert dm.phase != "done" and not dm.turn_control_request
    if case["unchanged"]:
        assert dm.slot_store.version == before
    if not case["expected"]:
        assert "payload" in {m["key"] for m in dm._last_missing}
        assert "payload" not in dm.last_turn_result["committed"]
    other = manager(kb)
    other.load_snapshot(json.loads(json.dumps(dm.export_snapshot())), resume_draft=True)
    assert (other.task_state.get("payload") or []) == case["expected"]
    assert other.slot_store.version == dm.slot_store.version


@pytest.mark.parametrize("text", ["第二个", "第二个可以吗？", "请问激光标尺怎么用？", "水深改为250米"])
def test_forged_tool_ordinal_does_not_authorize_an_edit(kb, text):
    dm = manager(kb)
    dm.process(f"创建管缆巡检，机器人编号{OBS}，水深300米")
    dm.conversation_history[-1]["content"] = "请确认水深。"
    dm.llm.default_extraction = extraction_result(slot_candidate("payload", [SIDE], raw_value="第二个"))
    dm.process(text)
    assert not dm.task_state.get("payload")


@pytest.mark.parametrize("text", ["全选", "激光标尺", "第二个"])
def test_tool_summary_is_not_a_selection_prompt(kb, text):
    dm = manager(kb)
    dm.process(f"创建管缆巡检，机器人编号{OBS}，水深300米")
    dm.conversation_history[-1]["content"] = "工具清单未修改。请确认水深。"
    dm.llm.default_extraction = extraction_result(slot_candidate("payload", [SIDE]))
    dm.process(text)
    assert not dm.task_state.get("payload")


def test_card_replaces_previously_saved_tools(kb):
    dm = manager(kb)
    dm.process(f"创建管缆巡检，机器人编号{OBS}，水深300米，携带{MULTI}")
    assert dm.task_state["payload"] == [MULTI]
    dm.llm.default_extraction = extraction_result(slot_candidate("payload", [MULTI, SIDE]))
    dm.process(f"确认选择携带工具：{SIDE}")
    assert dm.task_state["payload"] == [SIDE]


def test_padded_model_keys_cannot_bypass_authorization():
    from src.payload_editor import Request, guard_model_edits
    extraction = {"slot_candidates": [{"canonical_key": " payload "}],
                  "list_mutations": [{"field": " payload "}, {"field": "other"}]}
    guard_model_edits(extraction, Request(), tools_only=False)
    assert extraction == {"slot_candidates": [], "list_mutations": [{"field": "other"}]}


def test_first_message_cannot_authorize_invented_tools(kb):
    dm = manager(kb)
    dm.llm.default_extraction = extraction_result(slot_candidate("payload", [SIDE]))
    dm.process(f"创建管缆巡检，机器人编号{OBS}，水深300米")
    assert dm.task_state["equipment_unit_id"] == OBS
    assert dm.task_state["water_depth"] == 300
    assert not dm.task_state.get("payload")
    assert "payload" not in dm.last_turn_result["committed"]


def test_removal_followed_by_use_is_a_replacement(kb):
    dm = manager(kb)
    dm.process(f"创建管缆巡检，机器人编号{OBS}，水深300米，携带{MULTI}和激光标尺")
    dm.llm.default_extraction = extraction_result(slot_candidate("payload", [MULTI]))
    dm.process(f"把激光标尺去掉，用{SIDE}。")
    assert dm.task_state["payload"] == [MULTI, SIDE]


@pytest.mark.parametrize("prompt,answer,expected", [
    (f"工具候选如下：\n1. {SIDE}\n2. {MULTI}", "那就选第二个。", [MULTI]),
    (f"请选携带工具：\n1. {SIDE}\n2. {MULTI}", "全选", [SIDE, MULTI]),
    (f"可供选择的工具：{MULTI}、{SIDE}。请明确选择。", "全部带上", [MULTI, SIDE]),
    (f"请选携带工具：\n1. {SIDE}\n1. {MULTI}", "全选", []),
    (f"请选携带工具：\n1. {SIDE}\n2. 未知工具", "全选", []),
    ("仍需补充：水深、携带工具。", "全选", []),
])
def test_short_selection_is_limited_to_the_visible_list(kb, prompt, answer, expected):
    dm = manager(kb)
    dm.process(f"创建管缆巡检，机器人编号{OBS}，水深300米")
    dm.conversation_history[-1]["content"] = prompt
    dm.llm.default_extraction = extraction_result(slot_candidate("payload", ["激光标尺"]))
    dm.process(answer)
    assert (dm.task_state.get("payload") or []) == expected
