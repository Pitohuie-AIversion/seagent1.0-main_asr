"""Whole-turn limits must survive model projections, transaction modes and reloads."""
from datetime import datetime

import pytest

from src.simulated_time import evaluate_at
from src.ui_state_builder import build_frontend_ui_state
from tests.interaction_plan_support import extraction_result, make_plan, slot_candidate
from tests.test_depth_decision import drafts  # noqa: F401
from tests.test_slot_consistency import seed_complete_valid_pipeline_task
from tests.test_trial_intent_decisions import manager, restored


REFUSAL = "水深改为350米，设备待定，水深不要改。"
CHOICE = "水深改为350米，或者400米，工具待定。"
WRITE = make_plan("WRITE")
FIRST = dict(WRITE, request_scope="mixed", write_segments=[1])
QUOTE = dict(WRITE, request_scope="mixed", draft_evidence=["水深改为350米"])


def depth(value, raw=None):
    return slot_candidate("water_depth", value, raw_value=raw or f"{value}米")


def send(dm, text, plan, *candidates):
    dm.llm.default_plan = plan
    dm.llm.default_extraction = extraction_result(*candidates)
    reply = dm.process(text, request_id="depth-authorization")
    assert not dm.final_result and not dm.turn_control_request
    recovered = restored(dm)
    if dm.task_state:
        assert recovered.task_state == dm.task_state
    else:
        # Loading a blank snapshot allocates an internal intent ID only.
        assert set(recovered.task_state) <= {"intent_id"}
    return reply, dm.last_turn_result or {}


@pytest.mark.parametrize("text,review,plan,value", [
    (REFUSAL, False, WRITE, 350), (REFUSAL, False, FIRST, 530),
    (CHOICE, True, FIRST, 350), (CHOICE, True, QUOTE, None),
    (CHOICE, True, make_plan("READ"), 530),
], ids=["refused-full", "refused-partial", "choice-first", "choice-quoted", "choice-read"])
def test_original_limit_survives_projection(drafts, text, review, plan, value):
    dm = restored(drafts[260])
    before, version = dict(dm.task_state), dm.slot_store.version
    reply, receipt = send(dm, text, plan, *([] if value is None else [depth(value)]))
    assert dm.task_state == before and not receipt.get("committed"), reply
    assert "已记录" not in reply and "已保存" not in reply
    assert receipt.get("field_review", []) == (["water_depth"] if review else []), reply
    assert dm.slot_store.version == version + int(review)
    if review:
        assert "水深" in reply and "确认" in reply


@pytest.mark.parametrize("text,segment,review", [
    ("水深改为350米，或者400米吧，工具待定。", 1, True),
    ("水深改为350米，或者400，工具待定。", 1, True),
    ("水深改为350米，设备待定，水深还没想好。", 1, False),
    ("水深改为350米，工具待定，水深不确定。", 1, False),
    ("水深，350米，或者400米，工具待定。", 2, True),
    ("水深改为350米，设备待定，如果可行。", 1, False),
    ("水深改为350米，设备待定，先别动水深。", 1, False),
])
def test_qualifiers_outside_selected_segment(drafts, text, segment, review):
    dm = restored(drafts[260])
    before = dict(dm.task_state)
    reply, receipt = send(dm, text, dict(FIRST, write_segments=[segment]), depth(350))
    assert dm.task_state == before and not receipt.get("committed"), reply
    assert receipt.get("field_review", []) == (["water_depth"] if review else [])


@pytest.mark.parametrize("text,segment,want,review", [
    ("350米。设备待定，水深不要改。", 1, 260, False),
    ("350米。先别改。", 1, 260, False),
    ("350米。或者400米。", 1, 260, True),
    ("350米。或者400米，工具待定。", 1, 260, True),
    ("设备待定，350米。或者400米。", 2, 260, True),
    ("350米。", 1, 350, False),
])
def test_immediate_answer_cannot_bypass_limits(drafts, text, segment, want, review):
    dm = restored(drafts[260])
    dm.conversation_history.append({"role": "assistant", "content": "请提供作业水深。"})
    reply, receipt = send(dm, text, dict(FIRST, write_segments=[segment]))
    assert not dm.llm.extract_calls  # bare answers use the direct context path
    assert dm.task_state["water_depth"] == want, reply
    assert receipt.get("field_review", []) == (["water_depth"] if review else [])
    assert receipt.get("committed", {}) == ({"water_depth": 350} if want == 350 else {})


def test_unrelated_measurement_is_not_an_alternative(drafts):
    dm = restored(drafts[260])
    reply, receipt = send(dm, "水深改为350米，管线长度500米，设备待定。", FIRST, depth(350))
    assert receipt["committed"] == {"water_depth": 350} and not receipt.get("field_review"), reply


@pytest.mark.parametrize("patch,normalize", [(False, False), (True, False), (True, True)])
@pytest.mark.parametrize("text,review", [
    ("不要改水深，管缆类型为电力电缆，水深改为350米。", False),
    ("水深改为350米，管缆类型为电力电缆，水深保持不变。", False),
    ("水深改为350米，管缆类型为电力电缆，水深改为400米。", True),
    ("水深改为350米，管缆类型为电力电缆，或者0.4千米。", True),
    ("水深改为350米，管缆类型为电力电缆，或者改成四百米。", True),
])
def test_depth_limit_does_not_cancel_an_independent_edit(drafts, text, review, patch, normalize, monkeypatch):
    monkeypatch.setattr("src.dialogue_manager.is_task_patch_v2_enabled", lambda: patch)
    monkeypatch.setattr("src.dialogue_manager.is_normalization_contract_v2_enabled", lambda: normalize)
    dm = restored(drafts[260])
    before, version = dict(dm.task_state), dm.slot_store.version
    reply, receipt = send(dm, text, dict(FIRST, write_segments=[2, 3] if text.startswith("不要") else [1, 2]),
                          depth(350), slot_candidate("cable_type", "电力电缆"))
    assert dm.task_state == dict(before, cable_type="电力电缆"), reply
    assert receipt["committed"] == {"cable_type": "电力电缆"}
    assert receipt.get("field_review", []) == (["water_depth"] if review else [])
    assert dm.slot_store.version == version + 1


@pytest.mark.parametrize("text,proposed,want", [
    ("作业水深明确改为310米。", 310, 310),
    ("作业水深明确改为310米。", None, 310),
    ("请把水深明确设置成310米。", 310, 310),
    ("作业水深明确改为310米。", 500, 260),
    ("水深考虑310米。", 310, 260),
    ("作业水深明确改为310米，或者400米。", 310, 260),
])
@pytest.mark.parametrize("patch", [False, True])
def test_followup_cannot_write_and_leave_the_same_depth_under_review(drafts, text, proposed, want, patch, monkeypatch):
    monkeypatch.setattr("src.dialogue_manager.is_task_patch_v2_enabled", lambda: patch)
    dm = restored(drafts[260])
    send(dm, CHOICE, FIRST, depth(350))
    dm = restored(dm)
    reply, receipt = send(dm, text, WRITE, *([] if proposed is None else [depth(proposed)]))
    other = restored(dm)
    assert other.task_state["water_depth"] == want, reply
    pending = want == 260
    if receipt:
        assert bool(receipt.get("field_review")) == pending, reply
    assert receipt.get("committed", {}) == ({} if pending else {"water_depth": 310})
    if pending:
        assert "已记录" not in reply
    else:
        assert "310" in reply and "未修改" not in reply
    slot = next(x for x in build_frontend_ui_state(other)["slots"] if x["key"] == "water_depth")
    assert slot["status"] == ("unresolved" if pending else "valid")


def test_alternatives_block_publication_until_resolved(drafts):
    with evaluate_at(datetime.fromisoformat("2026-12-17T19:34:30+08:00")):
        dm = manager(drafts[260].kb)
        seed_complete_valid_pipeline_task(dm, dm.kb)
        dm.refresh_external_state_constraints()
        assert build_frontend_ui_state(dm)["actions"]["can_publish"]
        saved = dm.task_state["water_depth"]
        send(dm, CHOICE, FIRST, depth(350))
        dm = restored(dm)
        dm.refresh_external_state_constraints()
        assert dm.task_state["water_depth"] == saved
        assert not build_frontend_ui_state(dm)["actions"]["can_publish"]
        version = dm.slot_store.version
        send(dm, CHOICE, FIRST)
        assert dm.slot_store.version == version
        send(dm, REFUSAL, FIRST)
        dm = restored(dm)
        dm.process("确认发布")
        assert not dm.final_result and not build_frontend_ui_state(dm)["actions"]["can_publish"]
        dm.process("水深改为310米")
        assert dm.task_state["water_depth"] == 310 and not dm.last_turn_result.get("field_review")
        assert build_frontend_ui_state(dm)["actions"]["can_publish"]


@pytest.mark.parametrize("text", ["水深改为350米，先别改。", "先别改，水深改为350米，设备编号WROV-250-001。"])
def test_global_pause(drafts, text):
    dm = restored(drafts[260])
    before = dict(dm.task_state), dm.slot_store.version
    reply, receipt = send(dm, text, dict(FIRST, write_segments=[2] if text.startswith("先") else [1]),
                          depth(350), slot_candidate("equipment_unit_id", "WROV-250-001"))
    assert (dm.task_state, dm.slot_store.version) == before and not receipt.get("committed"), reply


@pytest.mark.parametrize("plan", [FIRST, make_plan("READ")])
def test_do_not_publish_still_allows_edit(drafts, plan):
    dm = restored(drafts[260])
    version = dm.slot_store.version
    reply, receipt = send(dm, "水深改为350米，不要发布。", plan)
    assert receipt["committed"] == {"water_depth": 350} and dm.slot_store.version == version + 1, reply


@pytest.mark.parametrize("text", ["不用 WROV-250-001，水深改为350米。", "水深改为350米，不用 WROV-250-001。"])
@pytest.mark.parametrize("value", [None, 350, 530])
def test_unit_refusal_is_independent(drafts, text, value):
    dm = restored(drafts[260])
    before = dict(dm.task_state)
    reply, receipt = send(dm, text, FIRST, slot_candidate("equipment_unit_id", "WROV-250-001"),
                          *([] if value is None else [depth(value)]))
    assert dm.task_state == dict(before, water_depth=260 if value == 530 else 350), reply
    assert receipt.get("field_review", []) == (["water_depth"] if value == 530 else [])


@pytest.mark.parametrize("saved", [None, 260])
@pytest.mark.parametrize("value", [None, 260, 300])
def test_conversational_depth_needs_corroboration(drafts, saved, value):
    dm = restored(drafts[saved])
    reply, receipt = send(dm, "深度别太大，三百米吧。", FIRST, *([] if value is None else [depth(value)]))
    assert dm.task_state.get("water_depth") == (300 if value == 300 else saved), reply
    assert receipt.get("field_review", []) == ([] if value == 300 else ["water_depth"])


@pytest.mark.parametrize("values,ok", [([depth(320)], True), ([depth(500)], False),
                                       ([depth(500), depth(320)], False), ([depth(320, "320英尺")], False)])
def test_correction_excludes_pipeline_length(drafts, values, ok):
    dm = restored(drafts[260])
    dm.process("水深改为300米")
    assert dm.task_state["water_depth"] == 300
    reply, receipt = send(dm, "水深我刚才报错了，改成320米，管线长度500米。", FIRST, *values)
    assert dm.task_state["water_depth"] == (320 if ok else 300), reply
    assert receipt.get("field_review", []) == ([] if ok else ["water_depth"])


@pytest.mark.parametrize("active", [False, True])
@pytest.mark.parametrize("text", ["如果把水深改为350米，可以吗？", "举例：“水深改为350米”。", "设备可以在350米水深作业吗？"])
def test_reference_never_authorizes_a_write(drafts, active, text):
    dm = restored(drafts[260]) if active else manager(drafts[260].kb)
    before = dict(dm.task_state), dm.slot_store.version
    reply, receipt = send(dm, text, FIRST, depth(350), slot_candidate("task_type", "管缆巡检"))
    assert (dm.task_state, dm.slot_store.version) == before and not receipt.get("committed"), reply
    assert not any(word in reply for word in ("已记录", "可以执行", "可以作业", "已创建"))
