"""The complete saved list, never just a successful-looking reply, is the oracle."""
import json
from pathlib import Path

import pytest

from src.knowledge_retriever import KnowledgeBase
from tests.interaction_plan_support import make_plan, extraction_result, slot_candidate
from tests.test_trial_intent_decisions import manager, restored

MULTI = "多波束声呐系统"
LASER = "激光标尺"
SIDE = "侧扫声呐系统"
PROBE = "腐蚀检测探头"
ARM = "五自由度机械臂"
OBS = "OBSROV-75-001"
LIGHT = "LROV-150-001"


@pytest.fixture(scope="module")
def kb():
    return KnowledgeBase()


def draft(kb, items, unit=OBS):
    dm = manager(kb)
    dm.process(f"先建管缆巡检草稿，水深300米，机器人编号{unit}，携带{items}。")
    return dm


def test_missing_extraction_recovers_both_items_and_atomic_replace(kb):
    dm = draft(kb, MULTI + "和" + LASER)
    assert dm.task_state.get("payload") == [MULTI, LASER]
    dm = restored(dm)
    reply = dm.process("携带工具把多波束声呐系统换成侧扫声呐系统，水深还是300米。")
    assert set(dm.task_state["payload"]) == {SIDE, LASER}
    assert LASER in reply and SIDE in reply and dm.task_state["water_depth"] == 300
    assert "明确指定一个作业水深" not in reply


def test_append_and_remove_are_incremental(kb):
    dm = draft(kb, MULTI)
    dm.process("在已有携带工具里再加装一个激光标尺，多波束声呐也保留。")
    assert dm.task_state.get("payload") == [MULTI, LASER]
    old_version = dm.slot_store.version
    dm.process("再加一个激光标尺")
    assert dm.slot_store.version == old_version
    assert dm.task_state["payload"] == [MULTI, LASER]
    dm.process("把激光标尺从携带清单中去掉，声呐照旧。")
    assert dm.task_state["payload"] == [MULTI]


@pytest.mark.parametrize("message", [
    "把多波束换成虚构探头", "添加激光标尺和未知传感器", "加一个声呐", "如果加装激光标尺会怎么样？",
    "不要加装激光标尺", "先别清空携带工具", "帮我推荐合适的工具", "工具我稍后再选",
    "现在携带了哪些工具？", "把侧扫声呐换成激光标尺", "去掉多波束声呐，增加不存在的工具",
])
def test_unclear_read_only_or_invalid_input_never_loses_tools(kb, message):
    dm = draft(kb, MULTI)
    before = dm.task_state.copy()
    dm.process(message)
    assert dm.task_state.get("payload") == [MULTI]
    assert dm.task_state["equipment_unit_id"] == before["equipment_unit_id"]


def test_linked_change_uses_new_device_and_preserves_compatible_items(kb):
    dm = draft(kb, MULTI)
    dm.process(f"机器人换成 {LIGHT}，同时增加五自由度机械臂。")
    assert dm.task_state.get("equipment_unit_id") == LIGHT
    assert set(dm.task_state.get("payload", [])) == {MULTI, ARM}
    old_version = dm.slot_store.version
    reply = dm.process(f"机器人换成 {OBS}，同时增加激光标尺。")
    assert dm.task_state.get("equipment_unit_id") == LIGHT
    assert set(dm.task_state["payload"]) == {MULTI, ARM}
    assert ARM in reply and "未" in reply
    assert old_version == dm.slot_store.version
    dm.process(f"机器人换成 {OBS}，去掉五自由度机械臂。")
    assert dm.task_state.get("equipment_unit_id") == OBS
    assert dm.task_state.get("payload") == [MULTI]


def test_device_only_change_must_not_silently_drop_tools(kb):
    dm = draft(kb, ARM, LIGHT)
    reply = dm.process(f"把机器人换成 {OBS}")
    assert dm.task_state.get("equipment_unit_id") == LIGHT
    assert dm.task_state.get("payload") == [ARM]
    assert ARM in reply


def test_wrong_model_list_cannot_override_named_tools(kb):
    dm = draft(kb, MULTI)
    dm.llm.queue_plan(make_plan("READ"))
    dm.llm.queue_extraction(extraction_result(slot_candidate("payload", [SIDE])))
    dm.process("请追加激光标尺")
    assert dm.task_state.get("payload") == [MULTI, LASER]


VECTORS = [json.loads(row) for row in (Path(__file__).parent / "fixtures/payload_edits.jsonl").read_text().splitlines()]


def test_fixed_dataset():
    from scripts.generate_payload_edits import build_cases
    assert VECTORS == json.loads(json.dumps(build_cases()))
    assert sum(x["holdout"] for x in VECTORS) == 36


@pytest.mark.parametrize("case", VECTORS, ids=lambda item: item["id"])
def test_payload_vectors_with_no_model_evidence(kb, case):
    dm = manager(kb)
    for i, step in enumerate(case["steps"]):
        if case["reload"] and i:
            dm = restored(dm)
        before = dm.slot_store.version
        answer = dm.process(step["message"])
        if i and step["payload"] == case["steps"][i - 1]["payload"] and step["unit"] == case["steps"][i - 1]["unit"]:
            assert dm.slot_store.version == before
        state = dm.slot_store.get_task_state()
        assert state.get("task_type_key") == step["task"]
        assert state.get("equipment_unit_id") == step["unit"], (step["message"], answer)
        assert state.get("water_depth") == step["depth"]
        assert sorted(state.get("payload") or []) == sorted(step["payload"]), (step["message"], answer)
        assert all(w in answer for w in step["contains"]), answer
        assert not dm.turn_control_request and dm.phase != "done"


def test_inline_comma_and_retraction(kb):
    dm = draft(kb, "多波束声呐，激光标尺")
    assert dm.task_state["payload"] == [MULTI, LASER]
    dm.process("去掉激光标尺，还是留着吧。")
    assert dm.task_state["payload"] == [MULTI, LASER]


def test_tool_only_instruction_ignores_invented_depth_and_clear(kb):
    dm = draft(kb, MULTI)
    dm.llm.queue_extraction(extraction_result(
        slot_candidate("water_depth", 900),
        list_mutations=[dict(field="payload", operation="clear", items=[], target_items=[],
                             source="user_input", raw_text="清空", confidence=1.0)],
    ))
    dm.process("增加激光标尺")
    assert dm.task_state["water_depth"] == 300
    assert dm.task_state["payload"] == [MULTI, LASER]


def test_unrelated_change_cannot_clear_tools(kb):
    dm = draft(kb, MULTI)
    dm.llm.queue_extraction(extraction_result(
        slot_candidate("water_depth", 320),
        list_mutations=[dict(field="payload", operation="clear", items=[], target_items=[],
                             source="user_input", raw_text="清空清单", confidence=1.0)],
    ))
    dm.process("把水深改成320米")
    assert dm.task_state["payload"] == [MULTI]
    assert dm.task_state["water_depth"] == 320


def test_no_partial_commit_if_final_tool_unknown(kb):
    dm = draft(kb, MULTI)
    reply = dm.process("删除多波束声呐，增加不存在的东西。")
    assert dm.task_state["payload"] == [MULTI]
    assert "失败" in reply


@pytest.mark.parametrize("text,previous", [
    ("水深还是300米", None), ("水深还是300米", 200), ("水深还是300米，还是400米", 300),
    ("水深还是300米，还是400", 300), ("水深还是300米？", 300), ("如果水深还是300米", 300),
])
def test_only_unambiguous_restatement_can_skip_depth_question(text, previous):
    from src.extractor import repeats_current_depth
    assert not repeats_current_depth(text, previous)


@pytest.mark.parametrize("question, words", [
    ("如果增加腐蚀检测探头会怎么样？", [PROBE, "预览"]),
    ("如果把多波束换成侧扫会怎样？", [SIDE, "预览"]),
    ("假如添加五自由度机械臂可行吗？", [ARM, "不属于"]),
])
def test_hypothetical_edit_is_a_catalog_preview_not_a_write(kb, question, words):
    dm = draft(kb, MULTI)
    before = dm.slot_store.version
    reply = dm.process(question)
    assert dm.slot_store.version == before and dm.task_state["payload"] == [MULTI]
    assert all(w in reply for w in [*words, "未修改", MULTI])
    assert not dm.turn_control_request


@pytest.mark.parametrize("verb", ["携带工具选", "携带工具选择", "工具选用", "工具清单选择", "载荷选"])
def test_selecting_from_the_tool_prompt_is_not_part_of_the_tool_name(kb, verb):
    dm = manager(kb)
    dm.process(f"创建管缆巡检，水深300米，具体机器人编号{OBS}。")
    dm.process(f"{verb}多波束声呐系统。")
    assert dm.task_state.get("payload") == [MULTI]
