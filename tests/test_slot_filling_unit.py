"""Unit tests for src/handlers/slot_filling.py."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from src.handlers.base import DialogueContext, HandlerResult
from src.handlers.slot_filling import SlotFillingHandler
from src.slots.normalization_contract import NormalizationContractError
from src.slots.slot_store import Slot
from src.validation.validator import ValidationResult, Violation
from tests.interaction_plan_support import (
    ScriptedLLM,
    empty_extraction,
    extraction_result,
    make_plan,
    slot_candidate,
)


def _seed_pipeline_task(dm: Any, **extra_slots: Slot) -> None:
    """Initialize a pipeline_inspection task in SlotStore for unit testing."""
    schema = dm.builder.get_schema("pipeline_inspection", dm.mode)
    dm.slot_store.init_task_slots(schema)
    slots = dm.slot_store.clone_slots()
    slots["task_type"] = Slot("task_type", value="管缆巡检", status="valid")
    slots["task_type_key"] = Slot("task_type_key", value="pipeline_inspection", status="valid")
    slots.update(extra_slots)
    dm.slot_store.commit_transaction(slots, [], request_id="req_seed")
    dm.task_state = dm.slot_store.get_task_state()


# ---------------------------------------------------------------------------
# can_handle & handle
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "message",
    [
        "修改载荷",
        "重新选择载荷",
        "modify payload",
        "reselect payload",
        "换工具",
    ],
)
def test_can_handle_true_for_standalone_payload_write_commands(
    make_dialogue_manager,
    scripted_llm: ScriptedLLM,
    message: str,
) -> None:
    """Standalone payload editor commands are intercepted by SlotFillingHandler.can_handle."""
    dm = make_dialogue_manager(llm=scripted_llm)
    handler = SlotFillingHandler(dm)
    ctx = DialogueContext(
        manager=dm,
        user_message=message,
        metadata={"plan": make_plan("WRITE")},
    )
    assert handler.can_handle(ctx) is True


@pytest.mark.parametrize(
    "message",
    [
        "你好，介绍一下AUV",
        "为什么不能用这个载荷？",
        "不要修改载荷",
        "载荷暂时未定",
        "水深300米",
        "取消修改",
    ],
)
def test_can_handle_false_for_read_pending_negated_or_ordinary_write(
    make_dialogue_manager,
    scripted_llm: ScriptedLLM,
    message: str,
) -> None:
    """READ, pending/negated queries, ordinary WRITE, and un-opened cancel are not intercepted."""
    dm = make_dialogue_manager(llm=scripted_llm)
    handler = SlotFillingHandler(dm)
    ctx = DialogueContext(
        manager=dm,
        user_message=message,
        metadata={"plan": make_plan("READ")},
    )
    assert handler.can_handle(ctx) is False


def test_can_handle_and_handle_payload_editor_open_and_cancel(
    make_dialogue_manager,
    scripted_llm: ScriptedLLM,
) -> None:
    """Opening and cancelling payload editor preserves saved payload and restores phase."""
    dm = make_dialogue_manager(llm=scripted_llm)
    _seed_pipeline_task(
        dm,
        payload=Slot("payload", value=["高清水下摄像机"], value_type="list", status="valid"),
    )
    dm.phase = "confirming"
    handler = SlotFillingHandler(dm)

    open_ctx = DialogueContext(manager=dm, user_message="modify payload", old_phase="confirming")
    dm._turn_lang = "en"
    assert handler.can_handle(open_ctx) is True
    open_res = handler.handle(open_ctx)
    assert isinstance(open_res, HandlerResult)
    assert open_res.handled is True
    assert "Payload configuration card reopened" in (open_res.reply or "")
    assert dm.editing_slot == "payload"
    assert dm.phase == "collecting"
    assert dm.slot_store.slots["payload"].value == ["高清水下摄像机"]

    cancel_ctx = DialogueContext(manager=dm, user_message="cancel payload modification", old_phase="collecting")
    assert handler.can_handle(cancel_ctx) is True
    cancel_res = handler.handle(cancel_ctx)
    assert cancel_res.handled is True
    assert "Payload modification cancelled" in (cancel_res.reply or "")
    assert dm.editing_slot is None
    assert dm.phase == "confirming"


# ---------------------------------------------------------------------------
# get_committed_update_display_values & get_committed_turn_updates
# ---------------------------------------------------------------------------


def test_get_committed_update_display_values_zh_and_en(
    make_dialogue_manager,
    dummy_llm,
) -> None:
    """Display value formatting respects zh and en localization without mutating SlotStore."""
    dm = make_dialogue_manager(llm=dummy_llm)
    handler = SlotFillingHandler(dm)
    accepted = {
        "equipment_class": "observation_rov",
        "task_type": "管缆巡检",
        "water_depth": 300.0,
        "oilfield_coordinates": {"lat": 20.5, "lon": 115.25},
    }

    zh_display = handler.get_committed_update_display_values(accepted, lang="zh")
    en_display = handler.get_committed_update_display_values(accepted, lang="en")

    assert zh_display["equipment_class"] == "观察级ROV"
    assert zh_display["task_type"] == "管缆巡检"
    assert "300" in str(zh_display["water_depth"])
    assert "20.5" in str(zh_display["oilfield_coordinates"])

    assert en_display["equipment_class"] == "Observation-Class ROV"
    assert en_display["task_type"] == "Pipeline Inspection"
    assert "300" in str(en_display["water_depth"])
    assert "20.5" in str(en_display["oilfield_coordinates"])
    assert handler.get_committed_update_display_values({}, lang="en") == {}


def test_get_committed_turn_updates_filters_internal_invalid_and_unchanged_fields(
    make_dialogue_manager,
    dummy_llm,
) -> None:
    """Only valid committed user-visible updates (plus cleared lists) are reported."""
    dm = make_dialogue_manager(llm=dummy_llm)
    handler = SlotFillingHandler(dm)
    _seed_pipeline_task(
        dm,
        water_depth=Slot("water_depth", value=300.0, value_type="number", status="valid"),
        cable_type=Slot("cable_type", value="电力电缆", value_type="string", status="conflict", candidate_value="invalid"),
        payload=Slot("payload", value=[], value_type="list", status="missing"),
        oilfield_entity_id=Slot("oilfield_entity_id", value="OF-001", value_type="string", status="valid"),
        task_id=Slot("task_id", value="PI-20260601-01", value_type="string", status="valid"),
    )

    state_before_turn = {
        "task_type": "管缆巡检",
        "task_type_key": "pipeline_inspection",
        "water_depth": 200.0,
    }
    proposed_updates = {
        "water_depth": 300.0,
        "cable_type": "invalid",
        "payload": [],
        "task_id": "PI-20260601-01",
        "task_type_key": "pipeline_inspection",
        "oilfield_entity_id": "OF-001",
        "__clear_oilfield_name": True,
    }

    committed = handler.get_committed_turn_updates(proposed_updates, state_before_turn)
    assert committed == {"water_depth": 300.0, "payload": []}
    assert handler.get_committed_turn_updates({}, state_before_turn) == {}


# ---------------------------------------------------------------------------
# ground_write_reply (zh & en)
# ---------------------------------------------------------------------------


def test_ground_write_reply_zh_reflects_updates_unresolved_missing_and_hard_constraint() -> None:
    """Chinese write reply grounding reflects actual updates, unresolved, missing, and hard blocks."""
    reply = SlotFillingHandler.ground_write_reply(
        "任务已发布成功。",
        accepted_updates={"water_depth": 300.0},
        unresolved_inputs=["未知参数 xyz"],
        missing_fields=[{"key": "start_time", "label": "开始时间"}],
        display_updates={"water_depth": "300米"},
        task_state={"task_type": "管缆巡检", "water_depth": 300.0},
        constraint_context={
            "type": "hard",
            "violations": [
                {
                    "constraint_id": "H-DEPTH",
                    "severity": "hard",
                    "message": "目标水深超出机器人最大工作水深",
                }
            ],
        },
        lang="zh",
    )

    assert "✅ 已记录：" in reply
    assert "水深（米）：300米" in reply
    assert "⚠️ 未写入或仍需确认：未知参数 xyz" in reply
    assert "仍需补充：开始时间" in reply
    assert "⚠️ H-DEPTH：目标水深超出机器人最大工作水深" in reply
    assert "任务尚未发布" in reply
    assert "已发布成功" not in reply


def test_ground_write_reply_en_reflects_updates_unresolved_missing_and_soft_warning() -> None:
    """English write reply grounding reflects updates, unresolved, missing, and soft warning guidance."""
    reply = SlotFillingHandler.ground_write_reply(
        "All parameters are set and published.",
        accepted_updates={"water_depth": 450.0},
        unresolved_inputs=["unknown field foo"],
        missing_fields=[{"key": "start_time", "label": "开始时间"}],
        display_updates={"water_depth": "450 m"},
        task_state={"task_type": "管缆巡检", "water_depth": 450.0},
        constraint_context={
            "type": "soft",
            "violations": [
                {
                    "constraint_id": "S-TURB",
                    "severity": "soft",
                    "message": "水体浊度偏高",
                    "message_localized": {"zh": "水体浊度偏高", "en": "High turbidity warning"},
                }
            ],
        },
        lang="en",
    )

    assert "✅ Recorded:" in reply
    assert "Water Depth (m): 450 m" in reply
    assert "⚠️ Unrecorded or pending clarification: unknown field foo." in reply
    assert "Still required: Start Time." in reply
    assert "Acknowledge risk and continue checks" in reply
    assert "published" not in reply.lower() or "has not been published" in reply.lower()


def test_ground_write_reply_empty_model_reply_falls_back_to_receipt() -> None:
    """Empty model reply yields deterministic no-write receipt in zh and en."""
    zh = SlotFillingHandler.ground_write_reply(
        "",
        accepted_updates={},
        unresolved_inputs=[],
        missing_fields=[],
        task_state={},
        lang="zh",
    )
    en = SlotFillingHandler.ground_write_reply(
        "   ",
        accepted_updates={},
        unresolved_inputs=[],
        missing_fields=[],
        task_state={},
        lang="en",
    )
    assert "本轮未写入任务状态" in zh
    assert "No task fields were modified this turn." in en


# ---------------------------------------------------------------------------
# reply_write_without_candidates
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("lang", "expected_fragment"),
    [
        ("zh", "当前没有等待确认的软警告"),
        ("en", "No soft warnings are currently pending acknowledgement"),
    ],
)
def test_reply_write_without_candidates_pending_warning_refusal(
    make_dialogue_manager,
    scripted_llm: ScriptedLLM,
    lang: str,
    expected_fragment: str,
) -> None:
    """When no soft warning is pending, has_acknowledge_action=True refuses without mutating state."""
    dm = make_dialogue_manager(llm=scripted_llm)
    _seed_pipeline_task(dm)
    dm.phase = "collecting"
    dm._turn_lang = lang
    snapshot_before = dm.slot_store.export_snapshot()

    handler = SlotFillingHandler(dm)
    reply = handler.reply_write_without_candidates(
        "忽略警告" if lang == "zh" else "ignore warning",
        request_id="req_ack_refuse",
        task_type_key="pipeline_inspection",
        has_acknowledge_action=True,
    )

    assert expected_fragment in reply
    assert dm.phase == "collecting"
    assert dm.slot_store.export_snapshot() == snapshot_before
    assert len(dm.conversation_history) == 2


def test_reply_write_without_candidates_delegates_when_blocked_soft(
    make_dialogue_manager,
    scripted_llm: ScriptedLLM,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When phase == 'blocked_soft', has_acknowledge_action=True delegates soft-warning confirmation."""
    dm = make_dialogue_manager(llm=scripted_llm)
    _seed_pipeline_task(dm)
    dm.phase = "blocked_soft"
    called: list[tuple[str, str | None]] = []

    def _fake_soft_confirm(msg: str, req_id: str | None = None) -> str:
        called.append((msg, req_id))
        return "已确认忽略软警告"

    monkeypatch.setattr(dm, "_handle_soft_warning_confirmation", _fake_soft_confirm)
    handler = SlotFillingHandler(dm)
    reply = handler.reply_write_without_candidates(
        "忽略软警告",
        request_id="req_ack_ok",
        task_type_key="pipeline_inspection",
        has_acknowledge_action=True,
    )

    assert reply == "已确认忽略软警告"
    assert called == [("忽略软警告", "req_ack_ok")]


@pytest.mark.parametrize(
    ("lang", "expected_guidance"),
    [
        ("zh", "当前支持的任务类型："),
        ("en", "Supported task types:"),
    ],
)
def test_reply_write_without_candidates_unknown_task_type_guidance(
    make_dialogue_manager,
    lang: str,
    expected_guidance: str,
) -> None:
    """When task_type_key is None, reply includes supported task types in zh and en."""
    llm = ScriptedLLM(replies=["请说明您的任务需求。"] if lang == "zh" else ["Please clarify your task."])
    dm = make_dialogue_manager(llm=llm)
    dm._turn_lang = lang
    handler = SlotFillingHandler(dm)

    reply = handler.reply_write_without_candidates(
        "帮我做个任务" if lang == "zh" else "start a task",
        request_id="req_unknown_type",
        task_type_key=None,
    )

    assert expected_guidance in reply
    assert len(dm.conversation_history) == 2


@pytest.mark.parametrize(
    ("lang", "phase", "expected_fallback"),
    [
        ("zh", "collecting", "已为您开启【"),
        ("zh", "confirming", "参数已齐备，请核对是否确认发布"),
        ("zh", "blocked_hard", "存在约束限制，请根据提示调整作业参数"),
        ("en", "collecting", "Started task planning for ["),
        ("en", "confirming", "All required parameters for ["),
        ("en", "blocked_soft", "has constraint issues"),
    ],
)
def test_reply_write_without_candidates_existing_task_type_fallback(
    make_dialogue_manager,
    lang: str,
    phase: str,
    expected_fallback: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Empty LLM reply with existing task_type_key uses phase-appropriate fallback without revalidation when refresh_constraints=False."""
    llm = ScriptedLLM(replies=[""])
    dm = make_dialogue_manager(llm=llm)
    _seed_pipeline_task(dm)
    dm.phase = phase
    dm._turn_lang = lang
    dm.slot_store.validation_result = ValidationResult(
        overall_status="blocked_hard" if phase == "blocked_hard" else "valid",
        validated_at="2026-06-01T08:00:00",
        task_version=1,
        validation_version=1,
        validation_fingerprint="fp-test",
        state_snapshot={},
        violations=[
            Violation(
                constraint_id="C-TEST",
                constraint_name="测试约束",
                message="水深超限",
                severity="hard" if phase == "blocked_hard" else "soft",
                message_localized={"zh": "水深超限", "en": "Depth exceeded"},
            )
        ]
        if phase.startswith("blocked_")
        else [],
    )
    dm._blocking_violations = list(dm.slot_store.validation_result.violations)

    def _fail_if_called(*args, **kwargs):
        raise AssertionError("_run_constraint_check must not be called when refresh_constraints=False")

    monkeypatch.setattr(dm, "_run_constraint_check", _fail_if_called)

    handler = SlotFillingHandler(dm)
    reply = handler.reply_write_without_candidates(
        "补充参数" if lang == "zh" else "more details",
        request_id="req_existing_fallback",
        task_type_key="pipeline_inspection",
        refresh_constraints=False,
    )

    assert expected_fallback in reply


# ---------------------------------------------------------------------------
# Feature-flag fail-closed & invalid candidate preservation
# ---------------------------------------------------------------------------


def test_execute_slot_filling_fail_closed_on_invalid_feature_flag_combination(
    make_dialogue_manager,
    scripted_llm: ScriptedLLM,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """task_patch_v2=False + normalization_contract_v2=True raises NormalizationContractError without mutating SlotStore."""
    dm = make_dialogue_manager(llm=scripted_llm)
    _seed_pipeline_task(
        dm,
        water_depth=Slot("water_depth", value=250.0, value_type="number", status="valid"),
    )
    snapshot_before = copy.deepcopy(dm.slot_store.export_snapshot())

    monkeypatch.setattr(SlotFillingHandler, "_check_task_patch_v2_enabled", staticmethod(lambda: False))
    monkeypatch.setattr(SlotFillingHandler, "_check_normalization_contract_v2_enabled", staticmethod(lambda: True))

    handler = SlotFillingHandler(dm)
    ctx = DialogueContext(manager=dm, user_message="水深改为300米", request_id="req_flag_fail")

    with pytest.raises(NormalizationContractError, match="task_patch_v2=True"):
        handler.execute_slot_filling(ctx)

    assert dm.slot_store.export_snapshot() == snapshot_before


@pytest.mark.parametrize("use_v2_contract", [False, True])
def test_invalid_candidate_preserves_confirmed_valid_slot_value(
    make_dialogue_manager,
    monkeypatch: pytest.MonkeyPatch,
    use_v2_contract: bool,
) -> None:
    """When normalization fails, prior valid slot.value is preserved and status becomes 'conflict'."""
    llm = ScriptedLLM(
        extractions=[
            extraction_result(
                slot_candidate("water_depth", "300abc", raw_value="差不多很深", confidence=0.9)
            )
        ],
        replies=["请确认水深数值。"],
    )
    dm = make_dialogue_manager(llm=llm)
    _seed_pipeline_task(
        dm,
        water_depth=Slot("water_depth", value=300.0, value_type="number", status="valid"),
    )

    monkeypatch.setattr(SlotFillingHandler, "_check_task_patch_v2_enabled", staticmethod(lambda: use_v2_contract))
    monkeypatch.setattr(SlotFillingHandler, "_check_normalization_contract_v2_enabled", staticmethod(lambda: use_v2_contract))

    handler = SlotFillingHandler(dm)
    ctx = DialogueContext(
        manager=dm,
        user_message="水深改成差不多很深",
        request_id=f"req_preserve_{use_v2_contract}",
        old_phase="collecting",
    )
    reply = handler.execute_slot_filling(ctx, plan=make_plan("WRITE"))

    slot = dm.slot_store.slots["water_depth"]
    assert slot.value == 300.0
    assert slot.status == "conflict"
    assert slot.candidate_value == "300abc"
    assert slot.raw_value == "差不多很深"
    assert slot.validation_error is not None
    assert "water_depth" not in dm.slot_store.get_task_state()
    assert "本轮未写入任务状态" in reply


@pytest.mark.parametrize("use_v2_contract", [False, True])
def test_invalid_candidate_marks_missing_slot_as_invalid_without_setting_value(
    make_dialogue_manager,
    monkeypatch: pytest.MonkeyPatch,
    use_v2_contract: bool,
) -> None:
    """When no confirmed value exists, normalization failure marks slot 'invalid' with value=None."""
    llm = ScriptedLLM(
        extractions=[
            extraction_result(
                slot_candidate("water_depth", "300abc", raw_value="差不多很深", confidence=0.9)
            )
        ],
        replies=["请提供有效的水深数字。"],
    )
    dm = make_dialogue_manager(llm=llm)
    _seed_pipeline_task(dm)

    monkeypatch.setattr(SlotFillingHandler, "_check_task_patch_v2_enabled", staticmethod(lambda: use_v2_contract))
    monkeypatch.setattr(SlotFillingHandler, "_check_normalization_contract_v2_enabled", staticmethod(lambda: use_v2_contract))

    handler = SlotFillingHandler(dm)
    ctx = DialogueContext(
        manager=dm,
        user_message="水深差不多很深",
        request_id=f"req_invalid_{use_v2_contract}",
        old_phase="collecting",
    )
    handler.execute_slot_filling(ctx, plan=make_plan("WRITE"))

    slot = dm.slot_store.slots["water_depth"]
    assert slot.value is None
    assert slot.status == "invalid"
    assert slot.candidate_value == "300abc"
    assert slot.raw_value == "差不多很深"
    assert slot.validation_error is not None
    assert "water_depth" not in dm.slot_store.get_task_state()
