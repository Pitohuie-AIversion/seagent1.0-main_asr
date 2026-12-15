"""Keep a bounded, redacted troubleshooting snapshot for a feedback form."""

from collections import OrderedDict
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
from threading import Lock
import time

SCOPES = {
    "api/chat": "workspace",
    "api/asr": "workspace",
    "api/reset": "workspace",
    "api/history/list": "workspace",
    "api/history/load": "workspace",
    "api/history/preview": "workspace",
    "api/session/state": "workspace",
    "api/session/resume": "workspace",
    "api/mcp/gateway": "monitor",
    "api/mcp/status": "monitor",
    "api/mcp/dispatch": "monitor",
    "api/mcp/execution-review": "monitor",
    "api/mcp/execution-control": "monitor",
    "api/mcp/execution-control/reconcile": "monitor",
}
IDENTIFIER = re.compile(r"[A-Za-z0-9_.:-]{1,96}\Z")
RESULT_FIELDS = ("task_type", "phase_from", "phase_to", "error_code", "dispatch_state")
LOG_LIMIT = 256 * 1024
PROJECT_ROOT = Path(__file__).resolve().parents[1]


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def identifier(value):
    return value if isinstance(value, str) and IDENTIFIER.fullmatch(value) else None


def safe_fields(source, keys):
    return {key: value for key in keys if (value := identifier(source.get(key))) is not None}


def runtime_version():
    from scripts.ensure_local_models import ASR_ID, QWEN_ID

    revision = os.environ.get("SEAGENT_RELEASE_COMMIT")
    if not revision:
        try:
            revision = subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=PROJECT_ROOT,
                stderr=subprocess.DEVNULL, text=True, timeout=3,
            ).strip()
        except (OSError, subprocess.SubprocessError):
            revision = None
    config_digest = hashlib.sha256()
    for name in ("asr.yaml", "constraints.yaml", "task_schemas.yaml", "robot_fleet.yaml", "assets.yaml"):
        config_digest.update(name.encode())
        config_digest.update((PROJECT_ROOT / "config" / name).read_bytes())
    return {
        "commit": revision if revision and re.fullmatch(r"[a-f0-9]{7,64}", revision) else None,
        "model": os.environ.get("SEAGENT_SERVED_MODEL_NAME", QWEN_ID),
        "asr_model": os.environ.get("SEAGENT_ASR_MODEL_NAME", ASR_ID),
        "configuration_sha256": config_digest.hexdigest(),
        "ros_mode": "mock",
    }


def result_details(response):
    if not response.is_json or len(response.get_data()) > LOG_LIMIT:
        return {}
    data = response.get_json(silent=True)
    if not isinstance(data, dict):
        return {}
    ui = data.get("ui_state")
    ui = ui if isinstance(ui, dict) else {}
    outcome = data.get("ros2_dispatch")
    outcome = outcome if isinstance(outcome, dict) else {}
    final = data.get("final_json")
    final = final if isinstance(final, dict) else {}
    details = safe_fields({
        "phase": ui.get("phase"),
        "dialogue_mode": ui.get("dialogue_mode"),
        "error_code": data.get("error"),
        "dispatch_state": data.get("dispatch_state") or outcome.get("state"),
        "intent_id": data.get("intent_id") or final.get("intent_id"),
        "execution_control": data.get("execution_control"),
    }, ("phase", "dialogue_mode", "error_code", "dispatch_state", "intent_id", "execution_control"))
    for field in ("mcp_connected", "telemetry_fresh"):
        if type(data.get(field)) is bool:
            details[field] = data[field]
    return details


def related_logs(directory, request_ids):
    """Extract only the structured outcome fields of the linked worker requests."""
    wanted = set(request_ids)
    if not wanted:
        return []
    found = {}
    logs = sorted((directory / "runtime" / "log").glob("*.log"))
    for log in logs[-2:]:
        with log.open("rb") as stream:
            length = stream.seek(0, os.SEEK_END)
            stream.seek(max(0, length - LOG_LIMIT))
            tail = stream.read(LOG_LIMIT)
        for line in tail.splitlines():
            _, sep, payload = line.partition(b" api_request ")
            if not sep:
                continue
            try:
                event = json.loads(payload)
            except (ValueError, UnicodeError):
                continue
            if not isinstance(event, dict):
                continue
            request_id = identifier(event.get("request_id"))
            if request_id not in wanted:
                continue
            safe = {"request_id": request_id, **safe_fields(event, RESULT_FIELDS)}
            for key in ("elapsed_ms", "status"):
                value = event.get(key)
                if type(value) in (int, float) and 0 <= value < 10**9:
                    safe[key] = value
            constraint_ids = event.get("constraint_ids")
            if isinstance(constraint_ids, list):
                safe["constraint_ids"] = [item for item in constraint_ids[:20] if identifier(item)]
            found[request_id] = safe
    return [found[id_] for id_ in request_ids if id_ in found]


def _is_poll(event):
    return event["method"] == "GET" and event["path"] in {"/api/mcp/status", "/api/mcp/dispatch"}


def _feedback_requests(events):
    """Reserve space for the last failure and poll, then prefer user actions in time order."""
    if len(events) <= 8:
        return events
    newest = range(len(events) - 1, -1, -1)
    failures = [i for i in newest if events[i].get("status", 0) >= 400]
    polls = [i for i in newest if _is_poll(events[i])]
    actions = [i for i in newest if not _is_poll(events[i])]
    selected = list(dict.fromkeys(failures[:1] + polls[:1] + actions + failures + polls))[:8]
    return [events[i] for i in sorted(selected)]


class TrialDiagnostics:
    def __init__(self):
        self._lock = Lock()
        self._recent = OrderedDict()
        self._captures = OrderedDict()
        try:
            self._version = runtime_version()
        except OSError:
            self._version = {}

    def begin(self, trial_id, path, method, request_id=None, *, workspace_order=False):
        view = SCOPES.get(path)
        if workspace_order and path == "api/mcp/dispatch" and method == "GET":
            view = "workspace"
        if not view:
            return None
        key = (trial_id, request_id or "req_" + secrets.token_hex(8))
        with self._lock:
            if path == "api/mcp/status":
                prior = next((key for key, (_, event) in reversed(self._recent.items())
                              if key[0] == trial_id and event["path"] == "/api/mcp/status"
                              and event.get("status", 0) < 400), None)
                if prior:
                    self._recent.pop(prior)
            self._recent[key] = (time.monotonic(), {
                "request_id": key[1], "path": "/" + path, "method": method,
                "view": view, "time": timestamp(), "outcome": "pending",
            })
            while len(self._recent) > 48:
                # Workbench and monitor share a bounded buffer. Evict old successful polls first.
                oldest = next((k for k, (_, item) in self._recent.items()
                               if _is_poll(item) and 200 <= item.get("status", 0) < 400), None)
                self._recent.pop(oldest or next(iter(self._recent)))
        return key

    def finish(self, key, status, response=None):
        if key is None:
            return
        details = result_details(response) if response is not None else {}
        with self._lock:
            found = self._recent.get(key)
            if found:
                start, event = found
                response_id = identifier(response.headers.get("X-Request-ID")) if response is not None else None
                event.update(request_id=response_id or key[1], status=status, outcome="responded",
                             elapsed_ms=round((time.monotonic() - start) * 1000), **details)
                if _is_poll(event):
                    self._merge_samples(key, start, event)

    def _merge_samples(self, key, start, event):
        # Keep state changes and control transitions. A slow response must not displace a newer sample.
        fields = ("view", "path", "intent_id", "dispatch_state", "execution_control", "status", "error_code")
        for other, (when, sample) in reversed(self._recent.items()):
            if other == key or other[0] != key[0] or not _is_poll(sample):
                continue
            if all(sample.get(field) == event.get(field) for field in fields):
                self._recent.pop(other if when <= start else key)
                break

    def capture(self, trial_id, nonce, view):
        with self._lock:
            key = (trial_id, nonce)
            if key in self._captures:
                return
            since = time.monotonic() - 900
            recent = [event for (scope, _), (start, event) in self._recent.items()
                      if scope == trial_id and start >= since and event["view"] == view]
            self._captures[key] = {
                "captured_at": timestamp(), "view": view, "requests": deepcopy(_feedback_requests(recent)),
            }
            while len(self._captures) > 32:
                self._captures.popitem(last=False)

    def snapshot(self, trial_id, directory, nonce, view):
        with self._lock:
            captured = self._captures.get((trial_id, nonce))
            data = deepcopy(captured) if captured else {"captured_at": None, "view": view, "requests": []}
        ids = list(dict.fromkeys(record["request_id"] for record in data["requests"]))
        try:
            data["backend_logs"] = related_logs(directory, ids)
        except (OSError, ValueError):
            data["backend_logs"] = []
        data["version"] = self._version.copy()
        data["complete"] = captured is not None and bool(data["requests"])
        return data
