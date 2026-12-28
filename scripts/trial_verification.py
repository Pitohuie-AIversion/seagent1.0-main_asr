"""Live-model stages of test_pipeline. No shared web endpoint or production data."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
MODEL = os.environ.get("SEAGENT_MODEL_PYTHON", sys.executable)
BROWSER = os.environ.get("SEAGENT_BROWSER_PYTHON", sys.executable)


def stage_error(stage, folder):
    log = (folder/"stage.log").read_text(errors="replace")
    if any(x in log for x in ("ModuleNotFoundError", "Connection refused", "Executable doesn't exist",
                              "service failed", "FileNotFoundError", "model unavailable")):
        return "环境异常"
    if stage == "fixtures":
        return "测试基础数据失效"
    if "Traceback" in log and "AssertionError" not in log:
        return "测试脚本错误"
    if stage == "browser" and (folder/"ui/matrix.jsonl").exists():
        rows = [json.loads(line) for line in (folder/"ui/matrix.jsonl").read_text().splitlines()]
        if any(not row["reached"] for row in rows):
            return "尚未到达目标验证阶段"
    if stage == "missions" and (folder/"missions.json").exists():
        rows = json.loads((folder/"missions.json").read_text())["cases"]
        if any(row["layer"] == "intake" and row["status"] != "pass" for row in rows):
            return "模型识别失败"
    return "业务功能失败"


def run(suite, output, timeout, report_to):
    stages = {"real-model": ["missions", "accumulation"], "browser": ["browser", "chrome"],
              "release": ["gate", "full", "missions", "accumulation", "browser", "chrome"]}[suite]
    stages = ["fixtures", *stages]
    report = {"commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
              "suite": suite, "stages": {s: {"result": "未执行"} for s in stages}}
    report_to(output, report)
    if subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT):
        print("The live suites require a clean checkout to identify the tested commit.", file=sys.stderr)
        return 2
    env = dict(os.environ, ENABLE_MCP="0", DISABLE_HOT_RELOAD="1", SEAGENT_MODEL_BACKEND="shared",
               PYTHONDONTWRITEBYTECODE="1", PYTHONPATH="."+os.pathsep+os.getenv("PYTHONPATH", ""))
    for key in ("OFFLINE_MOCK", "SEAGENT_OFFLINE_MOCK", "SEAGENT_TASK_DIR", "SEAGENT_HISTORY_DIR",
                "SEAGENT_STATE_DIR", "SEAGENT_STATE_FILE", "SEAGENT_DRAFT_DB", "ACCUMULATION_TEST_IDS",
                "SEAGENT_TRIAL_EVIDENCE_DIR"):
        env.pop(key, None)
    for name in stages:
        folder = output/name
        folder.mkdir()
        env.update(SEAGENT_RESULT_DIR=str(folder/"out"), SEAGENT_LOG_DIR=str(folder/"logs"))
        command = {
            "full": [sys.executable, "scripts/test_pipeline.py", "--suite", "full", "--output", str(folder/"cpu")],
            "gate": [sys.executable, "scripts/test_pipeline.py", "--suite", "gate", "--output", str(folder/"cpu")],
            "fixtures": [MODEL, "-m", "regression.seagent1.safety_preflight"],
            "missions": [MODEL, "regression/seagent1/run_suite.py", "--suite", "full",
                         "--output", str(folder/"missions.json")],
            "browser": [BROWSER, "regression/seagent1/safety_browser.py", "--output", str(folder/"ui"),
                        "--python", MODEL, "--jobs", os.getenv("SEAGENT_BROWSER_JOBS", "3")],
            "chrome": [BROWSER, "regression/seagent1/isolated_http.py", "chrome", MODEL, str(folder)],
            "accumulation": [MODEL, "regression/seagent1/isolated_http.py", "accumulation", MODEL, str(folder)],
        }[name]
        start = time.monotonic()
        print("Running", name, folder, flush=True)
        with (folder/"stage.log").open("w") as stream:
            try:
                with subprocess.Popen(command, cwd=ROOT, env=env, start_new_session=True,
                                      stdout=stream, stderr=subprocess.STDOUT) as proc:
                    try:
                        code = proc.wait(timeout=timeout)
                    except subprocess.TimeoutExpired:
                        code = 124
                    finally:
                        try:
                            os.killpg(proc.pid, signal.SIGTERM)
                        except ProcessLookupError:
                            pass
            except OSError as exc:
                print(repr(exc), file=stream)
                code = 127
        result = ("通过" if code == 0 else "环境异常" if code in (124, 127) else stage_error(name, folder))
        report["stages"][name] = {"exit_code": code, "result": result, "seconds": round(time.monotonic()-start, 2)}
        report_to(output, report)
        if name in {"fixtures", "gate"} and code:
            break
    return int(any(row.get("exit_code") != 0 for row in report["stages"].values()))
