"""Execute cases in a private copy of the SEAgent runtime."""
import json
import os
import shutil
import sys
from tempfile import NamedTemporaryFile
from collections import Counter
from datetime import datetime, timedelta
from hashlib import sha256
from importlib.metadata import version
from pathlib import Path
from time import monotonic
from uuid import uuid4

from checks import admission_failures, response_failures, validate_expectations


class FixtureUnavailable(ValueError):
    """The configured robot needed by a case cannot be resolved."""


def build_fixture(plan, case, case_root):
    from src.knowledge_retriever import KnowledgeBase
    from src.simulated_time import get_simulated_time

    clock = get_simulated_time()
    now = datetime.fromisoformat(plan["clock"])
    clock.set_current_time(now)
    kb = KnowledgeBase()
    state_file = case_root / "state.yaml"
    shutil.copy2("config/state.yaml", state_file)
    kb.state_info.state_file = state_file
    fixture = plan["fixtures"][case["fixture"]]
    unit_id = fixture["unit_id"]
    robot = kb.resolve_robot_unit(unit_id, fixture["task_type_key"])
    if robot is None:
        raise FixtureUnavailable(f"fixture unit {unit_id} is absent or incompatible with {fixture['task_type_key']}")
    clock.set_current_time(now - timedelta(minutes=case.get("telemetry_age_minutes", 0)))
    telemetry = {**plan["normal_telemetry"], **case.get("telemetry", {})}
    kb.state_info.set_status(unit_id, telemetry)
    clock.set_current_time(now)
    task = {
        "task_type_key": fixture["task_type_key"],
        "equipment_type": robot["robot"]["full_name"],
        "equipment_unit_id": unit_id,
        "start_time": (now + timedelta(minutes=5)).isoformat(),
        "end_time": (now + timedelta(hours=5)).isoformat(),
        **fixture["task"],
    }
    return kb, task


def run_admission(case, kb, task):
    from src.validator import TaskValidator

    validator = TaskValidator(kb)
    records = []
    for index, step in enumerate(case["steps"], 1):
        task.update(step.get("update", {}))
        outcome = validator.validate_task(task, purpose="preview")
        actual = {
            "status": outcome.overall_status,
            "hard": sorted(v.constraint_id for v in outcome.violations if v.severity == "hard"),
            "soft": sorted(v.constraint_id for v in outcome.violations if v.severity == "soft"),
        }
        failures = admission_failures(step["expect"], actual)
        records.append({"step": index, "input": task.copy(), "actual": actual, "failures": failures})
    return records


def response_contract(response, kb, session_id):
    from src.result_paths import get_task_dir
    from src.task_intent_builder import validate_task_intent

    body = response.get_json(silent=True) or {}
    ui = body.get("ui_state") or {}
    state = ui.get("constraint_state") or {}
    paths = sorted(get_task_dir().glob("task_intent_*.json"))
    sources = [path.read_bytes() for path in paths]
    intents = [json.loads(source) for source in sources]
    valid = bool(intents) and all(validate_task_intent(intent, kb.task_schemas) for intent in intents)
    recorded_task = body.get("collected") or {}
    archived_vessel_id = valid and any(intent["equipment"]["support_vessel"].get("name") is not None for intent in intents)
    return {
        "session_id": session_id, "http": response.status_code, "error": body.get("error"),
        "request_id": response.headers.get("X-Request-ID") or body.get("request_id"),
        "phase": ui.get("phase"), "task_type": body.get("task_type"),
        "dialogue_mode": ui.get("dialogue_mode"), "emergency": body.get("emergency"),
        "done": body.get("done"), "collected": recorded_task, "missing": body.get("missing") or [],
        "labels": {slot["key"]: slot["label"] for slot in ui.get("slots", []) if "label" in slot},
        "hard": sorted(item["constraint_id"] for item in state.get("hard_violations", [])),
        "soft": sorted(item["constraint_id"] for item in state.get("soft_warnings", [])),
        "reply": body.get("reply", body.get("msg", "")), "file_count": len(paths),
        "intent_valid": valid, "archived_vessel_id": archived_vessel_id,
        "intent_ids": [intent.get("intent_id") for intent in intents],
        "intent_depths": [(intent.get("location") or {}).get("water_depth_m") for intent in intents],
        "intent_digests": [sha256(source).hexdigest() for source in sources],
    }


def run_dialogue(case, kb, llm):
    import web_backend
    from src.dialogue_manager import DialogueManager

    web_backend.init_manager(DialogueManager(llm, kb))
    client = web_backend.app.test_client()
    session_id = f"regression-{case['id']}-{uuid4().hex[:8]}"
    records = []
    previous_digests = []
    previous_collected = None
    version_seen = None
    publication_token = None
    try:
        for index, step in enumerate(case["steps"], 1):
            message = step.get("message")
            asr = None
            if "audio" in step:
                with Path(step["audio"]).open("rb") as audio:
                    transcription = client.post("/api/asr", data={
                        "audio": (audio, "voice_input.wav"), "language": step.get("asr_language", "English"),
                    })
                asr = transcription.get_json(silent=True) or {}
                if transcription.headers.get("X-Request-ID"):
                    asr["request_id"] = transcription.headers["X-Request-ID"]
                message = asr.get("corrected_text") or ""
                if transcription.status_code != 200 or not message or message != asr.get("transcript") or asr.get("normalization_changed"):
                    records.append({"step": index, "input": step["audio"], "actual": {"asr": asr},
                                    "failures": ["ASR did not preserve the original transcript"]})
                    break
            response = client.post("/api/chat", json={
                "session_id": session_id, "request_id": f"{session_id}-{index}", "message": message,
                "publication_token": publication_token,
                **({"expected_slot_version": version_seen} if version_seen is not None else {}),
                **({"source": "voice", "language": "en"} if asr else {}),
            })
            body = response.get_json(silent=True) or {}
            publication_token = body.get("publication_token")
            version_seen = (body.get("ui_state") or {}).get("slot_version")
            actual = response_contract(response, kb, session_id)
            if asr is not None:
                actual["asr"] = asr
            actual["same_intents"] = bool(previous_digests) and actual["intent_digests"] == previous_digests
            previous_digests = actual["intent_digests"]
            actual["same_collected"] = actual["collected"] == previous_collected
            previous_collected = actual["collected"]
            failures = response_failures(step["expect"], actual)
            records.append({"step": index, "input": message, "actual": actual, "failures": failures})
            if response.status_code != step["expect"]["http"]:
                break
    finally:
        client.post("/api/reset", json={"session_id": session_id})
    return records


def run_case(plan, case, root, llm):
    start = monotonic()
    directory = root / case["id"]
    directory.mkdir()
    os.environ["SEAGENT_RESULT_DIR"] = str(directory / "result")
    try:
        kb, task = build_fixture(plan, case, directory)
    except FixtureUnavailable as error:
        return {"id": case["id"], "layer": case["layer"], "source": case["source"], "status": "blocked",
                "seconds": round(monotonic() - start, 3), "failures": [str(error)], "steps": []}
    if case["layer"] == "admission":
        records = run_admission(case, kb, task)
    else:
        records = run_dialogue(case, kb, llm)
    failures = [f"step {row['step']}: {error}" for row in records for error in row["failures"]]
    if len(records) != len(case["steps"]):
        failures.append(f"stopped after {len(records)}/{len(case['steps'])} steps")
    return {"id": case["id"], "layer": case["layer"], "source": case["source"],
            "status": "fail" if failures else "pass", "seconds": round(monotonic() - start, 3),
            "failures": failures, "steps": records}


def main():
    plan = json.loads(Path(sys.argv[1]).read_text())
    output = Path(sys.argv[2])
    cases = plan["cases"]
    validate_expectations(cases)
    runtime = Path(os.environ["SEAGENT_RESULT_DIR"]).parent
    llm = None
    model = None
    if any(case["layer"] != "admission" for case in cases):
        import run
        import web_backend
        from backend_logging import setup_backend_logging

        setup_backend_logging(log_dir=os.environ["SEAGENT_REGRESSION_LOG_DIR"])
        run.startup()
        llm = web_backend._shared_llm
        if llm is None or llm.is_mock:
            raise RuntimeError("Intake and end-to-end cases require the real local model")
        if hasattr(run, "QWEN_ID") and os.getenv("SEAGENT_MODEL_BACKEND", "shared") == "shared":
            model = {"name": os.getenv("SEAGENT_SERVED_MODEL_NAME", run.QWEN_ID), "backend": "shared",
                     "asr": os.getenv("SEAGENT_ASR_MODEL_NAME", run.ASR_ID)}
        else:
            model = {"name": Path(run.LOCAL_MODEL_PATH).name, "vllm": version("vllm"),
                     "xgrammar": version("xgrammar")}
    report = {"schema_version": 1, "source": plan["source"], "model": model,
              "clock": plan["clock"], "expected_cases": len(cases), "complete": False, "cases": []}
    for index, case in enumerate(cases, 1):
        row = run_case(plan, case, runtime, llm)
        report["cases"].append(row)
        report["counts"] = dict(Counter(item["status"] for item in report["cases"]))
        report["complete"] = index == len(cases)
        with NamedTemporaryFile("w", encoding="utf-8", dir=output.parent, delete=False) as pending:
            json.dump(report, pending, ensure_ascii=False, indent=2)
            pending.write("\n")
        Path(pending.name).replace(output)
        print(f"{row['status'].upper()} {row['id']} {row['seconds']}s", *row["failures"], flush=True)


if __name__ == "__main__":
    main()
