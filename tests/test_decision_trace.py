"""The private decision record must describe the request that actually ran."""
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from src import draft_journal
from src.trial_evidence import TrialEvidence, capture_trial_draft
from tests.interaction_plan_support import extraction_result, make_plan, slot_candidate
from tests.test_trial_draft_outcomes import FIRST, edit, trial
from tests.test_verified_draft import draft_client


def prepare(trial, plan):
    import web_backend as web
    post, _, evidence = trial
    _, first = post(1, FIRST)
    web._shared_llm.default_plan = plan
    return post, evidence, first.json, web._shared_llm


@pytest.mark.parametrize("plan,operation", [
    (make_plan("READ"), "READ"),
    (make_plan("CONTROL", emergency_action="stop"), "CONTROL"),
    (make_plan("CLARIFY", clarification_reason="PRIVATE_NOISE"), "CLARIFY"),
    ({"operation": "PRIVATE_NOISE"}, "invalid"),
    (dict(make_plan("WRITE"), request_scope="mixed", write_segments=[1]), "WRITE"),
])
@pytest.mark.parametrize("text,keys", [
    ("水深改为210米", ["water_depth"]),
    ("管缆类型为电力电缆", ["cable_type"]),
    ("设备编号OBSROV-75-001", ["equipment_unit_id"]),
    ("设置起始点(17.6,111)，结束点(17.7,111.1)", ["end_point", "start_point"]),
    ("开始时间2030-10-10T10:00:00，结束时间2030-10-10T12:00:00", ["end_time", "start_time"]),
    ("设备编号OBSROV-75-001，携带工具为多波束声呐系统", ["equipment_unit_id", "payload"]),
])
def test_original_route_and_committed_fields(trial, plan, operation, text, keys, draft_client):
    post, evidence, first, _ = prepare(trial, plan)
    data = dict(edit(first), message=text)
    rid, response = post(2, data)
    assert response.status_code == 200
    detail = evidence.get(rid)["decision"]
    assert detail["request_id"] == rid and detail["planner"] == operation
    assert detail["effective"] == "WRITE" and detail["reason"] == "explicit_parameters"
    assert detail["requested"] == keys and set(keys) <= set(detail["changed"])
    assert (detail["before"], detail["after"], detail["checkpoint"]) == (1, 2, "saved")
    assert detail["outcome"] == response.json["turn_result"]["outcome"]
    encoded = json.dumps(detail, ensure_ascii=False)
    assert all(x not in encoded for x in ("OBSROV", "210", "2030-", "PRIVATE_NOISE", "17.6", "电力电缆"))
    restored = draft_client.get("/api/session/state", query_string=dict(session_id=first["session_id"],
                                                                         turn_request_id=rid)).json
    for document in [response.json, restored, evidence.get(rid)["result"]]:
        assert "explicit_parameters" not in json.dumps(document)
    retry_id, retry = post(3, data)
    assert retry.json["replayed"] and retry.json["turn_result"]["request_id"] == rid
    assert not evidence.get(retry_id).get("decision")
    assert evidence.get(rid)["decision"] == detail


@pytest.mark.parametrize("text,reason", [
    ("管缆类型改为电力电缆，先别改", "hold"),
    ("设备编号OBSROV-75-001，先别改", "device_reference"),
    ("设备编号OBSROV-75-001，机号LROV-150-001", "device_conflict"),
    ("设备编号OBSROV-75-999", "device_invalid"),
    ("设置起始点(99,111)，结束点(17.7,111.1)", "coordinate_invalid"),
    ("设备编号OBSROV-75-001，携带工具为不存在的工具", "payload_invalid"),
])
def test_early_stop_preserves_reason_even_without_receipt(trial, text, reason):
    post, evidence, first, _ = prepare(trial, make_plan("WRITE"))
    rid, response = post(2, dict(edit(first), message=text))
    trace = evidence.get(rid)["decision"]
    assert response.json["ui_state"]["slot_version"] == trace["before"] == trace["after"]
    assert trace["reason"] == reason and trace["effective"] == "HOLD"
    assert not trace["changed"]


def test_disagreement_is_not_a_committed_field(trial):
    post, evidence, first, llm = prepare(trial, make_plan("READ"))
    llm.default_extraction = extraction_result(slot_candidate("water_depth", 999))
    rid, response = post(2, edit(first))
    detail = evidence.get(rid)["decision"]
    assert detail["review"] == ["water_depth"] and not detail["changed"]
    assert response.json["collected"]["water_depth"] == 300
    assert "999" not in json.dumps(detail)


def test_timeout_does_not_log_exception_text(trial, caplog):
    post, evidence, first, llm = prepare(trial, make_plan("WRITE"))
    def fail(*args, **kw):
        raise TimeoutError("PRIVATE_NOISE")
    llm.classify_interaction = fail
    rid, response = post(2, edit(first))
    assert response.json["collected"]["water_depth"] == 260
    detail = evidence.get(rid)["decision"]
    assert detail["planner"] == "timeout" and detail["effective"] == "WRITE"
    assert "PRIVATE_NOISE" not in caplog.text + json.dumps(detail)


def test_rollback_overrides_in_memory_commit(trial, monkeypatch):
    post, evidence, first, _ = prepare(trial, make_plan("READ"))
    def fail(*args):
        raise draft_journal.StorageFailure("not written")
    monkeypatch.setattr(draft_journal, "persist", fail)
    rid, response = post(2, edit(first))
    record = evidence.get(rid)
    trace = record["decision"]
    assert response.status_code == 503 and record["draft_before"] == record["draft_after"]
    assert trace["checkpoint"] == trace["outcome"] == "rolled_back"
    assert trace["before"] == trace["after"] and not trace["changed"]


def test_pending_trace_recovers_and_does_not_change_reply(trial, monkeypatch, tmp_path):
    post, evidence, first, _ = prepare(trial, make_plan("READ"))
    save = TrialEvidence._update
    def offline(db, rid, values):
        if "decision" in values:
            raise sqlite3.OperationalError("temporary")
        return save(db, rid, values)
    with monkeypatch.context() as patch:
        patch.setattr(TrialEvidence, "_update", staticmethod(offline))
        rid, response = post(2, edit(first))
    path = tmp_path / "turns_pending" / rid / "decision.json"
    assert path.is_file() and response.json["collected"]["water_depth"] == 260
    prior = evidence.get(rid)["decision"]
    evidence.recover()
    assert not path.exists() and TrialEvidence(tmp_path).get(rid)["decision"] == prior


def test_provenance_distinguishes_filtered_candidates(trial):
    post, evidence, first, llm = prepare(trial, make_plan("READ"))
    llm.default_extraction = extraction_result(slot_candidate("equipment_unit_id", "LROV-150-001"),
                                               slot_candidate("PRIVATE_NOISE", "PRIVATE_NOISE"))
    rid, _ = post(2, edit(first))
    trace = evidence.get(rid)["decision"]
    assert trace["candidates"] == ["equipment_unit_id"]
    assert trace["verified"] == trace["changed"] == ["water_depth"]
    assert "PRIVATE_NOISE" not in json.dumps(trace)


def test_unavailable_diagnostics_do_not_undo_receipt(trial, monkeypatch, caplog):
    post, evidence, first, _ = prepare(trial, make_plan("READ"))
    original = TrialEvidence._write_patch
    def fail(self, rid, chunk, values):
        if "decision" in values:
            raise OSError("PRIVATE_NOISE")
        return original(self, rid, chunk, values)
    monkeypatch.setattr(TrialEvidence, "_write_patch", fail)
    rid, response = post(2, edit(first))
    assert response.status_code == 200 and response.json["turn_result"]["committed"]["water_depth"] == 260
    assert evidence.get(rid)["draft_after"]["state"]["water_depth"] == 260
    assert rid in caplog.text and "PRIVATE_NOISE" not in caplog.text


def test_old_round_read_and_first_new_write(tmp_path):
    evidence = TrialEvidence(tmp_path)
    rid = "req_" + "f" * 16
    with sqlite3.connect(evidence.path) as db:
        db.execute("""CREATE TABLE turns (request_id TEXT PRIMARY KEY, kind TEXT, received_at TEXT,
                    submission TEXT, audio BLOB, finished_at TEXT, status INTEGER, result TEXT,
                    draft_before TEXT, draft_after TEXT)""")
    evidence.begin(rid, "chat", {"message": "旧记录"})
    assert not evidence.get(rid).get("decision")
    evidence._write_patch(rid, "decision.json", {"decision": json.dumps({"request_id": rid})})
    assert evidence.get(rid)["decision"]["request_id"] == rid
    with sqlite3.connect(evidence.path) as db:
        db.execute("UPDATE turns SET decision='{'")
    record = evidence.get(rid)
    assert not record.get("decision") and record["submission"]["message"] == "旧记录"


def test_simultaneous_turns_and_failed_turn_do_not_share_context(tmp_path):
    from threading import Barrier
    from types import SimpleNamespace
    from src import decision_trace

    evidence = TrialEvidence(tmp_path)
    barrier = Barrier(2)
    def worker(n):
        rid = f"req_{n:016x}"
        mgr = SimpleNamespace(task_state={}, phase="collecting", mode="normal", _last_built_json={},
                              slot_store=SimpleNamespace(version=n))
        evidence.begin(rid, "chat", {})
        with capture_trial_draft(tmp_path, rid, mgr, str(n)):
            decision_trace.planner("READ" if n == 1 else "WRITE")
            barrier.wait(timeout=5)
            if n == 2:
                raise RuntimeError("PRIVATE_NOISE")
    with ThreadPoolExecutor(2) as pool:
        good, bad = [pool.submit(worker, n) for n in (1, 2)]
        good.result()
        with pytest.raises(RuntimeError):
            bad.result()
    first, second = [evidence.get(f"req_{n:016x}")["decision"] for n in (1, 2)]
    assert first["planner"] == "READ" and first["before"] == 1
    assert second["planner"] == "WRITE" and second["outcome"] == "failed"
    assert second["after"] is None and "PRIVATE_NOISE" not in json.dumps(second)


@pytest.mark.parametrize("message,reason", [
    ("水深300米，先别改", "hold"),
    ("当前有哪些工具", "tools_read"),
    ("推荐一台机器人", "device_recommendation"),
    ("同事说“把水深改为220米”", "outside_draft"),
])
def test_pre_router_guards_are_visible(trial, message, reason):
    post, evidence, first, _ = prepare(trial, make_plan("WRITE"))
    rid, _ = post(2, dict(edit(first), message=message))
    detail = evidence.get(rid)["decision"]
    assert detail["reason"] == reason and detail["effective"] == "HOLD"
    assert not detail["changed"]


def test_malformed_input_never_logs_raw_route_or_credentials(trial, caplog):
    post, evidence, first, _ = prepare(trial, {"operation": "PRIVATE_NOISE"})
    rid, response = post(2, edit(first))
    assert response.status_code == 200
    assert "PRIVATE_NOISE" not in caplog.text + json.dumps(evidence.get(rid)["decision"])


def test_repeated_value_is_not_another_changed_field(trial):
    post, evidence, first, _ = prepare(trial, make_plan("READ"))
    rid, _ = post(2, dict(edit(first), message="水深300米"))
    trace = evidence.get(rid)["decision"]
    assert not trace["changed"] and trace["unchanged"] == ["water_depth"]
