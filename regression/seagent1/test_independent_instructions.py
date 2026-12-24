"""M01–M10. Exercise draft transactions with deliberately misleading model output."""
from itertools import permutations

import pytest

from regression.seagent1.batch0_baseline import NOW, POINTS, WINDOW, seed
from regression.seagent1.device_consistency_cases import ARM, FIRST, OBS, SONAR
from src.knowledge_retriever import KnowledgeBase
from src.simulated_time import evaluate_at
from tests.interaction_plan_support import extraction_result, make_plan, slot_candidate
from tests.test_trial_intent_decisions import restored

DEPTH = "水深改为350米"
EXCLUDE = "不用 WROV-250-001"
ADVICE = "推荐一台机器人"
ROUTE = "起点(17.60,111.00)，终点(17.70,111.10)"
PARTIAL = dict(make_plan("WRITE"), request_scope="mixed", write_segments=[2])


@pytest.fixture(scope="module")
def initial():
    with evaluate_at(NOW):
        return seed(KnowledgeBase(), "M")


@pytest.fixture
def draft(initial, tmp_path, monkeypatch):
    monkeypatch.setenv("SEAGENT_RESULT_DIR", str(tmp_path))
    with evaluate_at(NOW):
        dm = restored(initial)
        yield dm
        assert not dm.final_result and not dm.turn_control_request
        assert not list(tmp_path.rglob("task_intent_*.json"))


def exercise(dm, text, expected, plan=PARTIAL, **candidates):
    dm.llm.default_plan = plan
    dm.llm.default_extraction = extraction_result(*(slot_candidate(k, v) for k, v in candidates.items()))
    version = dm.slot_store.version
    before = dm.task_state.copy()
    reply = dm.process(text, request_id="compound")
    assert dm.task_state == {**before, **expected}, reply
    assert dm.slot_store.version == version + bool(expected), reply
    if expected:
        assert dm.last_turn_result["committed"] == expected
        assert dm.last_turn_result["reply"] == reply
    else:
        assert not (dm.last_turn_result or {}).get("committed")
    after = restored(dm)
    assert after.task_state == dm.task_state and after.slot_store.version == dm.slot_store.version
    assert after.conversation_history[-1]["content"] == reply
    return reply


@pytest.mark.parametrize("parts", list(permutations([EXCLUDE, DEPTH, "其他不变"])))
def test_m01_rejection_is_local(draft, parts):
    exercise(draft, "，".join(parts), {"water_depth": 350}, equipment_unit_id=OBS, payload=[ARM])


@pytest.mark.parametrize("extra", ["不要发布", "工具稍后再选", "机号待定；不要发布"])
def test_m02_no_submission(draft, extra):
    exercise(draft, f"{extra}；{EXCLUDE}；{DEPTH}", {"water_depth": 350}, make_plan("READ"))


@pytest.mark.parametrize("restriction", [
    "不用设备编号 WROV-250-999", "不用机器人编号 WROV-250",
    "先别改", "水深不要改", "或者400米", "假设不用 WROV-250-001", "不用 WROV-250-999", "不用 WROV-250",
])
def test_m02_projection_cannot_remove_veto(draft, restriction):
    prefix = EXCLUDE if "WROV" not in restriction else "其他不变"
    exercise(draft, f"{prefix}，{DEPTH}，{restriction}", {}, water_depth=350)


def test_m02_excluding_current_unit_does_not_replace_or_clear_it(draft):
    draft.process("指定机器人编号" + FIRST)
    assert draft.task_state["equipment_unit_id"] == FIRST
    exercise(draft, f"不用 {FIRST}，{DEPTH}，不要发布", {"water_depth": 350}, equipment_unit_id=OBS)


@pytest.mark.parametrize("parts", [(DEPTH, ADVICE), (ADVICE, DEPTH)])
@pytest.mark.parametrize("plan", [make_plan("READ"), PARTIAL])
def test_m03_menu_after_commit(draft, parts, plan):
    reply = exercise(draft, "，".join(parts), {"water_depth": 350}, plan, equipment_unit_id=FIRST)
    assert "可供确认的设备编号" in reply and "未修改设备" in reply


@pytest.mark.parametrize("part", ["水深350米", "如果水深改为350米", "水深改为350米可以吗？", DEPTH + "，先别改"])
def test_m04_recommendation_conditions_are_read_only(draft, part):
    exercise(draft, ADVICE + "，" + part, {}, water_depth=350)


@pytest.mark.parametrize("conflict", [True, False])
def test_m05_menu_uses_saved_state_even_on_conflict(draft, monkeypatch, conflict):
    seen = []

    def options(kb, key, state):
        seen.append(state["water_depth"])
        if not conflict:
            raise OSError("offline")
        return [FIRST]

    monkeypatch.setattr("src.dialogue_manager.compatible_units", options)
    draft.llm.default_extraction = extraction_result(slot_candidate("water_depth", 530 if conflict else 350))
    reply = draft.process(ADVICE + "，" + DEPTH)
    assert seen == [260 if conflict else 350]
    assert restored(draft).task_state["water_depth"] == seen[0]
    assert draft.last_turn_result["reply"] == reply
    if conflict:
        assert "已记录" not in reply and not draft.last_turn_result["committed"]
        assert draft.last_turn_result["field_review"] == ["water_depth"]
    else:
        assert "暂时无法获取设备候选" in reply and draft.last_turn_result["committed"] == {"water_depth": 350}


@pytest.mark.parametrize("hold", ["机号待定", "不要发布", "工具稍后再选"])
@pytest.mark.parametrize("first", [True, False])
def test_m06_defer_unit_only(draft, hold, first):
    exercise(draft, "，".join([hold, ROUTE] if first else [ROUTE, hold]), POINTS,
             start_point=POINTS["end_point"], end_point=POINTS["start_point"], equipment_unit_id=OBS)


@pytest.mark.parametrize("saved", [True, False])
@pytest.mark.parametrize("text", ["起点待定，" + DEPTH, DEPTH + "，起点待定"])
def test_m07_defer_endpoint_only(draft, saved, text):
    if saved:
        draft.process(ROUTE)
        assert draft.task_state["start_point"] == POINTS["start_point"]
    reply = exercise(draft, text, {"water_depth": 350}, start_point=POINTS["end_point"])
    assert "起点" in reply and "未修改" in reply


@pytest.mark.parametrize("text", ["起点(17.60,111.00)，终点(97.70,111.10)",
                               "终点(97.70,111.10); 起点(17.60,111.00)，2030年12月25日10点开始"])
def test_m08_invalid_pair_is_atomic(draft, text):
    draft.process("起点(17.5,111.1)，终点(17.6,111.2)")
    assert all(draft.task_state.get(key) for key in POINTS)
    exercise(draft, text + "，机号待定", {}, **POINTS)


def test_m09_incompatible_switch_keeps_old_pair_and_review(draft):
    draft.process(f"机器人编号{FIRST}，携带工具为{SONAR}")
    assert draft.task_state["equipment_unit_id"] == FIRST and draft.task_state["payload"] == [SONAR]
    draft.llm.default_extraction = extraction_result(slot_candidate("water_depth", 530))
    draft.process(DEPTH)
    assert draft.last_turn_result["field_review"] == ["water_depth"]
    dm = restored(draft)
    before = dm.slot_store.export_snapshot()
    exercise(dm, f"机器人换成{OBS}，携带工具改为{ARM}", {}, make_plan("WRITE"))
    assert dm.slot_store.export_snapshot() == before


@pytest.mark.parametrize("parts", list(permutations([DEPTH, "5分钟后开始，持续2小时", "暂不选机"])))
def test_m10_time_depth_and_deferred_unit_share_one_commit(draft, parts):
    exercise(draft, "，".join(parts), dict(WINDOW, water_depth=350), equipment_unit_id=FIRST)


@pytest.mark.parametrize("stale", [True, False])
def test_m05_restore_and_recheck_list_before_acceptance(draft, monkeypatch, stale):
    monkeypatch.setattr("src.dialogue_manager.compatible_units", lambda *_: [FIRST, OBS])
    assert "1. " + FIRST in draft.process(ADVICE)
    dm = restored(draft)
    monkeypatch.setattr("src.dialogue_manager.compatible_units", lambda *_: [OBS] if stale else [OBS, FIRST])
    dm.process("选第一台")
    assert dm.task_state.get("equipment_unit_id") == (None if stale else FIRST)


@pytest.mark.parametrize("text", [ADVICE + "，" + DEPTH + "，不要发布", DEPTH + "；请推荐设备；其他不变"])
def test_m03_preserve_remaining_restrictions(draft, text):
    assert "可供确认" in exercise(draft, text, {"water_depth": 350})


def test_m05_unavailable_read_only_menu_keeps_snapshot(draft, monkeypatch):
    def offline(*args):
        raise OSError("offline")

    monkeypatch.setattr("src.dialogue_manager.compatible_units", offline)
    assert "暂时无法" in exercise(draft, ADVICE, {})


@pytest.mark.parametrize("text", [
    "机号待定，" + ROUTE + "，先别改草稿", ROUTE + "，不要发布，先不要保存",
    "起点待定，" + ROUTE, "假设" + ROUTE + "，机号待定",
])
def test_m08_unrelated_hold_cannot_erase_route_veto(draft, text):
    exercise(draft, text, {}, **POINTS)


@pytest.mark.parametrize("text", [
    "暂不选机，5分钟后开始，持续2小时，先别改草稿",
    "不要发布，5分钟后开始，持续2小时，先别改",
    "机号待定，" + DEPTH + "，5分钟后开始，持续2小时，等我确认再改",
])
def test_m10_global_pause_beats_combined_window(draft, text):
    exercise(draft, text, {}, **WINDOW, water_depth=350)


@pytest.mark.parametrize("text", [
    f"{ADVICE}，5分钟后开始，持续2小时，{DEPTH}，暂不选机",
    f"{DEPTH}，不要发布，{ADVICE}，5分钟后开始，持续2小时",
])
def test_m10_advice_is_read_after_one_transaction(draft, text):
    reply = exercise(draft, text, dict(WINDOW, water_depth=350), equipment_unit_id=FIRST)
    assert "可供确认" in reply and "未修改设备" in reply


@pytest.mark.parametrize("plan", [make_plan("READ"), PARTIAL])
@pytest.mark.parametrize("edit", ["这单水深改为315米", "请把这张工单的作业水深调整为315米", "当前任务的水深设为315米"])
def test_m10_active_order_reference_with_time_and_local_hold(draft, plan, edit):
    exercise(draft, edit + "，5分钟后开始，持续2小时，暂不选机。",
             dict(WINDOW, water_depth=315), plan, equipment_unit_id=FIRST)


@pytest.mark.parametrize("text", [
    "这单水深改为315米，5分钟后开始，持续2小时，暂不选机，先别改草稿。",
    "这单水深改为315米，水深不要改。",
    "如果这单水深改为315米，暂不选机，可以吗？",
    "上单水深改为315米，5分钟后开始，持续2小时，暂不选机。",
])
def test_m10_order_reference_does_not_override_scope_or_veto(draft, text):
    exercise(draft, text, {}, make_plan("READ"), water_depth=315, equipment_unit_id=FIRST)


def test_m10_order_reference_with_alternative_requires_review(draft):
    draft.llm.default_plan = make_plan("READ")
    draft.llm.default_extraction = extraction_result(slot_candidate("water_depth", 315))
    before = draft.task_state.copy()
    version = draft.slot_store.version
    reply = draft.process("这单水深改为315米，或者400米，暂不选机。")
    assert draft.task_state == before and not draft.last_turn_result.get("committed")
    assert draft.last_turn_result["field_review"] == ["water_depth"] and "重新确认" in reply
    after = restored(draft)
    assert after.task_state == before and after.slot_store.version == version + 1
    assert after.slot_store.unresolved == draft.slot_store.unresolved
