"""Verified draft turns. All LLM replies in these tests are untrusted."""
import json

import pytest

from src.dialogue_manager import DialogueManager
from src.extractor import ParameterExtractor
from src.knowledge_retriever import KnowledgeBase
from tests.interaction_plan_support import ScriptedLLM, empty_extraction, extraction_result, make_plan, slot_candidate


def model(*outputs):
    return ScriptedLLM(default_plan=make_plan("WRITE"), extractions=list(outputs),
                       default_extraction=dict(empty_extraction(), time_relation={}),
                       default_reply="成功保存了999米，设备已就位，一切均已完成。")


def mission():
    return slot_candidate("task_type", "管缆巡检", raw_key="作业类型", raw_value="管缆巡检")


@pytest.mark.parametrize("response", [
    mission(), [mission()], {"slot_candidates": mission()}, {"task_type": "管缆巡检"},
    extraction_result(mission()), empty_extraction(),
])
def test_first_turn_from_protocol_variants(response):
    llm = model(response)
    dm = DialogueManager(llm, KnowledgeBase())
    reply = dm.process("创建管缆巡检，水深 300 米", request_id="req_000000000001")
    assert "999" not in reply and "300" in reply
    assert not llm.chat_calls
    assert dm.last_turn_result["committed"]["water_depth"] == 300
    assert dm.last_turn_result["request_id"] == "req_000000000001"
    assert dm.last_turn_result["version_after"] == dm.slot_store.version
    assert dm.last_turn_result["version_before"] < dm.slot_store.version
    assert dm.slot_store.get_task_state()["water_depth"] == 300
    assert dm._last_built_json["water_depth"] == 300
    assert dm.conversation_history[-1]["content"] == reply


@pytest.mark.parametrize("response", [mission(), [mission()], {"slot_candidates": mission()}])
def test_single_candidate_is_not_a_flat_field_map(response):
    result = ParameterExtractor(model(response)).extract_updates(
        "管缆巡检", {}, None, task_type_map={"管缆巡检": "pipeline_inspection"})
    assert result["slot_candidates"][0]["normalized_value"] == "管缆巡检"


def test_receipt_distinguishes_unchanged_and_changed():
    dm = DialogueManager(model(extraction_result(mission())), KnowledgeBase())
    dm.process("创建管缆巡检，水深300米")
    reply = dm.process("把水深改为260米")
    assert "300" in reply and "260" in reply
    prior = json.dumps(dm.last_turn_result)
    reply = dm.process("水深260米")
    assert "未变化" in reply and "已记录" not in reply
    assert dm.last_turn_result["unchanged"] == {"water_depth": 260}
    assert json.loads(prior)["committed"]["water_depth"] == 260


def test_no_candidate_cannot_make_untrusted_claims():
    dm = DialogueManager(model(), KnowledgeBase())
    reply = dm.process("请录入刚才那些内容")
    assert "999" not in reply and "未写入" in reply
    assert not dm.last_turn_result["committed"]


def test_pending_depth_is_local_to_task_clarification_and_survives_reload():
    llm = model(empty_extraction(), extraction_result(mission()))
    dm = DialogueManager(llm, KnowledgeBase())
    reply = dm.process("安排一个巡检任务，水深300米")
    assert "尚未写入" in reply and not dm.last_turn_result["committed"]
    assert dm.last_turn_result["pending"] == {"water_depth": "300米"}
    restored = DialogueManager(llm, dm.kb)
    restored.load_snapshot(json.loads(json.dumps(dm.export_snapshot())))
    restored.process("管缆巡检")
    assert restored.slot_store.get_task_state()["water_depth"] == 300
    assert not restored.pending_fields


def test_new_draft_does_not_inherit_unconfirmed_depth():
    dm = DialogueManager(model(empty_extraction(), extraction_result(mission())), KnowledgeBase())
    dm.process("安排一个巡检任务，水深300米")
    dm.process("创建管缆巡检")
    assert "water_depth" not in dm.slot_store.get_task_state()
    assert not dm.pending_fields


@pytest.fixture
def draft_client(monkeypatch, tmp_path):
    import web_backend as web
    from src.chat_turns import ChatTurns
    monkeypatch.setenv("SEAGENT_DRAFT_DB", str(tmp_path / "draft.sqlite3"))
    monkeypatch.setenv("SEAGENT_RESULT_DIR", str(tmp_path / "result"))
    monkeypatch.setattr(web, "_shared_llm", model(extraction_result(mission())))
    monkeypatch.setattr(web, "_shared_kb", KnowledgeBase())
    monkeypatch.setattr(web, "_chat_turns", ChatTurns())
    for key in ("_sessions_manager", "_sessions", "_reset_receipts"):
        monkeypatch.setattr(web, key, type(getattr(web, key))())
    return web.app.test_client()


def create(client):
    data = dict(message="创建管缆巡检，水深300米", client_turn_id="a" * 32)
    response = client.post("/api/chat", json=data)
    assert response.status_code == 200, response.json
    assert response.json["turn_result"]["committed"]["water_depth"] == 300
    return data, response.json


def test_restart_replay_and_reset(draft_client, monkeypatch):
    import web_backend as web
    from src.chat_turns import ChatTurns
    client = draft_client
    data, first = create(client)
    sid = first["session_id"]
    version = first["ui_state"]["slot_version"]
    edit = dict(session_id=sid, message="水深260米", client_turn_id="b" * 32, expected_slot_version=version)
    updated = client.post("/api/chat", json=edit).json
    assert updated["turn_result"]["previous"]["water_depth"] == 300
    assert client.post("/api/chat", json=dict(edit, client_turn_id="c"*32)).status_code == 409
    monkeypatch.setattr(web, "_chat_turns", ChatTurns())
    web._sessions_manager.clear()
    original = client.post("/api/chat", json=data).json
    assert original["replayed"] and original["collected"]["water_depth"] == 260
    assert original["turn_result"] == first["turn_result"]
    assert client.post("/api/chat", json=edit).json["turn_result"] == updated["turn_result"]
    assert client.post("/api/chat", json=dict(edit, message="水深280米")).status_code == 409
    query = dict(session_id=sid, turn_request_id=first["request_id"])
    assert client.get("/api/session/state", query_string=query).json["turn_result"] == first["turn_result"]
    assert client.get("/api/session/state", query_string=dict(query, session_id="foreign")).status_code == 404
    assert client.post("/api/reset", json=dict(session_id=sid, client_reset_id="d"*32)).status_code == 200
    web._sessions_manager.clear()
    web._reset_receipts.clear()
    assert not client.get("/api/session/state", query_string={"session_id": sid}).json["exists"]
    assert client.post("/api/chat", json=data).status_code == 409
    assert client.get("/api/session/state", query_string=query).status_code == 404


def test_failed_persist_never_leaks_success(draft_client, monkeypatch):
    from src import draft_journal
    client = draft_client
    _, first = create(client)
    sid = first["session_id"]
    data = dict(message="把水深改为260米", session_id=sid, client_turn_id="f"*32,
                expected_slot_version=first["ui_state"]["slot_version"])
    with monkeypatch.context() as m:
        def fail(*args):
            raise draft_journal.StorageFailure("disk unavailable")
        m.setattr(draft_journal, "persist", fail)
        failed = client.post("/api/chat", json=data)
        assert failed.status_code == 503 and "reply" not in failed.json
    restored = client.get("/api/session/state", query_string={"session_id": sid}).json
    assert restored["collected"]["water_depth"] == 300
    retried = client.post("/api/chat", json=data)
    assert retried.status_code == 200, (retried.json, data, restored["ui_state"]["slot_version"])
    assert retried.json["collected"]["water_depth"] == 260


def test_dropped_explicit_time_not_silently_lost():
    dm = DialogueManager(model(mission()), KnowledgeBase())
    from datetime import datetime
    from src.simulated_time import evaluate_at
    with evaluate_at(datetime.fromisoformat("2026-12-18T08:00:00+08:00")):
        reply = dm.process("创建管缆巡检，水深300米，开始时间明天上午九点")
    assert dm.last_turn_result["committed"]["water_depth"] == 300
    assert dm.last_turn_result["committed"]["start_time"] == "2026-12-19T09:00:00"
    assert "开始时间" in reply and "请核对开始时间" not in reply


@pytest.mark.parametrize("value", [0, -5])
def test_invalid_depth_must_not_be_confirmed(value):
    dm = DialogueManager(model(mission()), KnowledgeBase())
    dm.process("创建管缆巡检，水深300米")
    dm.llm.queue_extraction(dict(extraction_result(slot_candidate("water_depth", value)), time_relation={}))
    reply = dm.process(f"把水深改为{value}米")
    assert "water_depth" not in dm.last_turn_result["committed"]
    assert "已记录" not in reply and "大于 0" in reply
    assert dm.slot_store.slots["water_depth"].value == 300


@pytest.mark.parametrize("proposed", [79, 79.0, "79", "79米"])
def test_conflicting_depth_requires_confirmation_for_any_model_number_format(proposed):
    proposal = slot_candidate("water_depth", proposed, raw_key="水深", raw_value="72米")
    llm = model(extraction_result(mission()), dict(extraction_result(proposal), time_relation={}))
    dm = DialogueManager(llm, KnowledgeBase())
    reply = dm.process("创建管缆巡检，水深 72 米")
    assert dm.slot_store.get_task_state().get("water_depth") is None
    assert "water_depth" not in dm.last_turn_result["committed"]
    assert "重新确认水深" in reply and "79" not in reply


@pytest.mark.parametrize("question", [
    "水深300米，先别改", "不用把水深改为260米", "水深300米到400米",
    "水深两三百米", "水深300米，可以吗？", "如果水深是300米会怎么样？",
])
def test_read_only_depth_never_implies_a_write_or_equipment_choice(question):
    llm = model(extraction_result(mission()))
    dm = DialogueManager(llm, KnowledgeBase())
    dm.process("创建管缆巡检，水深200米")
    version = dm.slot_store.version
    reply = dm.process(question)
    assert dm.slot_store.version == version
    assert dm.slot_store.get_task_state()["water_depth"] == 200
    assert "200" in reply and "未修改" in reply
    assert not any(x in reply for x in ("已记录", "已保存", "999", "已选设备"))
    assert dm.conversation_history[-1]["content"] == reply


def test_read_filter_suppresses_free_form_confirmations():
    from src.dialogue_manager import _without_draft_mutation_claims
    for claim in ("好的，已记录您提到的水深 300 米。", "已为您保存水深。", "已记下新水深。"):
        assert _without_draft_mutation_claims(claim+"水深未修改。") == "水深未修改。"


def test_managed_clients_must_observe_latest_version_before_writing(draft_client):
    _, first = create(draft_client)
    sid = first["session_id"]
    version = first["ui_state"]["slot_version"]
    headers = {"X-Trial-Session-Epoch": "0"}

    def submit(**fields):
        return draft_client.post("/api/chat", headers=headers, json=dict(session_id=sid, **fields))

    edit = dict(message="水深260米", client_turn_id="b"*32, expected_slot_version=version)
    saved = submit(**edit)
    assert saved.status_code == 200
    for key, old in [("c", {}), ("d", {"expected_slot_version": version})]:
        rejected = submit(message="水深420米", client_turn_id=key*32, **old)
        assert rejected.status_code == 409 and rejected.json["error"] == "DraftVersionChanged"
    replay = submit(**edit)
    assert replay.json["replayed"] and replay.json["turn_result"] == saved.json["turn_result"]
    state = draft_client.get("/api/session/state", query_string={"session_id": sid}).json
    assert state["ui_state"]["slot_version"] == version + 1
    assert state["collected"]["water_depth"] == 260 and len(state["history"]) == 4
