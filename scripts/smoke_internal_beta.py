"""Exercise real Qwen, optional real ASR and the loopback ROS simulator in an isolated beta runtime."""

import argparse
from datetime import timedelta
import json
import os
from pathlib import Path
import secrets
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from internal_beta import create_runtime, isolated_runtime, simulator_observer
from src.trial_evidence import TRIAL_REQUEST_HEADER
from src.trial_metrics import TrialMetrics


def wait_until(check, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = check()
        if result:
            return result
        time.sleep(0.2)
    raise RuntimeError(f"Timed out waiting for {check.__name__}")


def run_smoke(run, verify_usage=False, *, text_only=False):
    web = run.web_backend
    bridge = web.get_mcp_bridge()
    sample = simulator_observer(bridge, web._shared_kb.state_info, sample_lock=web.app.config["BETA_SAMPLE_LOCK"])
    client = web.app.test_client()
    client.environ_base["HTTP_X_DISPATCH_RECOVERY_TOKEN"] = os.environ["SEAGENT_DISPATCH_RECOVERY_TOKEN"]
    client.environ_base["HTTP_X_ROS_OPERATOR_TOKEN"] = os.environ["SEAGENT_ROS_OPERATOR_TOKEN"]
    evidence = {}
    clock = run.get_simulated_time()

    def expect(response, code=200):
        if response.status_code != code:
            raise RuntimeError(f"Expected HTTP {code}, got {response.status_code}: {response.get_json()}")
        return response.get_json()

    def chat(message, sid=None, language="zh", publication_token=None):
        start = time.perf_counter()
        headers = {TRIAL_REQUEST_HEADER: "req_" + secrets.token_hex(8)} if verify_usage else {}
        response = client.post("/api/chat", headers=headers,
                               json={"message": message, "session_id": sid, "language": language,
                                     "publication_token": publication_token})
        data = expect(response)
        evidence.setdefault("chat_ms", []).append(round((time.perf_counter() - start) * 1000, 2))
        return data

    def status(intent):
        return expect(client.get("/api/mcp/dispatch", query_string={"intent_id": intent}))

    def receipt(intent):
        result = status(intent)
        return result if result["dispatch_state"] == "CONFIRMED" else None

    def frames():
        return [f for f in run._mock_rosbridge_srv.get_received_publishes() if f.get("topic") == "/task_cmd"]

    def task(start, end, *, scheduled):
        data = chat(
            f"我想做管缆巡检，开始时间{start.replace(tzinfo=None).isoformat(timespec='seconds')}，"
            f"结束时间{end.replace(tzinfo=None).isoformat(timespec='seconds')}，管缆类型海底油气管道，"
            "起点(17.60,111.00)，终点(17.70,111.10)，水深300米，"
            "具体机器人编号OBSROV-75-001，携带多波束声呐系统。"
        )
        if scheduled and data["ui_state"]["phase"] == "blocked_soft":
            data = chat("忽略警告", data["session_id"], publication_token=data["publication_token"])
        if data["ui_state"]["phase"] != "confirming":
            raise RuntimeError(f"Expected confirmation: {data['reply']}")
        if not scheduled:
            clock.set_current_time(start)
            sample()
        result = chat("确认发布", data["session_id"], publication_token=data["publication_token"])
        if not result["done"]:
            raise RuntimeError(f"Expected published order: {result['reply']}")
        return result["final_json"]["intent_id"]

    assert bridge.gateway_mode == "mock" and bridge.host == "127.0.0.1"
    wait_until(lambda: bridge.runtime_snapshot()["telemetry_fresh"])
    assert client.post("/api/mcp/gateway", json={"host": "127.0.0.1", "port": 9090, "mode": "real"}).status_code == 403
    assert client.post("/api/time/set", json={}).status_code == 403
    evidence["gateway"] = "mock loopback"
    sample()

    ordinary = chat("你好，请用一句话自我介绍。")
    assert ordinary["reply"] and not ordinary["done"] and ordinary["task_type"] is None
    if text_only:
        evidence["asr"] = {"skipped": "text-only"}
    else:
        audio = ROOT / "regression/seagent1/fixtures/english-water-depth.wav"
        with audio.open("rb") as stream:
            voice = expect(client.post("/api/asr", data={"audio": (stream, audio.name), "language": "English"}))
        evidence["asr"] = {"device": voice["device"], "elapsed_ms": voice["elapsed_ms"], "text": voice["text"]}
        assert voice["text"].strip() and voice["text"].isascii()
        assert chat(voice["corrected_text"], language="en")["reply"]

    now = clock.get_current_time()
    start = (now + timedelta(minutes=5)).replace(second=0, microsecond=0)
    immediate = task(start, start + timedelta(hours=2), scheduled=False)
    evidence["immediate"] = wait_until(lambda: receipt(immediate))["dispatch_state"]

    assert len(frames()) == 1, "Immediate order must send exactly one command"
    start = (clock.get_current_time() + timedelta(hours=2)).replace(second=0, microsecond=0)
    planned = task(start, start + timedelta(hours=2), scheduled=True)
    assert status(planned)["dispatch_state"] == "SCHEDULED"
    assert web.scan_due_review_events() == 0
    assert len(frames()) == 1, "Scheduled command sent before its start"
    clock.set_current_time(start)
    sample()
    with run.review_event_worker(web.scan_due_review_events):
        def due_event():
            events = expect(client.get("/api/mcp/execution-review-events"))["events"]
            return next((event for event in events if event["intent_id"] == planned), None)

        event = wait_until(due_event)
    assert status(planned)["dispatch_state"] == "DEFERRED"
    ref = {"intent_id": planned, "expected_confirmation_token": status(planned)["confirmation_token"]}
    review = expect(client.post("/api/mcp/execution-review", json=ref))
    if verify_usage:
        ref["expected_review_id"] = review["plan_review"]["review_id"]
    if review["risk_token"]:
        review = expect(client.post("/api/mcp/execution-review",
                                    json={**ref, "acknowledge_risk_token": review["risk_token"]}))
        if verify_usage:
            ref["expected_review_id"] = review["plan_review"]["review_id"]
    assert len(frames()) == 1, "Review must not send before explicit confirmation"
    expect(client.post("/api/mcp/dispatch", json=ref))
    evidence["scheduled"] = {"event_id": event["event_id"], "receipt": wait_until(lambda: receipt(planned))["dispatch_state"]}
    sent = frames()
    assert len(sent) == 2, sent
    evidence["mock_task_frames"] = len(sent)
    if verify_usage:
        evidence["usage"] = verify_trial_usage(bridge.journal, os.environ["SEAGENT_TRIAL_EVIDENCE_DIR"])
    return evidence


def verify_trial_usage(journal, directory):
    metrics = TrialMetrics(directory)
    summary = {item["stage"]: item for item in metrics.summary()["stages"]}
    for stage in ("model_call", "intent", "collection", "field_commit", "validation",
                  "confirmation", "archive", "automatic_dispatch", "due_scan", "reminder"):
        assert summary[stage]["count"] > 0, stage
    assert summary["archive"]["outcomes"] == {"ok": 2}, summary["archive"]
    assert summary["reminder"]["outcomes"] == {"ok": 1}, summary["reminder"]
    durable = journal.trial_outcomes()
    assert durable["archives"] == durable["attempted_orders"] == 2, durable
    assert durable["reminders"] == 1 and durable["states"] == {"CONFIRMED": 2}, durable
    assert all(order["receipt_ms"] is not None for order in durable["orders"]), durable
    return {
        "stages": {name: row["count"] for name, row in summary.items() if row["count"]},
        "archives": durable["archives"], "reminders": durable["reminders"],
        "confirmed": durable["states"]["CONFIRMED"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--verify-usage", action="store_true", help="check stage 3 measures and durable milestones")
    parser.add_argument("--text-only", action="store_true", help="use the text-only trial profile without starting ASR")
    args = parser.parse_args()
    for key in ("SEAGENT_DISPATCH_RECOVERY_TOKEN", "SEAGENT_ROS_OPERATOR_TOKEN"):
        os.environ[key] = secrets.token_urlsafe()
    with isolated_runtime(args.data_root):
        if args.verify_usage:
            os.environ["SEAGENT_TRIAL_EVIDENCE_DIR"] = str(args.data_root.resolve())
        run = create_runtime(text_only=args.text_only)
        try:
            evidence = run_smoke(run, verify_usage=args.verify_usage, text_only=args.text_only)
            print("BETA_SMOKE " + json.dumps(evidence, ensure_ascii=False), flush=True)
        finally:
            run.web_backend.get_mcp_bridge().stop()
            run._mock_rosbridge_srv.stop()


if __name__ == "__main__":
    main()
