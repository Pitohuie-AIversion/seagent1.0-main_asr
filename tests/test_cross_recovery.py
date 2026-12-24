"""Verify replay, persistence and operator evidence against the same original turn."""
import pytest

from regression.seagent1.recovery_cases import cases, FAULTS, ROLLBACK, START, NEWER, verify
from regression.seagent1.recovery_faults import cold, install
from src.trial_operations import operation_result
from tests.interaction_plan_support import slot_candidate, extraction_result
from tests.test_verified_draft import draft_client
from tests.test_trial_draft_outcomes import trial


@pytest.mark.parametrize("row", cases(), ids=lambda r: r["id"])
def test_recovery(row, trial, draft_client, tmp_path):
    import web_backend as web
    post, usage, evidence = trial
    _, first = post(1, dict(message=START, client_turn_id="a"*32))
    initial = first.json
    sid = initial["session_id"]
    mode = row["mode"]
    data = dict(session_id=sid, expected_slot_version=initial["ui_state"]["slot_version"],
                message=row["text"], client_turn_id="b"*32)
    if row["depth"] != 260:
        web._shared_llm.default_extraction = extraction_result(slot_candidate(
            "water_depth", row["depth"], raw_value=f"{row['depth']}米"))

    def state(**kw):
        return draft_client.get("/api/session/state", query_string=dict(session_id=sid, **kw))

    injected = []
    def inject(name):
        if name == mode:
            injected.append(name)
            return True

    hooks = install(web, inject) if mode in FAULTS else []
    try:
        rid, result = post(2, data, lost=mode == "lost")
    finally:
        for owner, name, original in hooks:
            setattr(owner, name, original)
    if mode in FAULTS:
        assert injected
    if mode in ROLLBACK:
        assert result.status_code == 503 and not result.json.get("reply")
        assert state().json["collected"] == initial["collected"]
        assert state(turn_request_id=rid).status_code == 404
        event = evidence.get(rid)
        assert event["draft_before"] == event["draft_after"]
        assert event["decision"]["checkpoint"] == "rolled_back"
        rid, result = post(3, data)
    assert result.status_code == 200, result.json
    body = result.json
    verify(row, body, initial)
    original = body["turn_result"]
    event = evidence.get(rid)
    assert event["draft_after"]["state"]["water_depth"] == row["depth"]
    proof = operation_result(tmp_path, rid)
    if row["depth"] != 260:
        assert proof["business_outcome"] == "committed" and proof["slot_version"] == original["version_after"]
        if mode == "lost":
            assert proof["http_status"] == 502 and usage.summary()["recovered_edits"] == 1
    else:
        assert proof.get("business_outcome") != "committed"
    assert state(turn_request_id=rid).json["turn_result"] == original
    if mode in ("later", "stale"):
        web._shared_llm.default_extraction = extraction_result(slot_candidate("water_depth", 350))
        _, newer = post(4, dict(data, message=NEWER, client_turn_id="c"*32,
                                 expected_slot_version=original["version_after"]))
        assert newer.json["collected"]["water_depth"] == 350
    if mode == "reset":
        assert draft_client.post("/api/reset", json=dict(session_id=sid, client_reset_id="d"*32)).status_code == 200
        cold(web, sid)
        assert state(turn_request_id=rid).status_code == 404
        assert post(5, data)[1].status_code == 409
        return
    before = state().json
    cold(web, sid)
    if mode == "conflict":
        assert post(5, dict(data, message=NEWER))[1].status_code == 409
    if mode == "stale":
        assert post(5, dict(data, client_turn_id="e"*32))[1].status_code == 409
    if mode == "lookup":
        assert draft_client.get("/api/session/state", query_string=dict(session_id="other", turn_request_id=rid)).status_code == 404
    for index in range(3 if mode == "repeat" else 1):
        _, replay = post(6+index, data)
        assert replay.json["replayed"] and replay.json["turn_result"] == original
        assert replay.json["collected"] == before["collected"]
        assert replay.json["history"] == before["history"]
    assert state().json["history"] == before["history"]


@pytest.mark.parametrize("committed", [False, True], ids=["CR097", "CR098"])
def test_cannot_verify_ambiguous_commit(trial, draft_client, tmp_path, monkeypatch, committed):
    from src import draft_journal
    from tests.test_trial_draft_outcomes import FIRST, edit
    post, _, evidence = trial
    _, first = post(1, FIRST)
    data = edit(first.json)
    original = draft_journal.persist

    def offline():
        raise draft_journal.StorageFailure("temporarily unavailable")

    with monkeypatch.context() as patch:
        def interrupted(*args):
            if committed:
                original(*args)
            patch.setattr(draft_journal, "database", offline)
            raise draft_journal.StorageFailure("ack lost")

        patch.setattr(draft_journal, "persist", interrupted)
        rid, failed = post(2, data)
    assert failed.status_code == 503 and failed.json["request_id"] == rid
    record = evidence.get(rid)
    assert record["draft_after"] is None
    assert record["decision"]["checkpoint"] == "unverified"
    proof = operation_result(tmp_path, rid)
    assert proof.get("business_outcome") == ("committed" if committed else None)
    restored = draft_client.get("/api/session/state", query_string={"session_id": data["session_id"]})
    assert restored.json["collected"]["water_depth"] == (260 if committed else 300)
    _, retry = post(3, data)
    assert bool(retry.json.get("replayed")) == committed
    assert retry.json["collected"]["water_depth"] == 260
    assert retry.json["ui_state"]["slot_version"] == first.json["ui_state"]["slot_version"] + 1
    receipt = retry.json["turn_result"]
    assert (receipt["request_id"] == rid) is committed
    state = draft_client.get("/api/session/state", query_string={"session_id": data["session_id"]})
    _, replay = post(4, data)
    assert replay.json["replayed"] and replay.json["turn_result"] == receipt
    assert replay.json["history"] == state.json["history"]
    assert replay.json["ui_state"]["slot_version"] == receipt["version_after"]
