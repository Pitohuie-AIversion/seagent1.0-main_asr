import json

from src.trial_evidence import TrialEvidence
from tests.test_single_trial import admin_headers, open_round, trial_setup, url


def test_decision_details_require_admin_and_replay_points_to_original(trial_setup):
    rounds, app, _ = trial_setup
    admin, visitor = app.test_client(), app.test_client()
    headers = admin_headers(admin)
    tid = open_round(admin, headers)["trial"]["id"]
    path = f"/manage/turns/{tid}/"
    store = TrialEvidence(rounds.root / tid)
    rid, other = ["req_" + ch * 16 for ch in "ab"]
    store.begin(rid, "chat", {})
    trace = dict(request_id=rid, planner="READ", effective="WRITE", reason="explicit_parameters",
                 before=1, after=2, outcome="committed", checkpoint="saved", changed=["water_depth"])
    store._write_patch(rid, "decision.json", {"decision": json.dumps(trace)})
    store.begin(other, "chat", {})
    store.finish(other, 200, dict(replayed=True, turn_result=dict(request_id=rid)))
    assert url(visitor, path + rid).status_code in (401, 403)
    body = url(admin, path + rid, headers=headers).get_data(as_text=True)
    assert "参数决策" in body and "明确参数指令" in body and "READ" in body and "WRITE" in body
    replay = url(admin, path + other, headers=headers).get_data(as_text=True)
    assert path + rid in replay and "原请求" in replay


def test_bad_record_does_not_disclose_other_turn(trial_setup):
    rounds, app, _ = trial_setup
    admin = app.test_client()
    headers = admin_headers(admin)
    tid = open_round(admin, headers)["trial"]["id"]
    store = TrialEvidence(rounds.root / tid)
    rid = "req_" + "f" * 16
    store.begin(rid, "chat", {})
    store._write_patch(rid, "decision.json", {"decision": json.dumps(dict(request_id="other", reason="PRIVATE_NOISE"))})
    page = url(admin, f"/manage/turns/{tid}/{rid}", headers=headers)
    assert page.status_code == 200 and "PRIVATE_NOISE" not in page.get_data(as_text=True)
