"""Run one existing HTTP suite in a private export with its own model-backed server."""
import os
from pathlib import Path
import socket
import subprocess
import sys
import time


def run(suite, python, destination):
    work = Path(destination).resolve() / "app"
    work.mkdir()
    subprocess.run(["git", "checkout-index", "--all", "--prefix", str(work)+"/"], check=True)
    (work/"out").mkdir()
    env = dict(os.environ, SEAGENT_RESULT_DIR=str(work/"out"), SEAGENT_LOG_DIR=str(work/"logs"),
               SEAGENT_DRAFT_DB=str(work/"out/draft.sqlite3"), SEAGENT_ALLOW_SIMULATION_CONTROLS="1",
               SEAGENT_VERIFY_ARTIFACTS="1", SEAGENT_ACCUMULATION_REPORT=str(work.parent/"cases.json"))
    if suite == "excel":
        env.update(ENABLE_MCP="0", DISABLE_HOT_RELOAD="1")
    with (work.parent/"service.log").open("w") as log:
        app = subprocess.Popen([python, "-u", "regression/seagent1/safety_server.py"], cwd=work,
                               env=env, stdout=log, stderr=subprocess.STDOUT)
        try:
            for _ in range(90):
                if (work/"port").exists():
                    break
                if app.poll() is not None:
                    raise RuntimeError("isolated service failed to start")
                time.sleep(1)
            port = (work/"port").read_text()
            env.update(SEAGENT_BASE_URL="http://127.0.0.1:"+port, PORT=port)
            if suite == "excel":
                script = "regression/seagent1/excel_browser.py"
            elif suite == "chrome":
                with socket.socket() as port_probe:
                    port_probe.bind(("127.0.0.1", 0))
                    env["CDP_PORT"] = str(port_probe.getsockname()[1])
                env.update(E2E_UI_TIMEOUT_SECONDS="160", SEAGENT_REQUIRE_RUNNING_BACKEND="1")
                script = "tests/run_chrome_e2e.py"
            else:
                script = "tests/run_accumulation_integration_tests.py"
            return subprocess.call([sys.executable, "-u", script], cwd=work, env=env)
        finally:
            app.terminate()
            app.wait(timeout=15)


if __name__ == "__main__":
    sys.exit(run(*sys.argv[1:]))
