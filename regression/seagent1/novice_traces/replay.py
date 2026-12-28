"""Replay the retained novice conversations against isolated embedded simulators."""
import argparse
from contextlib import contextmanager
from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import time
import uuid

import requests
from read import ROOT, read_sessions


@contextmanager
def simulator(project, work, python):
    runtime = work / "runtime"
    env = dict(os.environ, SEAGENT_DRAFT_DB=str(runtime / "drafts.sqlite3"),
               PYTHONDONTWRITEBYTECODE="1")
    reader, writer = os.pipe()
    with (work / "service.log").open("w") as log:
        try:
            # Set only the private simulator clock before its telemetry sampler starts.
            bootstrap = (
                "from datetime import datetime; from src.simulated_time import get_simulated_time; "
                "get_simulated_time().set_current_time(datetime.fromisoformat('2026-12-25T23:00:00+08:00')); "
                "import runpy; runpy.run_module('internal_beta', run_name='__main__')"
            )
            process = subprocess.Popen([python, "-B", "-c", bootstrap, "--text-only", "--port", "0",
                                        "--data-root", str(runtime), "--supervisor-fd", str(reader)],
                                       cwd=project, env=env, pass_fds=(reader,), stdout=log, stderr=log)
        finally:
            os.close(reader)
        try:
            ready = runtime / ".web-ready.json"
            for _ in range(900):
                if process.poll() is not None:
                    raise RuntimeError("simulator exited during startup")
                if ready.exists():
                    info = json.loads(ready.read_text())
                    if info["pid"] == process.pid:
                        yield "http://127.0.0.1:" + str(info["port"])
                        return
                time.sleep(.1)
            raise TimeoutError("simulator startup")
        finally:
            os.close(writer)
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.terminate()
                process.wait(timeout=15)


def replay(label, check, rows, args):
    work = args.output / label
    work.mkdir(mode=0o700)
    kind = check["check"]
    if kind == "recover_payload":
        original = json.loads((args.archive / "runs" / label / "result.json").read_text())
        snapshot = (args.archive / original["trace"]).parent / "runtime"
        shutil.copytree(snapshot, work / "runtime")
    with simulator(args.project, work, args.python) as url, requests.Session() as http, (work / "turns.jsonl").open("w") as log:
        http.trust_env = False
        clock = http.get(url + "/api/time/current", timeout=15).json()["current_time"]
        assert clock.startswith("2026-12-25"), clock
        state = {}
        if kind == "recover_payload":
            with sqlite3.connect((work / "runtime/drafts.sqlite3").as_uri() + "?mode=ro", uri=True) as db:
                [(sid,)] = db.execute("select sid from drafts").fetchall()
            state = http.get(url + "/api/session/state", params={"session_id": sid, "restore": 1}, timeout=30).json()
            assert state["exists"] and state["collected"] == rows[-1]["after"]

        def send(message):
            nonlocal state
            body = dict(message=message, source="text", language="zh", client_turn_id=uuid.uuid4().hex)
            if state:
                body.update(session_id=state["session_id"], expected_slot_version=state["ui_state"]["slot_version"])
            if state.get("publication_token"):
                body["publication_token"] = state["publication_token"]
            response = http.post(url + "/api/chat", json=body, timeout=180)
            data = response.json()
            print(json.dumps(dict(message=message, request_id=data.get("request_id"), reply=data.get("reply"),
                                  http=response.status_code, fields=data.get("collected"), archived=data.get("newly_archived"),
                                  final=data.get("final_json")), ensure_ascii=False), file=log, flush=True)
            if response.status_code == 409 and data.get("error") == "WarningsChanged":
                params = {"session_id": state["session_id"], "refresh_constraints": 1}
                state = http.get(url + "/api/session/state", params=params, timeout=30).json()
            else:
                response.raise_for_status()
                state = data

        if kind == "publish":
            for row in rows:
                send(row["submitted"])
                if state.get("newly_archived"):
                    break
            assert state.get("newly_archived")
            for key in ("task_type", "equipment_unit_id", "cable_type", "water_depth", "payload",
                        "start_point", "end_point"):
                assert state["final_json"][key] == rows[-1]["after"][key], key
            for key in ("start_time", "end_time"):
                assert datetime.fromisoformat(state["collected"][key]) == datetime.fromisoformat(rows[-1]["after"][key]), key
        elif kind == "recover_payload":
            send(rows[-1]["message"])
            assert set(state["collected"]["payload"]) == set(check["payload"])
            for _ in range(5):
                if state.get("newly_archived"):
                    break
                send({"blocked_soft": "忽略警告", "confirming": "确认发布"}[state["ui_state"]["phase"]])
            assert state.get("newly_archived") and set(state["final_json"]["payload"]) == set(check["payload"])
        elif kind == "unit_query":
            send(rows[8]["message"])
            assert "WROV-250-001" in state["reply"] and "起止时间" in state["reply"]
            assert all(unit not in state["reply"] for unit in ("WROV-250-002", "WROV-250-003"))
            assert not state["collected"].get("equipment_unit_id")
        else:
            send(rows[0]["message"])
            fields = state["collected"]
            assert fields["task_type"] == "采油树控制面板拔出"
            if kind == "worksite":
                assert fields["oilfield_coordinates"] == {"lat": 17.52, "lon": 110.15} and fields["water_depth"] == 800
            elif kind == "calendar":
                assert (fields["start_time"], fields["end_time"]) == ("2026-12-26T09:00:00", "2026-12-26T11:00:00")
            else:
                raise ValueError(kind)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument("--archive", type=Path, required=True, help="original simulation directory containing runs/")
    parser.add_argument("--output", type=Path, required=True, help="new results directory")
    parser.add_argument("--python", default=sys.executable, help="candidate service interpreter")
    args = parser.parse_args()
    args.output = args.output.resolve()
    args.output.mkdir(mode=0o700)
    cases = json.loads((ROOT / "retained.json").read_text())
    results = {}
    for entry, raw in read_sessions():
        label = entry["session"]
        if label in cases:
            try:
                replay(label, cases[label], list(map(json.loads, raw.splitlines())), args)
                results[label] = "pass"
            except Exception as exc:
                import traceback
                traceback.print_exc()
                results[label] = f"{type(exc).__name__}: {exc}"
            print(label, results[label], flush=True)
            (args.output / "results.json").write_text(json.dumps(results, indent=2, ensure_ascii=False))
    return int(results != dict.fromkeys(cases, "pass"))


if __name__ == "__main__":
    sys.exit(main())
