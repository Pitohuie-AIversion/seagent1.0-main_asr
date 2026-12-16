"""User-visible continuity across history, follow-up turns and network retries."""

from unittest.mock import Mock

import pytest

import web_backend as web
from src.dialogue_manager import DialogueManager
from src.history_manager import save_conversation
from tests.interaction_plan_support import ScriptedLLM, make_plan


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("SEAGENT_RESULT_DIR", str(tmp_path))
    llm = ScriptedLLM(default_plan=make_plan("READ"))
    manager = DialogueManager(llm, session_id="current")
    manager.conversation_history = [{"role": "user", "content": "水深300米"}]
    monkeypatch.setattr(web, "_sessions_manager", {"current": manager})
    monkeypatch.setattr(web, "_sessions", {})
    monkeypatch.setattr(web, "_reset_receipts", web.OrderedDict())
    monkeypatch.setattr(web, "_chat_turns", web.ChatTurns())
    monkeypatch.setattr(web, "_shared_llm", llm)
    monkeypatch.setattr(web, "_shared_kb", manager.kb)
    return web.app.test_client(), manager


def test_view_restore_and_return_do_not_overwrite_draft(workspace):
    client, manager = workspace
    before = manager.export_snapshot()
    history = [{"role": "assistant", "content": "另一项任务"}]
    hid = save_conversation("past", history, {}, {}, "normal", "collecting", slot_store=manager.slot_store)
    preview = client.get("/api/history/preview", query_string={"history_id": hid})
    assert preview.status_code == 200 and preview.json["conversation_history"] == history
    assert list(web._sessions_manager) == ["current"]
    assert client.get("/api/history/preview?history_id=missing.json").status_code == 404
    restored = client.post("/api/history/load", json={
        "history_id": hid, "session_id": "current", "open_separately": True,
    }).json
    assert restored["session_id"] != "current" and restored["conversation_history"] == history
    child = {"session_id": restored["session_id"]}
    assert client.get("/api/session/state", query_string=child).json["can_return"]
    returned = client.post("/api/session/resume", json=child).json
    assert returned["session_id"] == "current" and returned["history"] == before["conversation_history"]
    assert manager.export_snapshot() == before
    assert client.post("/api/session/resume", json={"session_id": "current"}).status_code == 409


def test_new_urgent_task_preserves_parent_across_reload(workspace, monkeypatch):
    client, manager = workspace
    manager.task_state["task_type_key"] = "pipeline_inspection"
    before = manager.export_snapshot()
    monkeypatch.setattr(DialogueManager, "process", Mock(return_value="新草稿"))
    result = client.post("/api/chat", json={
        "session_id": "current", "message": "另外安排一个紧急管缆巡检任务",
    }).json
    child = {"session_id": result["session_id"]}
    assert child["session_id"] != "current" and result["can_return"]
    assert client.get("/api/session/state", query_string=child).json["can_return"]
    assert client.post("/api/session/resume", json=child).json["session_id"] == "current"
    assert manager.export_snapshot() == before


def test_reset_from_history_keeps_return_path_but_invalidates_old_id(workspace):
    client, manager = workspace
    before = manager.export_snapshot()
    hid = save_conversation("past", [{"role": "assistant", "content": "旧任务"}], {}, {},
                            "normal", "collecting", slot_store=manager.slot_store)
    child = client.post("/api/history/load", json={
        "history_id": hid, "session_id": "current", "open_separately": True,
    }).json["session_id"]
    reset = client.post("/api/reset", json={"session_id": child, "preserve_return": True}).json
    assert reset["reset"] and reset["can_return"] and reset["session_id"] not in {child, "current"}
    assert not client.get("/api/session/state", query_string={"session_id": child}).json["exists"]
    empty = {"session_id": reset["session_id"]}
    state = client.get("/api/session/state", query_string=empty).json
    assert state["can_return"] and not state["history"]
    assert client.post("/api/session/resume", json=empty).json["history"] == before["conversation_history"]
    assert manager.export_snapshot() == before
    assert client.post("/api/reset", json={"session_id": "current", "preserve_return": True}).json == {
        "ok": True, "reset": True,
    }
    assert not client.get("/api/session/state", query_string=empty).json["can_return"]


def test_lost_reset_response_replays_same_replacement_and_rejects_stale_request(workspace):
    client, parent = workspace
    hid = save_conversation("past", [], {}, {}, "normal", "collecting", slot_store=parent.slot_store)
    child = client.post("/api/history/load", json={
        "history_id": hid, "session_id": "current", "open_separately": True,
    }).json["session_id"]
    payload = dict(session_id=child, preserve_return=True, client_reset_id="a" * 32)
    first = client.post("/api/reset", json=payload)
    assert first.status_code == 200 and first.json["can_return"]
    late = client.post("/api/chat", json=dict(session_id=child, message="迟到的请求", client_turn_id="c" * 32))
    assert late.status_code == 409 and child not in web._sessions_manager
    assert client.post("/api/reset", json=payload).json == first.json
    replacement = first.json["session_id"]
    assert set(web._sessions_manager) == {"current", replacement}
    assert client.post("/api/reset", json={**payload, "client_reset_id": "b" * 32}).status_code == 409
    assert client.post("/api/reset", json={**payload, "preserve_return": False}).status_code == 409
    assert client.post("/api/reset", json={**payload, "client_reset_id": 42}).status_code == 400
    assert client.post("/api/session/resume", json={"session_id": replacement}).json["session_id"] == "current"
    client.post("/api/reset", json={"session_id": replacement})
    assert client.post("/api/reset", json=payload).status_code == 409


def test_followup_reports_current_dispatch_without_republishing(workspace, monkeypatch):
    client, manager = workspace
    manager.phase = "done"
    manager._last_built_json = {"intent_id": "TI2026072101"}
    manager.final_result = manager._last_built_json
    monkeypatch.setattr(manager, "process", Mock(return_value="300米"))
    monkeypatch.setattr(web, "_restored_dispatch", lambda _: {"state": "CONFIRMED"})
    send = Mock()
    monkeypatch.setattr(web, "_send_finalized_intent", send)
    response = client.post("/api/chat", json={"session_id": "current", "message": "当前水深？"})
    assert response.status_code == 200
    assert response.json["newly_archived"] is False
    assert response.json["ros2_dispatch"] == {"state": "CONFIRMED"}
    send.assert_not_called()


def test_network_retry_replays_one_turn_but_new_turn_is_processed(workspace, monkeypatch):
    client, manager = workspace
    process = Mock(return_value="已收到")
    monkeypatch.setattr(manager, "process", process)
    payload = dict(session_id="current", message="继续", client_turn_id="a" * 32)
    first = client.post("/api/chat", json=payload)
    replay = client.post("/api/chat", json=payload)
    assert first.status_code == replay.status_code == 200
    assert process.call_count == 1
    assert replay.json["replayed"] and replay.json["reply"] == first.json["reply"]
    assert replay.json["request_id"] != first.json["request_id"]
    assert client.post("/api/chat", json={**payload, "message": "另一条"}).status_code == 409
    assert client.post("/api/chat", json={**payload, "client_turn_id": "b" * 32}).status_code == 200
    assert process.call_count == 2
    client.post("/api/reset", json={"session_id": "current"})
    assert client.post("/api/chat", json=payload).status_code == 409


def test_first_turn_retry_before_session_id_and_failure_recovery(workspace, monkeypatch):
    client, _ = workspace
    process = Mock(side_effect=[ValueError("invalid"), "received"])
    monkeypatch.setattr(DialogueManager, "process", process)
    payload = dict(message="第一句", client_turn_id="c" * 32)
    assert client.post("/api/chat", json=payload).status_code == 400
    result = client.post("/api/chat", json=payload)
    assert result.status_code == 200
    retry = client.post("/api/chat", json=payload)
    assert retry.json["session_id"] == result.json["session_id"]
    assert process.call_count == 2


@pytest.mark.parametrize("eviction", ["time", "capacity"])
def test_first_turn_replay_only_never_creates_a_second_draft(workspace, monkeypatch, eviction):
    client, _ = workspace
    now = 0
    monkeypatch.setattr("src.chat_turns.monotonic", lambda: now)
    monkeypatch.setattr(web, "_chat_turns", web.ChatTurns(limit=2))
    process = Mock(return_value="已记录")
    monkeypatch.setattr(DialogueManager, "process", process)
    payload = dict(message="首次发送", client_turn_id="b" * 32)
    sid = client.post("/api/chat", json=payload).json["session_id"]
    headers = {"X-Trial-Replay-Only": "1"}
    followup = dict(session_id=sid, message="水深 280 米", client_turn_id="c" * 32)
    assert client.post("/api/chat", json=followup).status_code == 200
    now = 899
    assert client.post("/api/chat", json=payload, headers=headers).json["replayed"]
    if eviction == "capacity":
        client.post("/api/chat", json=dict(followup, client_turn_id="e" * 32))
    else:
        now = 901
    before = process.call_count
    late = client.post("/api/chat", json=payload, headers=headers)
    assert late.status_code == 409 and late.json["error"] == "SessionChanged"
    assert set(web._sessions_manager) == {"current", sid} and process.call_count == before


def test_duplicate_in_flight_does_not_enter_model_twice(workspace, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    client, manager = workspace
    entered, release = Event(), Event()

    def wait_for_reply(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return "完成"

    monkeypatch.setattr(manager, "process", wait_for_reply)
    payload = dict(session_id="current", message="查询", client_turn_id="d" * 32)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(client.post, "/api/chat", json=payload)
        try:
            assert entered.wait(5)
            second = web.app.test_client().post("/api/chat", json=payload)
            assert second.status_code == 409 and second.json["retryable"]
        finally:
            release.set()
        assert first.result().status_code == 200


def test_collecting_turn_exposes_beijing_start_without_changing_task(workspace, monkeypatch):
    client, manager = workspace
    manager._last_built_json = {"start_time": "2026-12-15T11:00:00"}
    monkeypatch.setattr(manager, "process", Mock(return_value="请补充参数"))
    result = client.post("/api/chat", json={"session_id": "current", "message": "稍后开工"})
    assert result.json["planned_start_at"] == "2026-12-15T03:00:00+00:00"
    refreshed = client.get("/api/session/state?session_id=current").json
    assert refreshed["planned_start_at"] == result.json["planned_start_at"]
    assert manager.phase == "collecting"
    manager.phase = "rejected"
    assert client.get("/api/session/state?session_id=current").json["planned_start_at"] is None


@pytest.mark.parametrize("value, expected", [
    ("2026-12-15T11:00:00", "2026-12-15T03:00:00+00:00"),
    ("2026-12-15T03:00:00+00:00", "2026-12-15T03:00:00+00:00"),
    ("2026-12-14T22:00:00-05:00", "2026-12-15T03:00:00+00:00"),
    ("2026-12-15T03:00:00Z", "2026-12-15T03:00:00+00:00"),
    ("2026-02-30T11:00:00", None),
])
def test_schedule_hint_uses_the_same_instant_after_dialogue_validation(workspace, value, expected):
    from src.slot_store import Slot
    _, manager = workspace
    slots = {"start_time": Slot("start_time", candidate_value=value, status="candidate")}
    manager._normalize_and_validate_in_transaction(slots, "pipeline_inspection")
    slot = slots["start_time"]
    assert slot.status == ("valid" if expected else "invalid")
    if expected:
        manager._last_built_json = {"start_time": slot.value}
        assert web._draft_start(manager) == expected


@pytest.fixture
def scheduled_notice(workspace, monkeypatch):
    from copy import deepcopy
    from datetime import timedelta

    from src.simulated_time import get_current_datetime
    from tests.test_slot_consistency import seed_complete_valid_pipeline_task

    _, manager = workspace
    seed_complete_valid_pipeline_task(manager, manager.kb)
    now = get_current_datetime()
    for key, hours in (("start_time", 3), ("end_time", 5)):
        manager.slot_store.slots[key].value = (now + timedelta(hours=hours)).isoformat(timespec="seconds")
    manager._rebuild_cache()
    manager._soft_whitelist.clear()
    sample = manager.kb.get_unit_state_snapshot(manager.task_state["equipment_unit_id"])
    sample["state"]["_observations"] = {"overall_status": {
        "observed_at": now.isoformat(), "received_at": now.isoformat(),
        "source": "internal_beta_simulator", "quality": "good",
    }}
    monkeypatch.setattr(manager.kb, "get_unit_state_snapshot", lambda unit: deepcopy(sample))
    before = manager._refresh_validation("preview")
    assert [v.constraint_id for v in before.violations] == ["C032"]
    manager._blocking_violations = before.violations.copy()
    manager.phase = "blocked_soft"
    manager._handle_soft_warning_confirmation("忽略警告", "notice-ack")
    assert manager.phase == "confirming"
    assert manager._is_whitelisted(before.violations[0])
    return manager, sample


def test_scheduled_notice_survives_repeated_equivalent_samples(scheduled_notice):
    from datetime import timedelta

    from src.simulated_time import get_current_datetime
    from src.ui_state_builder import _build_constraint_state

    manager, sample = scheduled_notice
    original, = manager.slot_store.validation_acknowledgements
    for minute in (1, 2):
        timestamp = (get_current_datetime() + timedelta(minutes=minute)).isoformat()
        sample["state_version"] += 1
        sample["store_version"] += 1
        sample["updated_at"] = timestamp
        sample["state"].update(version=sample["state_version"], updated_at=timestamp, update_timestamp=timestamp)
        sample["state"]["_observations"]["overall_status"].update(observed_at=timestamp, received_at=timestamp)
        result = manager._refresh_validation("publish")
        assert manager._is_whitelisted(result.violations[0])
        ack, = manager._get_valid_acknowledgements(result)
        assert ack.acknowledged_at == original.acknowledged_at
        assert ack.state_version == sample["state_version"]
        assert ack.validation_fingerprint == result.validation_fingerprint != original.validation_fingerprint
        assert not _build_constraint_state(manager)["soft_warnings"]
        assert len(manager.slot_store.validation_acknowledgements) == 1


@pytest.mark.parametrize("change", ["reading", "source", "quality", "task"])
def test_scheduled_notice_requires_new_ack_after_change(scheduled_notice, change):
    manager, sample = scheduled_notice
    if change == "task":
        manager.slot_store.version += 1
    else:
        sample["state_version"] += 1
        sample["state"]["version"] = sample["state_version"]
        if change == "reading":
            sample["state"]["water_turbidity"] = 1.25
        else:
            sample["state"]["_observations"]["overall_status"][change] = "changed"
    result = manager._refresh_validation("publish")
    assert [v.constraint_id for v in result.violations] == ["C032"]
    assert not manager._is_whitelisted(result.violations[0])
    assert not manager._get_valid_acknowledgements(result)


def test_future_notice_does_not_carry_across_other_validation_changes(scheduled_notice):
    from dataclasses import replace

    manager, sample = scheduled_notice
    previous = manager.slot_store.validation_result
    original, = manager.slot_store.validation_acknowledgements
    notice, = previous.violations
    fresh = dict(sample, state_version=sample["state_version"] + 1)
    current = replace(previous, state_snapshot=fresh, validation_fingerprint="new",
                      validation_version=previous.validation_version + 1)
    for changed in (
        replace(current, state_snapshot=dict(fresh, unit_id="another")),
        replace(current, state_snapshot=dict(fresh, status_ref="another")),
        replace(current, violations=[replace(notice, message="changed")]),
        replace(current, violations=[notice, replace(notice, severity="hard")]),
        replace(current, overall_status="validation_error", error={"code": "FAILED"}),
        replace(current, overall_status="valid", violations=[]),
    ):
        manager._refresh_future_notice_ack(previous, changed)
        assert manager.slot_store.validation_acknowledgements == [original]
        assert not manager._get_valid_acknowledgements(changed)


def test_publication_requires_the_reviewed_draft_even_after_a_lost_edit(workspace, monkeypatch, tmp_path):
    from tests.test_slot_consistency import seed_complete_valid_pipeline_task
    from tests.interaction_plan_support import extraction_result, slot_candidate

    client, manager = workspace
    monkeypatch.setattr(web, "_shared_mcp_bridge", None)
    seed_complete_valid_pipeline_task(manager, manager.kb)
    manager._refresh_validation("preview")
    initial = client.get("/api/session/state?session_id=current").json
    manager.llm.queue_plan(make_plan("WRITE"))
    manager.llm.queue_extraction(extraction_result(slot_candidate("water_depth", 280.0)))
    changed = client.post("/api/chat", json={"session_id": "current", "message": "水深改为280米"}).json
    assert changed["collected"]["water_depth"] == 280 and changed["ui_state"]["phase"] == "confirming"
    for token, message in ((initial.get("publication_token"), "确认发布"), (None, "Confirm publication")):
        blocked = client.post("/api/chat", json={
            "session_id": "current", "message": message, "publication_token": token,
        })
        assert blocked.status_code == 409 and blocked.json["error"] == "DraftChanged"
        assert manager.phase == "confirming" and not list(tmp_path.rglob("task_intent_*.json"))
    assert initial["publication_token"] != changed["publication_token"]
    publish = {"session_id": "current", "message": "确认发布",
               "publication_token": changed["publication_token"], "client_turn_id": "e" * 32}
    assert client.post("/api/chat", json=publish).json["newly_archived"]
    assert client.post("/api/chat", json=publish).json["newly_archived"] is False
    assert len(list(tmp_path.rglob("task_intent_*.json"))) == 1


def test_turn_replay_preserves_live_draft_and_does_not_repeat_side_effects(workspace, monkeypatch):
    client, manager = workspace
    process = Mock(return_value="已记录")
    monkeypatch.setattr(manager, "process", process)
    payload = dict(session_id="current", message="水深280米", client_turn_id="f" * 32)
    manager._last_built_json = {"water_depth": 280}
    first = client.post("/api/chat", json=payload).json
    manager._last_built_json = {"water_depth": 260}
    client.post("/api/chat", json={**payload, "message": "水深260米", "client_turn_id": "a" * 32})
    replay = client.post("/api/chat", json=payload).json
    assert first["collected"]["water_depth"] == 280
    assert replay["replayed"] and replay["collected"]["water_depth"] == 260
    assert not replay["newly_archived"] and not replay.get("ros2_control")
    assert process.call_count == 2


def test_history_followups_survive_return_and_later_writes(workspace, monkeypatch):
    from src.history_manager import list_history, load_history
    from tests.test_slot_consistency import seed_complete_valid_pipeline_task

    client, manager = workspace
    monkeypatch.setattr(web, "_shared_mcp_bridge", None)
    seed_complete_valid_pipeline_task(manager, manager.kb)
    token = client.get("/api/session/state?session_id=current").json["publication_token"]
    assert client.post("/api/chat", json={"session_id": "current", "message": "确认发布",
                                          "publication_token": token}).json["newly_archived"]
    original, = list_history()
    child = client.post("/api/history/load", json={
        "history_id": original["id"], "open_separately": True, "session_id": "current",
    }).json["session_id"]
    for query in ("查询任务载荷", "查询设备型号"):
        assert client.post("/api/chat", json={"session_id": child, "message": query}).status_code == 200
    assert client.post("/api/session/resume", json={"session_id": child}).json["session_id"] == "current"
    assert client.post("/api/chat", json={"session_id": "current", "message": "查询水深"}).status_code == 200
    messages = {row["id"]: [m["content"] for m in load_history(row["id"])["conversation_history"]]
                for row in list_history()}
    assert len(messages) == 2 and "查询水深" in messages.pop(original["id"])
    branch, = messages.values()
    assert "查询任务载荷" in branch and "查询设备型号" in branch and "查询水深" not in branch


@pytest.mark.parametrize("change,refresh", [
    ({"turbidity": 35, "water_turbidity": 35}, False),
    ({"turbidity": 1, "water_turbidity": 1, "current_velocity": 0.7}, True),
    ({"current_velocity": 0.7}, True),
])
def test_acknowledge_only_the_displayed_warnings(workspace, change, refresh):
    from tests.test_slot_consistency import seed_complete_valid_pipeline_task

    client, manager = workspace
    seed_complete_valid_pipeline_task(manager, manager.kb)
    unit = manager.task_state["equipment_unit_id"]
    manager.kb.state_info.set_status(unit, {"turbidity": 12, "water_turbidity": 12})
    state = "/api/session/state?session_id=current&refresh_constraints=1"
    shown = client.get(state).json
    assert shown["ui_state"]["phase"] == "blocked_soft"
    manager.kb.state_info.set_status(unit, change)
    if refresh:
        client.get(state)
    payload = {"session_id": "current", "message": "忽略警告"}
    for token in (shown.get("publication_token"), None):
        stale = client.post("/api/chat", json=dict(payload, publication_token=token))
        assert stale.status_code == 409 and stale.json["error"] == "WarningsChanged"
        assert manager.phase == "blocked_soft" and not manager.slot_store.validation_acknowledgements
    latest = client.get(state).json
    confirmed = client.post("/api/chat", json=dict(payload, publication_token=latest["publication_token"]))
    assert confirmed.status_code == 200 and manager.phase == "confirming"
    assert not confirmed.json["newly_archived"]
    assert {a.value for a in manager.slot_store.validation_acknowledgements} == {
        v.observed_value for v in manager.slot_store.validation_result.violations
    }


def test_busy_restore_is_bounded_and_never_reads_a_partial_turn(workspace):
    from concurrent.futures import ThreadPoolExecutor

    client, manager = workspace
    path = "/api/session/state?session_id=current&restore=1"
    with ThreadPoolExecutor(max_workers=1) as pool:
        with manager._session_lock:
            future = pool.submit(client.get, path)
            busy = future.result(timeout=4)
            assert busy.status_code == 503 and busy.json["error"] == "SessionBusy"
            assert "history" not in busy.json
    assert client.get(path).json["history"] == manager.conversation_history


@pytest.fixture
def publishing(workspace, monkeypatch):
    from tests.test_slot_consistency import seed_complete_valid_pipeline_task

    client, manager = workspace
    monkeypatch.setattr(web, "get_mcp_bridge", lambda: None)
    seed_complete_valid_pipeline_task(manager, manager.kb)
    manager._refresh_validation("preview")
    token = client.get("/api/session/state?session_id=current").json["publication_token"]
    return client, {"session_id": "current", "message": "确认发布",
                    "publication_token": token, "client_turn_id": "d" * 32}


def test_archive_registration_failure_requires_review_instead_of_republishing(publishing, tmp_path, monkeypatch):
    client, payload = publishing
    with monkeypatch.context() as fault:
        fault.setattr(web.DispatchJournal, "register_archived", Mock(side_effect=OSError("journal unavailable")))
        first = client.post("/api/chat", json=payload)
    assert first.status_code == 409 and first.json["error"] == "ArchiveReviewRequired"
    assert not first.json["retryable"] and first.json["dispatch_state"] == "UNTRACKED"
    path, = tmp_path.rglob("task_intent_*.json")
    saved = path.read_bytes()
    state = client.get("/api/session/state?session_id=current").json
    assert state["archive_review_id"] == first.json["intent_id"] == "TI2026063001"
    assert state["ui_state"]["workflow_phase"] == "archive_review"
    assert state["ui_state"]["archive_review_id"] == first.json["intent_id"]
    assert state["ui_state"]["read_only"] and not any(state["ui_state"]["actions"].values())
    assert not state["publication_token"]
    for turn in ("d", "e"):
        retry = client.post("/api/chat", json=dict(payload, client_turn_id=turn * 32))
        assert retry.status_code == 409 and not retry.json["retryable"]
        assert retry.json["error"] == "ArchiveReviewRequired"
    assert list(tmp_path.rglob("task_intent_*.json")) == [path] and path.read_bytes() == saved
    assert not web.list_history()


@pytest.mark.parametrize("recover_at", ["replay", "reset", "snapshot"])
def test_failed_history_save_recovers_without_republishing(publishing, monkeypatch, tmp_path, recover_at):
    client, payload = publishing
    reset = dict(session_id="current", client_reset_id="b" * 32, preserve_return=True)
    with monkeypatch.context() as fault:
        fault.setattr(web, "save_conversation", Mock(side_effect=OSError("history full")))
        first = client.post("/api/chat", json=payload)
        assert first.status_code == 200 and first.json["newly_archived"]
        assert first.json["history_pending"] and not web.list_history()
        blocked = client.post("/api/reset", json=reset)
        assert blocked.status_code == 503 and blocked.json["error"] == "HistorySavePending"
        assert client.get("/api/session/state?session_id=current").json["history_pending"]
    if recover_at == "replay":
        result = client.post("/api/chat", json=payload).json
        assert result["replayed"] and not result["newly_archived"] and not result["history_pending"]
    elif recover_at == "snapshot":
        assert not client.get("/api/session/state?session_id=current").json["history_pending"]
    assert client.post("/api/reset", json=reset).json["reset"]
    record, = web.list_history()
    assert web.load_history(record["id"])["conversation_history"][-2]["content"] == "确认发布"
    assert len(list(tmp_path.rglob("task_intent_*.json"))) == 1


def test_early_write_failure_remains_retryable_and_does_not_require_review(publishing, monkeypatch, tmp_path):
    from src.task_intent_builder import TaskIntentBuilder

    client, payload = publishing
    with monkeypatch.context() as fault:
        fault.setattr(TaskIntentBuilder, "create_staging", Mock(side_effect=web.TaskPersistenceError("unavailable")))
        first = client.post("/api/chat", json=payload)
    assert first.status_code == 500 and first.json["retryable"]
    assert not list(tmp_path.rglob("task_intent_*.json"))
    state = client.get("/api/session/state?session_id=current").json
    assert not state["archive_review_id"] and state["ui_state"]["actions"]["can_publish"]
    assert client.post("/api/chat", json=dict(payload, publication_token=state["publication_token"])).json["newly_archived"]


@pytest.mark.parametrize("eviction", ["time", "capacity"])
def test_old_edit_never_overwrites_newer_draft_after_receipt_eviction(workspace, monkeypatch, eviction):
    from tests.interaction_plan_support import extraction_result, slot_candidate
    from tests.test_slot_consistency import seed_complete_valid_pipeline_task

    client, manager = workspace
    seed_complete_valid_pipeline_task(manager, manager.kb)
    manager.slot_store.slots.pop("end_point")
    manager._rebuild_cache()
    manager.phase = "collecting"
    now = 0
    monkeypatch.setattr("src.chat_turns.monotonic", lambda: now)
    monkeypatch.setattr(web, "_chat_turns", web.ChatTurns(limit=1 if eviction == "capacity" else 2))
    for depth in (280, 260, 280):
        manager.llm.queue_plan(make_plan("WRITE"))
        manager.llm.queue_extraction(extraction_result(slot_candidate("water_depth", float(depth))))
    old = dict(session_id="current", message="水深改为280米", client_turn_id="a" * 32)
    newer = dict(old, message="水深改为260米", client_turn_id="b" * 32)
    assert client.post("/api/chat", json=old).json["collected"]["water_depth"] == 280
    assert client.post("/api/chat", json=newer).json["collected"]["water_depth"] == 260
    now = 901 if eviction == "time" else 1
    replay = client.post("/api/chat", json=old)
    assert replay.status_code == 200 and replay.json.get("replayed")
    assert replay.json["collected"]["water_depth"] == 260 and len(manager.llm.extract_calls) == 2
    assert client.post("/api/chat", json=dict(old, message="另一项修改")).status_code == 409
    fresh = client.post("/api/chat", json=dict(old, client_turn_id="c" * 32))
    assert fresh.json["collected"]["water_depth"] == 280 and len(manager.llm.extract_calls) == 3


def test_undelivered_edit_must_match_draft_version_on_retry(workspace, monkeypatch):
    client, manager = workspace
    process = Mock(return_value="已处理")
    monkeypatch.setattr(manager, "process", process)
    version = manager.slot_store.version
    payload = dict(session_id="current", message="修改", client_turn_id="b" * 32)
    stale = client.post("/api/chat", json=dict(payload, retry_slot_version=version + 1))
    assert stale.status_code == 409 and stale.json["error"] == "RetryDraftChanged"
    process.assert_not_called()
    assert client.post("/api/chat", json=dict(payload, retry_slot_version=version)).status_code == 200
    assert process.call_count == 1


def test_publication_lookup_binds_to_original_turn_even_after_reset(publishing, monkeypatch):
    client, payload = publishing
    monkeypatch.setattr(web, "_chat_turns", web.ChatTurns(limit=1, ttl=0))
    query = dict(session_id="current", publication_turn_id=payload["client_turn_id"], receipt_only="1")

    def lookup(**changes):
        return client.get("/api/session/state", query_string=dict(query, **changes)).json

    assert lookup() == {"ok": True, "intent_id": None}
    order = client.post("/api/chat", json=payload).json["final_json"]["intent_id"]
    assert lookup() == {"ok": True, "intent_id": order}
    assert lookup(publication_turn_id="e" * 32)["intent_id"] is None
    assert lookup(session_id="other")["intent_id"] is None
    assert client.post("/api/reset", json=dict(session_id="current")).status_code == 200
    assert lookup() == {"ok": True, "intent_id": order}
    assert not web._sessions_manager


@pytest.mark.parametrize("persistent", [False, True])
def test_return_flushes_pending_history_branch_without_overwriting_original(publishing, monkeypatch, persistent):
    from src.history_manager import list_history, load_history

    client, payload = publishing
    assert client.post("/api/chat", json=payload).json["newly_archived"]
    original, = list_history()
    child = client.post("/api/history/load", json=dict(
        session_id="current", history_id=original["id"], open_separately=True,
    )).json["session_id"]
    with monkeypatch.context() as fault:
        fault.setattr(web, "save_conversation", Mock(side_effect=OSError("unavailable")))
        response = client.post("/api/chat", json=dict(session_id=child, message="查询设备型号"))
        assert response.json["history_pending"]
        if persistent:
            blocked = client.post("/api/session/resume", json=dict(session_id=child))
            assert blocked.status_code == 503 and blocked.json["error"] == "HistorySavePending"
            assert web._sessions_manager[child].history_pending
    returned = client.post("/api/session/resume", json=dict(session_id=child))
    assert returned.json["session_id"] == "current"
    assert not web._sessions_manager[child].history_pending
    records = {row["id"]: load_history(row["id"])["conversation_history"] for row in list_history()}
    assert len(records) == 2
    assert "查询设备型号" not in [m["content"] for m in records.pop(original["id"])]
    assert "查询设备型号" in [m["content"] for m in next(iter(records.values()))]


@pytest.mark.parametrize("action", ["chat", "reset"])
def test_stale_first_write_cannot_change_current_draft(workspace, monkeypatch, action):
    client, manager = workspace
    process = Mock(return_value="已处理")
    monkeypatch.setattr(manager, "process", process)
    version = manager.slot_store.version
    data = dict(session_id="current", expected_slot_version=version + 1, message="修改",
                client_turn_id="b" * 32, client_reset_id="c" * 32, preserve_return=True)
    stale = client.post("/api/" + action, json=data)
    assert stale.status_code == 409 and stale.json["error"] == "DraftVersionChanged"
    process.assert_not_called()
    assert web._sessions_manager["current"] is manager
    data["expected_slot_version"] = version
    assert client.post("/api/" + action, json=data).status_code == 200
    assert client.post("/api/" + action, json=data).status_code == 200
    assert process.call_count == int(action == "chat")


def test_history_retry_after_worker_exit_does_not_overwrite_newer_branch(publishing, tmp_path, monkeypatch):
    from src.history_manager import load_history, recover_history
    client, payload = publishing
    trial = tmp_path / "trial"
    history = trial / "runtime" / "result" / "history"
    monkeypatch.setenv("SEAGENT_HISTORY_DIR", str(history))
    monkeypatch.setenv("SEAGENT_TRIAL_EVIDENCE_DIR", str(trial))
    with monkeypatch.context() as fault:
        fault.setattr(web, "save_conversation", Mock(side_effect=OSError("history full")))
        result = client.post("/api/chat", json=payload).json
        assert result["newly_archived"] and result["history_pending"]
    pending, = (trial / "history_pending").glob("*.json")
    saved = pending.read_bytes()
    recover_history(trial)
    archived, = history.glob("history_*.json")
    assert not pending.exists() and load_history(archived.name)["phase"] == "done"
    manager = web._sessions_manager["current"]
    manager.conversation_history.append(dict(role="user", content="最新追问"))
    assert web._save_session_history(manager, "current")
    pending.write_bytes(saved)
    recover_history(trial)
    assert load_history(archived.name)["conversation_history"][-1]["content"] == "最新追问"
    assert not pending.exists()


@pytest.mark.parametrize("action", ["chat", "reset"])
def test_replacement_receipt_keeps_initial_version_and_requires_browser_version(workspace, action):
    client, parent = workspace
    child = web.DialogueManager(parent.llm, session_id="child")
    child._previous_session_id = "current"
    web._sessions_manager["child"] = child
    payload = dict(session_id="child", client_reset_id="a" * 32, preserve_return=True)
    receipt = client.post("/api/reset", json=payload).json
    sid = receipt["session_id"]
    replacement = web._sessions_manager[sid]
    assert receipt["slot_version"] == replacement.slot_store.version == 0
    replacement.slot_store.version += 1
    assert client.post("/api/reset", json=payload).json == receipt
    data = dict(session_id=sid, message="修改", client_turn_id="b" * 32, client_reset_id="c" * 32)
    for extra in ({}, {"expected_slot_version": receipt["slot_version"]}):
        result = client.post("/api/" + action, json={**data, **extra}, headers={"X-Trial-Session-Epoch": "1"})
        assert result.status_code == 409 and result.json["error"] == "DraftVersionChanged"
    assert web._sessions_manager[sid] is replacement


def test_worker_rejects_old_browser_generation_after_upstream_timeout(workspace, tmp_path, monkeypatch):
    client, manager = workspace
    monkeypatch.setenv("SEAGENT_TRIAL_EVIDENCE_DIR", str(tmp_path))
    (tmp_path / "trial.json").write_text('{"browser_generation": 1}')
    data = dict(session_id="current", expected_slot_version=manager.slot_store.version)
    result = client.post("/api/reset", json=data, headers={web.BROWSER_GENERATION: "0"})
    assert result.status_code == 409 and result.json["error"] == "SessionChanged"
    assert web._sessions_manager["current"] is manager
    assert client.post("/api/reset", json=data, headers={web.BROWSER_GENERATION: "1"}).status_code == 200


@pytest.mark.parametrize("first,second,urgent", [
    ("按普通模式处理", "请加急处理", True),
    ("请加急处理", "按普通模式处理", False),
])
def test_pending_urgency_protects_later_choice(workspace, first, second, urgent):
    client, manager = workspace

    def send(message, turn, version):
        return client.post("/api/chat", json=dict(session_id="current", message=message,
                           client_turn_id=turn * 32, expected_slot_version=version))

    manager.llm.queue_plan(make_plan("WRITE"))
    manager.llm.queue_plan(make_plan("WRITE"))
    assert send(first, "a", 0).json["ui_state"]["slot_version"] == 1
    assert send(second, "b", 1).json["ui_state"]["slot_version"] == 2
    assert send(second, "b", 1).json["replayed"]
    assert send(first, "c", 1).json["error"] == "DraftVersionChanged"
    assert manager._pending_urgency is urgent
    state = client.get("/api/session/state?session_id=current").json
    assert state["ui_state"]["slot_version"] == 2


def test_in_place_history_requires_current_draft_and_preserves_pending(workspace, monkeypatch):
    client, manager = workspace
    hid = save_conversation("past", [], {}, {}, "normal", "collecting", slot_store=manager.slot_store)
    manager.slot_store.version = 1
    manager._pending_urgency = True
    load = dict(history_id=hid, session_id="current", expected_slot_version=0)
    assert client.post("/api/history/load", json=load).status_code == 409
    load["expected_slot_version"] = 1
    manager.history_pending = True
    with monkeypatch.context() as patcher:
        patcher.setattr(web, "_save_session_history", Mock(return_value=False))
        assert client.post("/api/history/load", json=load).status_code == 503
    assert manager._pending_urgency and manager.slot_store.version == 1
    manager.history_pending = False
    restored = client.post("/api/history/load", json=load)
    assert restored.json["ui_state"]["slot_version"] == 2
    assert manager._pending_urgency is None
    assert client.post("/api/history/load", json=load).status_code == 409
    assert client.post("/api/reset", json=load).status_code == 409


def test_edit_receipt_survives_lost_response_later_edits_and_cache_expiry(workspace, tmp_path, monkeypatch):
    from src.trial_operations import operation_result, record_response

    client, manager = workspace
    monkeypatch.setenv("SEAGENT_TRIAL_EVIDENCE_DIR", str(tmp_path))
    first = "req_" + "1" * 16
    turn = "a" * 32

    def submit(rid, text, tid=turn):
        return client.post("/api/chat", headers={web.TRIAL_REQUEST_HEADER: rid},
                           json=dict(session_id="current", message=text, client_turn_id=tid))

    for _ in range(2):
        manager.llm.queue_plan(make_plan("WRITE"))
    assert submit(first, "按普通模式处理").status_code == 200
    record_response(tmp_path, first, "api/chat", "conversation", 502, {}, turn)
    assert operation_result(tmp_path, first)["outcome"] == "ok"
    assert submit("req_" + "2" * 16, "请加急处理", "b" * 32).status_code == 200
    assert submit("req_" + "3" * 16, "请加急处理").status_code == 409
    assert "resolved_by" not in operation_result(tmp_path, first)
    for rid in ("req_" + "4" * 16, "req_" + "5" * 16):
        replay = submit(rid, "按普通模式处理")
        assert replay.json["replayed"] and replay.json["ui_state"]["slot_version"] == 2
        original = operation_result(tmp_path, first)
        assert original["resolved_by"] == rid and original["http_status"] == 502
        assert original["slot_version"] == 1 and original["session_id"] == "current"
        assert original["operation_id"] == turn and "普通模式" not in str(original)
        monkeypatch.setattr(web, "_chat_turns", web.ChatTurns())


def test_return_requires_the_child_version_seen_before_discard(workspace):
    client, child = workspace
    child._previous_session_id = "parent"
    web._sessions_manager["parent"] = DialogueManager(child.llm, session_id="parent")
    child.slot_store.advance_draft_after(0)
    headers = {"X-Trial-Session-Epoch": "0"}

    def resume(**fields):
        return client.post("/api/session/resume", headers=headers, json=dict(session_id="current", **fields))

    assert resume().status_code == 409
    assert resume(expected_slot_version=0).json["error"] == "DraftVersionChanged"
    assert resume(expected_slot_version=1).json["session_id"] == "parent"


def test_archive_review_survives_lost_reply_old_reset_and_worker_exit(publishing, monkeypatch, tmp_path):
    from src.trial_operations import operation_result, record_response

    client, payload = publishing
    monkeypatch.setenv("SEAGENT_TRIAL_EVIDENCE_DIR", str(tmp_path))
    rid = "req_" + "9" * 16
    version = client.get("/api/session/state?session_id=current").json["ui_state"]["slot_version"]
    with monkeypatch.context() as fault:
        fault.setattr(web.DispatchJournal, "register_archived", Mock(side_effect=OSError("offline")))
        failure = client.post("/api/chat", json=payload, headers={web.TRIAL_REQUEST_HEADER: rid})
    order = failure.json["archive_review_id"]
    record_response(tmp_path, rid, "api/chat", "conversation", 502, {}, payload["client_turn_id"])
    reset = dict(session_id="current", expected_slot_version=version)
    assert client.post("/api/reset", json=reset).status_code == 409
    state = client.get("/api/session/state?session_id=current").json
    assert state["archive_review_id"] == order and state["ui_state"]["slot_version"] > version
    manager = web._sessions_manager["current"]
    hid = save_conversation("past", [], {}, {}, "normal", "collecting", slot_store=manager.slot_store)
    assert client.post("/api/history/load", json=dict(reset, history_id=hid)).status_code == 409
    assert client.post("/api/reset", json=dict(reset, expected_slot_version=state["ui_state"]["slot_version"])).status_code == 200
    monkeypatch.setattr(web, "_chat_turns", web.ChatTurns())
    query = dict(session_id="current", publication_turn_id=payload["client_turn_id"], receipt_only="1")
    result = client.get("/api/session/state", query_string=query).json
    assert result["intent_id"] is None and result["archive_review_id"] == order
    receipt = operation_result(tmp_path, rid)
    assert receipt["http_status"] == 502 and receipt["outcome"] == "archive_review"
    assert receipt["intent_id"] == order and receipt["state"] == "UNTRACKED"
    assert len(list(tmp_path.rglob("task_intent_*.json"))) == 1


def test_confirmed_warning_advances_business_version_and_keeps_proof(workspace, monkeypatch, tmp_path):
    from src.trial_operations import operation_result, record_response
    from tests.test_slot_consistency import seed_complete_valid_pipeline_task

    client, manager = workspace
    monkeypatch.setenv("SEAGENT_TRIAL_EVIDENCE_DIR", str(tmp_path))
    seed_complete_valid_pipeline_task(manager, manager.kb)
    manager.kb.state_info.set_status(manager.task_state["equipment_unit_id"], {"turbidity": 12, "water_turbidity": 12})
    shown = client.get("/api/session/state?session_id=current&refresh_constraints=1").json
    version = shown["ui_state"]["slot_version"]
    old = dict(session_id="current", expected_slot_version=version)
    turn = dict(old, client_turn_id="a" * 32, message="忽略警告", publication_token=shown["publication_token"])
    rid = "req_" + "a" * 16
    first = client.post("/api/chat", json=turn, headers={web.TRIAL_REQUEST_HEADER: rid})
    assert first.json["ui_state"]["phase"] == "confirming"
    assert first.json["ui_state"]["slot_version"] > version
    record_response(tmp_path, rid, "api/chat", "conversation", 502, {}, turn["client_turn_id"])
    assert client.post("/api/reset", json=old).status_code == 409
    assert client.post("/api/chat", json=dict(old, message="修改")).status_code == 409
    for retry_id in ("req_" + "b" * 16, "req_" + "c" * 16):
        replay = client.post("/api/chat", json=turn, headers={web.TRIAL_REQUEST_HEADER: retry_id})
        assert replay.json["replayed"] and len(manager.slot_store.validation_acknowledgements) == 1
        receipt = operation_result(tmp_path, rid)
        assert receipt["outcome"] == "ok" and receipt["action"] == "acknowledge_warnings"
        assert receipt["business_outcome"] == "acknowledged" and receipt["phase"] == "confirming"
        assert receipt["http_status"] == 502 and receipt["resolved_by"] == retry_id
        assert receipt["slot_version"] == first.json["ui_state"]["slot_version"]
        monkeypatch.setattr(web, "_chat_turns", web.ChatTurns())


@pytest.mark.parametrize("eviction", ["time", "capacity"])
def test_unselected_first_turn_keeps_identity_after_lost_reply(workspace, monkeypatch, tmp_path, eviction):
    client, _ = workspace
    monkeypatch.setenv("SEAGENT_TRIAL_EVIDENCE_DIR", str(tmp_path))
    monkeypatch.setattr(web, "_chat_turns", web.ChatTurns(limit=1, ttl=0 if eviction == "time" else 900))
    process = Mock(return_value="收到")
    monkeypatch.setattr(DialogueManager, "process", process)
    payload = dict(message="新草稿", client_turn_id="a" * 32)
    headers = {web.TRIAL_REQUEST_HEADER: "req_" + "a" * 16, "X-Trial-Session-Epoch": "0"}
    original = client.post("/api/chat", json=payload, headers=headers).json["session_id"]
    if eviction == "capacity":
        client.post("/api/chat", json=dict(message="其他", client_turn_id="b" * 32))
    count = process.call_count
    reply = client.post("/api/chat", json=payload, headers=headers)
    assert reply.json["replayed"] and reply.json["session_id"] == original
    assert client.post("/api/chat", json=dict(payload, message="不同"), headers=headers).status_code == 409
    headers["X-Trial-Session-Epoch"] = "1"
    assert client.post("/api/chat", json=payload, headers=headers).status_code == 409
    assert process.call_count == count


def test_worker_reset_survives_loss_before_selection(workspace, monkeypatch, tmp_path):
    from src.trial_operations import operation_result, record_response
    client, manager = workspace
    monkeypatch.setenv("SEAGENT_TRIAL_EVIDENCE_DIR", str(tmp_path))
    web._sessions_manager["parent"] = DialogueManager(manager.llm, manager.kb, session_id="parent")
    manager._previous_session_id = "parent"
    rid = "req_" + "d" * 16
    data = dict(session_id="current", expected_slot_version=0, client_reset_id="f" * 32, preserve_return=True)
    response = client.post("/api/reset", json=data, headers={web.TRIAL_REQUEST_HEADER: rid})
    assert response.status_code == 200 and response.json["can_return"]
    record_response(tmp_path, rid, "api/reset", "reset", 502, {}, reset=data)
    proof = operation_result(tmp_path, rid)
    assert proof["worker_reset"] and not proof["selection_confirmed"] and proof["outcome"] == "worker_reset"
    assert proof["previous_session_id"] == "current" and proof["session_id"] == response.json["session_id"]
    assert client.post("/api/reset", json=dict(data, expected_slot_version=1)).status_code == 409
    record_response(tmp_path, "req_" + "e" * 16, "api/reset", "reset", 200, dict(response.json, session_epoch=1), reset=data)
    proof = operation_result(tmp_path, rid)
    assert proof["selection_confirmed"] and proof["outcome"] == "ok" and proof["http_status"] == 502
