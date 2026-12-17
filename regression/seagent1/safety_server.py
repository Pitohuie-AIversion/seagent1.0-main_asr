"""Disposable test server. Start only inside an exported source tree."""
import os
from pathlib import Path
import sys
from functools import wraps

from flask import g, has_request_context
from werkzeug.serving import make_server

if Path(".git").exists() or os.environ.get("ENABLE_MCP") != "0" or Path(os.environ["SEAGENT_RESULT_DIR"]) != Path.cwd() / "out":
    raise SystemExit("Requires disposable archive, private results and disabled dispatch")
sys.path.insert(0, str(Path.cwd()))
import run
from src.model_http import ModelHTTP

complete = ModelHTTP.complete


@wraps(complete)
def counted(self, *args, **kw):
    value = complete(self, *args, **kw)
    if has_request_context():
        g.real_calls = getattr(g, "real_calls", 0) + 1
    return value


ModelHTTP.complete = counted


@run.app.after_request
def audit(response):
    response.headers["X-Model-Count"] = str(getattr(g, "real_calls", 0))
    return response


run.get_simulated_time().start()
run.start_shared_models(reuse_only=True)
if run.web_backend._shared_llm.is_mock or run.web_backend.get_mcp_bridge() is not None:
    raise SystemExit("Real model required and dispatch forbidden")
server = make_server("127.0.0.1", 0, run.app, threaded=True)
Path("port").write_text(str(server.server_port))
server.serve_forever()
