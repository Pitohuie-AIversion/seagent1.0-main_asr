"""Disposable test server. Start only inside an exported source tree."""
import os
from pathlib import Path
import sys
from functools import wraps

from flask import g, has_request_context, request
import json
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
        props = (args[2] or {}).get("properties", {}) if len(args) >= 3 else {}
        if "has_duration" in props:
            g.duration_calls = getattr(g, "duration_calls", 0) + 1
        fault = request.headers.get("X-Time-Test")
        if fault and os.environ.get("TIME_TRIAL") == "1" and "slot_candidates" in props:
            data = json.loads(value)
            fields = data.get("slot_candidates", [])
            data["slot_candidates"] = [x for x in fields if x.get("canonical_key") not in ("start_time","end_time")]
            for key in {"wrong": ["start_time","end_time"], "partial": ["end_time"]}.get(fault, []):
                wrong = "2026-12-15T11:00:00"
                data["slot_candidates"].append(dict(raw_key=key,canonical_key=key,raw_value=wrong,
                                                   normalized_value=wrong,confidence=1.0))
            if fault in ("duration","conflict"):
                data["time_relation"] = dict(raw_text="持续3小时",duration_seconds=10800 if fault=="duration" else 30,
                                             confidence=1.0)
            g.injected = fault
            value = json.dumps(data,ensure_ascii=False)
    return value


ModelHTTP.complete = counted
if os.environ.get("KEY_FIELD_TRIAL") == "1":
    from key_field_faults import instrument
    from src.llm_client import LLMClient
    instrument(LLMClient)
if os.environ.get("DEPTH_EDIT_TRIAL") == "1":
    from depth_edit_trial import instrument
    from src.llm_client import LLMClient
    instrument(LLMClient, units=os.environ.get("DEPTH_UNIT_TRIAL") == "1",
               decisions=os.environ.get("DEPTH_DECISION_TRIAL") == "1")
if os.environ.get("POINT_TRIAL") == "1":
    from coordinate_faults import instrument
    from src.llm_client import LLMClient
    instrument(LLMClient)
if os.environ.get("DEVICE_TRIAL") == "1":
    from device_faults import instrument
    from src.llm_client import LLMClient
    instrument(LLMClient)
if os.environ.get("PAYLOAD_CONFLICT_TRIAL") == "1":
    from payload_conflict_cases import load_cases, restore_conflict as restore_history
    histories = {c["id"]: c for c in load_cases()}
elif os.environ.get("DEVICE_IDENTITY_TRIAL") == "1" or os.environ.get("UNIT_SELECTION_TRIAL") == "1":
    if os.environ.get("UNIT_SELECTION_TRIAL") == "1":
        from regression.seagent1.unit_selection_cases import load_cases, restore_history
    else:
        from regression.seagent1.device_identity_cases import load_cases, restore_history
    histories = {c["id"]: c for c in load_cases() if c["historical"] is not None}
else:
    histories = {}

if histories:
    from src.dialogue_manager import DialogueManager
    original_process = DialogueManager.process

    @wraps(original_process)
    def with_history(self, *args, **kwargs):
        case_id = request.headers.get("X-History-Case") if has_request_context() else None
        if case_id:
            restore_history(self, histories[case_id])
            g.history_case = case_id
            if histories[case_id].get("unchanged") or histories[case_id].get("action") == "keep":
                before = self.slot_store.export_snapshot()
                reply = original_process(self, *args, **kwargs)
                assert self.slot_store.export_snapshot() == before, "read-only turn mutated the draft"
                return reply
        return original_process(self, *args, **kwargs)

    DialogueManager.process = with_history
if os.environ.get("DIAGNOSTIC_TRIAL") == "1":
    from diagnostic_faults import instrument
    from src.llm_client import LLMClient
    instrument(LLMClient)
if os.environ.get("INTAKE_TRIAL") == "1":
    from intake_faults import instrument
    from src.llm_client import LLMClient
    instrument(LLMClient)


@run.app.after_request
def audit(response):
    response.headers["X-Model-Count"] = str(getattr(g, "real_calls", 0))
    response.headers["X-Point-Injected"] = getattr(g, "point_fault", "")
    response.headers["X-History-Case"] = getattr(g, "history_case", "")
    response.headers["X-Device-Injected"] = getattr(g, "device_fault", "")
    response.headers["X-Diagnostic-Injected"] = getattr(g, "diag_fault", "")
    response.headers["X-Duration-Calls"] = str(getattr(g, "duration_calls", 0))
    response.headers["X-Field-Skipped"] = getattr(g, "field_skipped", "")
    if hasattr(g, "depth_proposals"):
        response.headers["X-Depth-Proposals"] = json.dumps(g.depth_proposals)
    response.headers["X-Field-Injected"] = getattr(g, "field_injected", "")
    response.headers["X-Time-Injected"] = getattr(g, "injected", "")
    response.headers["X-Intake-Injected"] = getattr(g, "intake_injected", "")
    if getattr(g, "hint_unresolved", False):
        response.headers["X-Hint-Unresolved"] = "1"
    response.headers["X-Original-Route"] = getattr(g, "real_route", "")
    return response


if os.environ.get("RECOVERY_TRIAL") == "1":
    from recovery_faults import instrument as install_recovery
    install_recovery(run.web_backend)

run.get_simulated_time().start()
run.start_shared_models(reuse_only=True)
if run.web_backend._shared_llm.is_mock or run.web_backend.get_mcp_bridge() is not None:
    raise SystemExit("Real model required and dispatch forbidden")
server = make_server("127.0.0.1", 0, run.app, threaded=True)
Path("port").write_text(str(server.server_port))
server.serve_forever()
