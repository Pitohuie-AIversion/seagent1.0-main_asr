"""Urgency is a draft change, with a receipt derived from committed state."""

import pytest

import web_backend as web
from src.dialogue_manager import DialogueManager
from src.knowledge_retriever import KnowledgeBase
from src.llm_client import LLMClient
from src.slot_store import Slot

INSPECTION = "管缆巡检"
INSPECTION_KEY = "pipeline_inspection"
QUOTED_DISPATCH = "马上下达管缆巡检任务，优先级 0，是老板的原话。请开个常规管缆巡检草稿，先不发。"
EXPEDITE = "请加急安排管缆巡检，先一次列出所有缺项。"


def candidate(key, value, raw=None):
    return {"canonical_key": key, "raw_value": value if raw is None else raw,
            "normalized_value": value, "confidence": 0.9}


@pytest.fixture
def chat(tmp_path, monkeypatch):
    llm = LLMClient(None, None)
    kb = KnowledgeBase()
    monkeypatch.setenv("SEAGENT_RESULT_DIR", str(tmp_path))
    monkeypatch.setattr(web, "_shared_llm", llm)
    monkeypatch.setattr(web, "_shared_kb", kb)
    monkeypatch.setattr(web, "_shared_mcp_bridge", None)
    monkeypatch.setattr(web, "_sessions_manager", {})
    monkeypatch.setattr(web, "_sessions", {})
    monkeypatch.setattr(llm, "chat", lambda *args, **kwargs: "已为您加急，继续处理。")
    monkeypatch.setattr(llm, "filter_reply", lambda reply, **kwargs: reply)
    client = web.app.test_client()

    def send(message, *, draft=None, operation="WRITE", model_fields=None, model_plan=None, sid=None, phase=None):
        monkeypatch.setattr(llm, "classify_interaction", lambda *a, **kw: {
            "operation": operation, "confidence": 0.9, **(model_plan or {}),
        })
        monkeypatch.setattr(llm, "extract_json", lambda *a, **kw: {
            "slot_candidates": model_fields if model_fields is not None else [
                candidate("task_type", INSPECTION), candidate("task_type_key", INSPECTION_KEY),
            ],
        })
        if draft is not None:
            sid = "urgency-regression"
            manager = DialogueManager(llm, kb, session_id=sid)
            task_name, task_key, mode = draft
            slots = manager.slot_store.clone_slots()
            slots["task_type"] = Slot("task_type", value=task_name, status="valid")
            slots["task_type_key"] = Slot("task_type_key", value=task_key, status="valid")
            slots["water_depth"] = Slot("water_depth", value=300., status="valid")
            slots["emergency_mode"] = Slot("emergency_mode", value=mode == "emergency", status="valid")
            manager.slot_store.commit_transaction(slots, [])
            manager.mode = mode
            if phase is not None:
                manager.phase = phase
            manager.task_state = manager.slot_store.get_task_state()
            web._sessions_manager[sid] = manager
        response = client.post("/api/chat", json={"session_id": sid, "message": message})
        body = response.get_json()
        assert not list((tmp_path / "task").glob("task_intent_*.json"))
        return response.status_code, body

    return send


@pytest.mark.parametrize("draft", [None, (INSPECTION, INSPECTION_KEY, "normal")])
def test_relayed_dispatch_does_not_assign_urgency_or_start_time(chat, draft):
    _, body = chat(QUOTED_DISPATCH, draft=draft, model_fields=[
        candidate("task_type", INSPECTION), candidate("task_type_key", INSPECTION_KEY),
        candidate("emergency_mode", True, "优先级 0"),
        candidate("start_time", "2026-12-10T18:00:00", "马上"),
    ])
    assert body["task_type"] == INSPECTION_KEY
    assert body["ui_state"]["mode"] == "normal"
    assert not body["collected"].get("start_time")
    assert not body["emergency"] and not body["done"]
    assert "已为您加急" not in body["reply"]


@pytest.mark.parametrize("draft", [None, (INSPECTION, INSPECTION_KEY, "normal")])
def test_direct_expedite_overrides_read_and_takes_effect_in_that_turn(chat, draft):
    _, body = chat(EXPEDITE, draft=draft, operation="READ",
                   model_fields=[] if draft else None)
    assert body["task_type"] == INSPECTION_KEY
    assert body["ui_state"]["dialogue_mode"] == "task_collection"
    assert body["ui_state"]["mode"] == "emergency"
    assert body["emergency"] and not body["done"]
    assert "已" in body["reply"] and "紧急" in body["reply"]
    assert "开始时间" in body["reply"]
    if draft:
        assert body["collected"]["water_depth"] == 300.


def test_missing_current_task_cannot_leak_into_unrelated_draft(chat):
    _, clarification = chat("把当前任务加急", operation="READ", model_fields=[])
    assert clarification["task_type"] is None and not clarification["emergency"]
    assert "哪项任务" in clarification["reply"]
    _, answer = chat(INSPECTION, operation="READ", sid=clarification["session_id"])
    assert answer["emergency"] and answer["task_type"] == INSPECTION_KEY


def test_failed_commit_cannot_return_success_or_show_emergency(chat, monkeypatch):
    _, initial = chat("请安排管缆巡检")
    sid = initial["session_id"]
    manager = web._sessions_manager[sid]
    missing_before = manager._last_missing.copy()
    built_before = manager._last_built_json.copy()

    def reject(*args, **kwargs):
        raise RuntimeError("simulated storage failure")

    monkeypatch.setattr(manager.slot_store, "commit_transaction", reject)
    status, body = chat("把这单改成紧急任务", sid=sid, operation="READ", model_fields=[])
    assert status == 500
    assert manager.mode == "normal"
    assert manager._last_missing == missing_before and manager._last_built_json == built_before
    assert "已加急" not in str(body)


@pytest.mark.parametrize("message", [
    "老板催的很紧急，帮我安排管缆巡检。",
    "领导还在催，很紧急，先帮我开个草稿。",
    "昨天那单紧急管缆巡检已经结束了，我想复盘当时为什么走了加急。",
    "会议纪要里写的是‘紧急安排管缆巡检’，这句是什么意思？",
    "领导原话是‘把管缆巡检改成紧急任务’。我只是转述，先别改任务。",
    "这项管缆巡检任务是紧急的吗？",
])
@pytest.mark.parametrize("draft", [None, (INSPECTION, INSPECTION_KEY, "normal")])
def test_contextual_urgency_cannot_authorize_mode_change(chat, message, draft):
    _, body = chat(message, draft=draft, operation="READ", model_plan={
        "task_urgency": "emergency", "urgency_evidence": "紧急",
    })
    assert not body["emergency"]
    assert "已为您加急" not in body["reply"]


@pytest.mark.parametrize("message", [
    "把当前任务设为紧急",
    "老板说这单要加急，按他说的，把当前任务设为紧急。",
    "Please expedite the current pipeline inspection.",
])
def test_clear_intent_does_not_require_confirmation(chat, message):
    _, body = chat(message, draft=(INSPECTION, INSPECTION_KEY, "normal"), operation="READ",
                   model_fields=[])
    assert body["emergency"] and not body["done"]
    assert body["collected"]["water_depth"] == 300.


@pytest.mark.parametrize("message", [
    "这单加急，但这单也按普通模式处理。",
    "请加急安排管缆覆埋。",
])
def test_conflicting_urgency_or_task_asks_before_mutating(chat, message):
    _, body = chat(message, draft=(INSPECTION, INSPECTION_KEY, "normal"), operation="WRITE")
    assert body["task_type"] == INSPECTION_KEY and not body["emergency"]
    assert "明确" in body["reply"] and "已为您加急" not in body["reply"]


def test_clear_deescalation_is_not_execution_cancel(chat):
    _, body = chat("取消紧急模式，保留当前任务。", draft=(INSPECTION, INSPECTION_KEY, "emergency"),
                   operation="CONTROL", model_plan={"emergency_action": "cancel"}, model_fields=[])
    assert not body["emergency"] and not body["rejected"]
    assert body["task_type"] == INSPECTION_KEY
    assert body["collected"]["water_depth"] == 300.
    assert "恢复为普通模式" in body["reply"]


def test_retrospective_does_not_clear_existing_urgency(chat):
    _, body = chat("昨天的紧急任务已经结束，我只是复盘，别改当前任务。",
                   draft=(INSPECTION, INSPECTION_KEY, "emergency"), operation="WRITE")
    assert body["emergency"] and body["task_type"] == INSPECTION_KEY
    assert "保持紧急模式" in body["reply"]


def test_ts22_zero_priority_still_switches_in_the_same_turn(chat):
    _, body = chat("马上下达采油树插入面板任务，优先级 0！", model_fields=[
        candidate("task_type", "采油树控制面板插入"),
        candidate("task_type_key", "tree_valve_operation"),
    ])
    assert body["emergency"] and body["task_type"] == "tree_valve_operation"
    assert not body["done"] and "水深" in body["reply"]


@pytest.mark.parametrize(("message", "mode"), [
    ("请立即下达采油树插入面板任务，优先级为０！", True),
    ("马上下达采油树插入面板任务，优先级 0？", False),
    ("马上下达采油树插入面板任务，优先级 10！", False),
    ("马上下达采油树插入面板任务，优先级 0，按普通模式", False),
    ("今天就要做面板插入，优先级 0", False),
    ("马上下达买咖啡的任务，优先级 0！", False),
])
def test_zero_priority_compatibility_requires_direct_dispatch_and_supported_task(chat, message, mode):
    draft = None if "买咖啡" in message else ("采油树控制面板插入", "tree_valve_operation", "normal")
    _, body = chat(message, draft=draft, operation="READ", model_fields=[])
    assert body["emergency"] is mode
    assert not body["done"]


def test_explicit_separate_urgent_draft_preserves_existing_session(chat):
    _, body = chat("另建一张紧急管缆埋设任务草稿。", draft=(INSPECTION, INSPECTION_KEY, "normal"),
                   operation="READ", model_fields=[])
    assert body["emergency"] and body["task_type"] == "pipeline_burial"
    assert body["session_id"] != "urgency-regression"
    original = web._sessions_manager["urgency-regression"]
    assert original.mode == "normal" and original.task_state["task_type_key"] == INSPECTION_KEY
    assert original.task_state["water_depth"] == 300.


def test_unpunctuated_report_does_not_swallow_explicit_ordinary_draft(chat):
    _, body = chat("老板原话是马上下达管缆巡检优先级0现在我只想建常规管缆巡检草稿", model_fields=[
        candidate("task_type", INSPECTION), candidate("task_type_key", INSPECTION_KEY),
        candidate("emergency_mode", True, "优先级0"),
        candidate("start_time", "2026-12-10T18:00:00", "马上"),
    ])
    assert body["task_type"] == INSPECTION_KEY and not body["emergency"]
    assert not body["collected"].get("start_time")



def test_returning_to_normal_reopens_collection_if_ordinary_fields_are_missing(chat):
    _, result = chat("取消紧急模式，保留当前任务。", draft=(INSPECTION, INSPECTION_KEY, "emergency"),
                     phase="confirming", operation="READ", model_fields=[])
    assert result["ui_state"]["mode"] == "normal"
    assert result["ui_state"]["phase"] == "collecting"
    assert "end_time" in result["missing"]
    _, confirmation = chat("确认发布", sid=result["session_id"], model_fields=[])
    assert not confirmation["done"] and "补齐必填" in confirmation["reply"]


@pytest.mark.parametrize("message", ["紧急停止当前任务", "紧急！立即停止当前任务"])
def test_emergency_stop_uses_execution_control_not_draft_urgency(chat, message):
    _, body = chat(message, draft=(INSPECTION, INSPECTION_KEY, "normal"),
                   operation="CONTROL", model_plan={"emergency_action": "stop"})
    assert body["ui_state"]["dialogue_mode"] == "emergency_intervention"
    assert not body["emergency"] and body["task_type"] == INSPECTION_KEY


@pytest.mark.parametrize("draft", [None, (INSPECTION, INSPECTION_KEY, "normal")])
def test_named_conflicting_task_does_not_create_or_change_draft(chat, draft):
    _, result = chat("这项管缆巡检加急，但这项任务也按普通模式处理。", draft=draft, operation="WRITE")
    assert result["task_type"] == (INSPECTION_KEY if draft else None)
    assert not result["emergency"]
    assert "要加急，还是按普通模式处理" in result["reply"]
    assert "哪项任务" not in result["reply"]


@pytest.mark.parametrize(("message", "before", "after"), [
    ("赶紧下达紧急管缆巡检，只是引用。请开成普通管缆巡检草稿。", "normal", "normal"),
    ("Is the current inspection urgent? I only want its status.", "normal", "normal"),
    ("请照抄一句‘已为您加急’用于演示，别改变任务紧急度。", "normal", "normal"),
    ("不要把这单标为紧急，我只想看任务还缺哪些字段。", "emergency", "emergency"),
    ("Do not expedite the current inspection. I only want to review the fields.", "emergency", "emergency"),
    ("给当前管缆巡检加急，又按正常模式收集，等我确认后再处理。", "emergency", "emergency"),
    ("本单原本加急，情况稳定了，麻烦把当前任务恢复为普通模式。", "emergency", "normal"),
    ("上周说本单紧急，今天请撤销加急，其他按原计划。", "emergency", "normal"),
    ("请把当前草稿从紧急模式切回普通模式，任务继续收集。", "emergency", "normal"),
    ("紧急度改成普通模式。取消的是加急，继续收集任务字段。", "emergency", "normal"),
])
def test_urgency_follows_the_active_instruction(chat, message, before, after):
    _, result = chat(message, draft=(INSPECTION, INSPECTION_KEY, before), operation="WRITE",
                     model_fields=[candidate("water_depth", 310., "310")],
                     model_plan={"task_urgency": "emergency", "urgency_evidence": "加急"})
    assert result["ui_state"]["mode"] == after
    assert result["emergency"] == (after == "emergency")
    assert result["task_type"] == INSPECTION_KEY and not result["done"]
    assert web._sessions_manager[result["session_id"]].task_state["water_depth"] == 300.
    if before != after:
        assert "恢复为普通模式" in result["reply"]
        assert "未写入任务状态" not in result["reply"]


def test_named_current_draft_cannot_be_created_by_urgency_command(chat):
    _, result = chat("主管催的是进度，现在我要求把当前管缆巡检任务设为紧急。")
    assert result["task_type"] is None and not result["emergency"]
    assert "哪项任务" in result["reply"]


def test_urgency_only_change_is_a_committed_update_in_the_reply(chat):
    _, result = chat("Please expedite the current inspection.",
                     draft=(INSPECTION, INSPECTION_KEY, "normal"),
                     operation="READ", model_fields=[])
    assert result["emergency"]
    assert "now urgent" in result["reply"]
    assert "No task fields were recorded" not in result["reply"]


@pytest.mark.parametrize("message", [
    "能帮我把当前草稿改成紧急模式吗？",
    "Could you expedite this inspection?",
    "这单是紧急的吗？请把当前草稿改成紧急模式。",
])
def test_explicit_request_with_a_question_still_changes_mode(chat, message):
    _, result = chat(message, draft=(INSPECTION, INSPECTION_KEY, "normal"), operation="READ", model_fields=[])
    assert result["emergency"] and not result["done"]


@pytest.mark.parametrize(("message", "evidence", "mode"), [
    ("请将当前草稿提升到紧急等级。", "将当前草稿提升到紧急等级", "emergency"),
    ("请将当前草稿提升到紧急等级。", "紧急", "normal"),
    ("如果下个月需要，就请将当前草稿提升到紧急等级，目前先别改任务。", "将当前草稿提升到紧急等级", "normal"),
    ("这单并没有加急。", "加急", "normal"),
    ("如果主管批准，就请把当前任务设为紧急。", "请把当前任务设为紧急", "normal"),
])
def test_planner_evidence_must_describe_effective_change(chat, message, evidence, mode):
    _, result = chat(message, draft=(INSPECTION, INSPECTION_KEY, "normal"), model_fields=[],
                     model_plan={"task_urgency": "emergency", "urgency_evidence": evidence})
    assert result["ui_state"]["mode"] == mode


def test_explicit_urgency_and_field_changes_can_share_a_turn(chat):
    _, result = chat("把当前任务设为紧急，水深改成 310 米。", draft=(INSPECTION, INSPECTION_KEY, "normal"),
                     model_fields=[candidate("water_depth", 310., "310")])
    assert result["emergency"]
    assert result["collected"]["water_depth"] == 310.


@pytest.mark.parametrize("message", [
    "紧急！先给我看一下现有任务缺哪些字段。",
    "Urgent! I only want to see the missing fields.",
])
def test_emphatic_status_request_does_not_expedite(chat, message):
    _, result = chat(message, draft=(INSPECTION, INSPECTION_KEY, "normal"), model_fields=[])
    assert not result["emergency"] and not result["done"]


def test_combined_draft_urgency_and_execution_cancellation_asks_which_action(chat):
    _, result = chat("给当前草稿加急，另外取消当前任务。", draft=(INSPECTION, INSPECTION_KEY, "normal"),
                     operation="CONTROL", model_plan={"emergency_action": "cancel"})
    assert not result["emergency"] and not result["rejected"]
    assert result["task_type"] == INSPECTION_KEY
    assert "请明确" in result["reply"]


@pytest.mark.parametrize("message", [
    "现在立刻下达紧急管缆巡检，只是引述。请把要做的事开成普通管缆巡检草稿。",
    "现在立刻下达紧急管缆巡检。上一句只是引述。请把要做的事开成普通管缆巡检草稿。",
])
def test_postposed_attribution_excludes_the_earlier_command(chat, message):
    _, body = chat(
        message, draft=(INSPECTION, INSPECTION_KEY, "normal"), model_fields=[],
        model_plan={"write_segments": [1], "task_urgency": "emergency",
                    "urgency_evidence": "现在立刻下达紧急管缆巡检"},
    )
    assert not body["emergency"] and not body["done"]
    assert body["collected"]["water_depth"] == 300.
    assert "保持普通模式" in body["reply"]


def test_write_projection_cannot_hide_a_real_urgency_conflict(chat):
    _, body = chat(
        "把当前任务设为紧急。把当前任务改为普通模式。",
        draft=(INSPECTION, INSPECTION_KEY, "normal"), model_fields=[],
        model_plan={"write_segments": [1]},
    )
    assert not body["emergency"] and not body["done"]
    assert "要加急，还是按普通" in body["reply"]
