"""Admission risk actions use the same words in chat, reviewed voice input and the worksheet."""
from datetime import timedelta
from io import BytesIO
from unittest.mock import Mock

import pytest

from src.temporal.simulated_time import get_current_datetime
from src.web import state
from tests.test_slot_consistency import seed_complete_valid_pipeline_task


@pytest.mark.parametrize(("lang", "command", "source"), [
    ("zh", "确认风险并继续核验", "text"),
    ("zh", "忽略软警告", "voice"),
    ("zh", "确认风险，并继续核验。", "voice"),
    ("en", "Acknowledge risk and continue checks", "text"),
    ("en", "Ignore warning.", "voice"),
    ("en", "Acknowledge risk and continue checks.", "voice"),
])
def test_acknowledgement_through_chat_revalidates_without_publishing(
    lang, command, source, make_dialogue_manager, monkeypatch,
):
    import web_backend

    manager = make_dialogue_manager(session_id="local-risk-action")
    seed_complete_valid_pipeline_task(manager, manager.kb)
    start = get_current_datetime() + timedelta(days=2)
    slots = manager.slot_store.clone_slots()
    slots["start_time"].value = start.isoformat()
    slots["end_time"].value = (start + timedelta(hours=3)).isoformat()
    manager.slot_store.commit_transaction(slots, [])
    manager._rebuild_cache()
    manager.phase = "blocked_soft"
    prior = manager._refresh_validation(purpose="preview")
    manager._blocking_violations = [v for v in prior.violations if v.severity == "soft"]
    assert any(v.constraint_id == "C032" for v in manager._blocking_violations)
    monkeypatch.setitem(state._sessions_manager, manager.session_id, manager)
    monkeypatch.setitem(web_backend.app.config, "SEAGENT_API_TOKENS", [])
    client = web_backend.app.test_client()

    if source == "voice":
        # Submit the actual ASR route's reviewed transcript. Only speech decoding is stubbed.
        language = "English" if lang == "en" else "Chinese"
        asr = Mock()
        asr.transcribe_file.return_value = {
            "text": command, "language_hint": language, "elapsed_ms": 1, "segments": [], "device": "test",
        }
        monkeypatch.setattr(state, "_shared_asr", asr)
        audio = client.post("/api/asr", data={
            "audio": (BytesIO(b"test audio"), "command.wav"), "language": language, "translate_to_chinese": "false",
        })
        assert audio.status_code == 200
        command = audio.json["corrected_text"]
        assert manager.phase == "blocked_soft" and not manager.slot_store.validation_acknowledgements

    before = manager.slot_store.get_task_state().copy()
    result = client.post("/api/chat", json={
        "message": command, "source": source, "lang": lang, "session_id": manager.session_id,
    })
    assert result.status_code == 200
    data = result.get_json()
    assert data["ui_state"]["phase"] == "confirming"
    assert manager.slot_store.validation_result is not prior
    assert any(a.constraint_id == "C032" for a in manager.slot_store.validation_acknowledgements)
    assert manager.slot_store.get_task_state() == before
    assert not data["done"] and data["published_task_intent"] is None and data["ros2_dispatch"] is None
