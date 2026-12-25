from uuid import uuid4

from src.knowledge_retriever import KnowledgeBase
from src.ui_state_builder import build_frontend_ui_state
from tests.test_robot_candidate_grounding import ORIGINAL, REGISTERED
from tests.test_trial_intent_decisions import manager


def test_one_candidate_waits_for_click_and_is_rechecked(monkeypatch, tmp_path):
    import web_backend

    sid = uuid4().hex
    monkeypatch.setenv("SEAGENT_DRAFT_DB", str(tmp_path / "draft.db"))
    seed = manager(KnowledgeBase())
    dm = web_backend.DialogueManager(seed.llm, seed.kb, session_id=sid)
    monkeypatch.setitem(web_backend._sessions_manager, sid, dm)
    client = web_backend.app.test_client()
    dm.process("创建采油树控制面板插入")
    dm.process(ORIGINAL)
    ui = build_frontend_ui_state(dm)
    cards = ui["robot_candidates"]
    assert not dm.task_state.get("equipment_unit_id")
    assert cards["expanded"] and [r["unit_id"] for r in cards["items"]] == [REGISTERED]
    payload = dict(session_id=sid, source="unit_card", message=REGISTERED,
                   unit_card_draft_id=cards["draft_id"], expected_slot_version=ui["slot_version"],
                   client_turn_id=uuid4().hex)
    before = dm.task_state.copy()
    with monkeypatch.context() as patch:
        patch.setitem(dm.kb.robot_fleet, "fleet_units", [])
        result = client.post("/api/chat", json=payload).get_json()
        assert "重新选择" in result["reply"] and result["ui_state"]["robot_candidates"]["items"] == []
        assert dm.task_state == before and result["ui_state"]["slot_version"] == ui["slot_version"]
    for bad in (dict(expected_slot_version=ui["slot_version"] - 1), dict(unit_card_draft_id=uuid4().hex)):
        assert client.post("/api/chat", json=dict(payload, client_turn_id=uuid4().hex, **bad)).status_code == 409
    for key in ("expected_slot_version", "unit_card_draft_id", "client_turn_id"):
        incomplete = dict(payload, client_turn_id=uuid4().hex)
        del incomplete[key]
        assert client.post("/api/chat", json=incomplete).status_code == 409
    payload["client_turn_id"] = uuid4().hex
    result = client.post("/api/chat", json=payload).get_json()
    assert result["collected"]["equipment_unit_id"] == REGISTERED
    version = dm.slot_store.version
    replay = client.post("/api/chat", json=payload)
    assert replay.status_code == 200 and dm.slot_store.version == version
    assert not dm.final_result and not dm.turn_control_request


def test_directory_refresh_restored_menu_and_changed_capability(monkeypatch):
    dm = manager(KnowledgeBase())
    dm.process("创建管缆巡检，水深300米，机号待定")
    assert not build_frontend_ui_state(dm)["robot_candidates"]["expanded"]
    dm._switch_dialogue_mode("knowledge_qa", source="test")
    version = dm.slot_store.version
    reply = dm.process(ORIGINAL)
    assert dm.slot_store.version == version and build_frontend_ui_state(dm)["robot_candidates"]["expanded"]
    restored = manager(dm.kb)
    restored.load_snapshot(dm.export_snapshot(), resume_draft=True)
    cards = build_frontend_ui_state(restored)["robot_candidates"]
    rows = cards["items"]
    with monkeypatch.context() as patch:
        patch.setattr(restored.kb.state_info, "check_runtime_availability",
                      lambda *args, **kwargs: {"available": False, "reason_code": "stale"})
        assert build_frontend_ui_state(restored)["robot_candidates"]["items"] == rows
    assert len(rows) > 3 and all(f'{i}. {row["unit_id"]}' in reply for i, row in enumerate(rows, 1))
    assert all(row["model"] and row["required_capabilities"] == ["inspection"] for row in rows)
    unit = "LROV-150-001"
    family_name = next(row["family"] for row in rows if row["unit_id"] == unit)
    family = next(f for f in dm.kb.robot_fleet["robot_families"].values() if f["full_name"] == family_name)
    with monkeypatch.context() as patch:
        patch.setitem(family, "capabilities", [])
        reply = restored.process(unit, unit_card=True)
        assert "重新选择" in reply and unit not in reply
        assert not restored.task_state.get("equipment_unit_id")
        assert all(r["unit_id"] != unit for r in build_frontend_ui_state(restored)["robot_candidates"]["items"])

    def unavailable(*args):
        raise OSError("isolated test")

    monkeypatch.setattr(dm.kb, "get_feasible_robot_selection_domain", unavailable)
    reply = restored.process(unit, unit_card=True)
    assert "重试" in reply
    assert build_frontend_ui_state(restored)["robot_candidates"]["status"] == "unavailable"
    restored.phase = "done"
    assert "robot_candidates" not in build_frontend_ui_state(restored)
