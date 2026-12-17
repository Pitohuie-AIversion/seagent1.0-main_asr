"""Record allowlisted operational measurements for a single trial round."""

from collections import Counter, defaultdict
from contextlib import closing, contextmanager
from contextvars import ContextVar
from functools import wraps
import json
import logging
import math
import os
import re
from pathlib import Path
import sqlite3
from time import perf_counter
from typing import NamedTuple
from uuid import uuid4

from src.id_sequence import validate_intent_id
from src.trial_evidence import REQUEST_ID, atomic_bytes, pending_batch
from src.trial_diagnostics import identifier, timestamp


LOGGER = logging.getLogger(__name__)
REQUEST_STAGES = {
    "api/chat": "conversation",
    "api/asr": "voice",
    "api/history/load": "history",
    "api/reset": "reset",
    "api/session/resume": "resume",
    "_trial/session/new": "new_session",
    "api/mcp/execution-review": "review",
    "api/mcp/dispatch": "dispatch",
    "api/mcp/execution-control": "control",
    "api/mcp/execution-control/reconcile": "control_review",
}
BROWSER_EVENTS = {
    "workspace_open", "monitor_open", "microphone_unavailable",
    "conversation_network_error", "conversation_response_error", "voice_network_error", "voice_response_error",
}
STAGE_LABELS = {
    "workspace_open": "打开对话工作台", "monitor_open": "打开运行监控",
    "microphone_unavailable": "麦克风不可用",
    "conversation_network_error": "浏览器对话请求失败",
    "conversation_response_error": "浏览器无法读取对话结果",
    "voice_network_error": "浏览器转写请求失败", "voice_response_error": "浏览器无法读取转写结果",
    "conversation": "文本或语音提交", "voice": "录音转写", "history": "载入历史", "reset": "重新开始",
    "resume": "返回原会话", "new_session": "新建会话",
    "intent": "意图判断", "model_call": "模型生成或提取", "collection": "字段提取",
    "field_commit": "字段提交", "validation": "约束校验",
    "confirmation": "确认发布", "archive": "写入工单归档", "review": "执行前复检",
    "dispatch": "提交下发", "automatic_dispatch": "自动下发", "due_scan": "到期扫描",
    "reminder": "写入到期提醒",
    "control": "执行控制", "control_review": "核对控制结果", "feedback": "提交反馈",
}
ERROR_CODES = {
    "EmptyMessage", "SessionReset", "SlotVersionConflict", "IntentIdConflict",
    "TaskPersistenceError", "IdReservationError", "TaskRollbackError", "ValidationError",
    "InternalServerError", "invalid_audio", "missing_file", "unsupported_format", "service_unavailable",
    "internal_error", "asr_failed",
}
DISPATCH_STATES = {"SCHEDULED", "DEFERRED", "PENDING", "SENT", "CONFIRMED", "UNKNOWN", "BLOCKED",
                   "UNTRACKED", "FAILED"}
PHASES = {"collecting", "confirming", "blocked_soft", "blocked_hard", "rejected", "done"}
ROUTE_OPERATIONS = {"READ", "WRITE", "CLARIFY", "CONTROL", "REJECT", "IGNORE", "OFF_TOPIC", "NONE"}
VALIDATION_STATES = {"blocked_hard", "blocked_soft", "validation_error", "pending_runtime_validation",
                     "passed", "ok", "valid", "missing", "ready", "no_constraints"}
OUTCOME_LABELS = {
    "ok": "完成", "attention": "待处理", "blocked": "业务阻断", "error": "失败",
    "pending": "未取得结果", "duplicate": "重复提交",
}
_STEPS = ContextVar("trial_steps", default=None)


def begin_steps():
    return _STEPS.set([])


def end_steps(token):
    _STEPS.reset(token)


def collected_steps(*, rolled_back=False):
    steps = _STEPS.get() or []
    if not rolled_back:
        return steps
    return [
        (stage, "error", "draft_rollback", elapsed, at)
        if stage == "field_commit" and outcome == "ok" else (stage, outcome, reason, elapsed, at)
        for stage, outcome, reason, elapsed, at in steps
    ]


def dispatch_outcome(state):
    if state in {"SENT", "CONFIRMED"}:
        return "ok", state
    if state in {"SCHEDULED", "DEFERRED", "PENDING"}:
        return "attention", state
    if state == "BLOCKED":
        return "blocked", state
    return "error", state


def api_outcome(stage, status, body):
    if stage == "conversation" and status == 410 and body.get("newly_archived") is True:
        return "ok", "receipt_HTTP_410"
    reason = body.get("error")
    reason = reason if isinstance(reason, str) and reason in ERROR_CODES else f"HTTP_{status}"
    state = body.get("dispatch_state")
    state = state if isinstance(state, str) and state in DISPATCH_STATES else None
    if status >= 400:
        return ("error" if status >= 500 else "blocked"), state or reason
    if stage == "dispatch" and state:
        return dispatch_outcome(state)
    if stage == "review" and body.get("risk_token") and body.get("acknowledged") is not True:
        return "attention", "risk_ack_required"
    if stage in {"review", "control", "control_review"}:
        outcome = body.get("outcome")
        if outcome in ("blocked", "not_sent", "unknown"):
            return "attention", outcome
    if stage == "feedback" and status == 200:
        return "duplicate", None
    return "ok", None


def work_order_id(value):
    return value if validate_intent_id(value) and identifier(value) else None


def draft_identity(body, collected, final):
    if not body.get("task_type") and not final.get("task_type"):
        return None
    value = final.get("internal_id") or collected.get("internal_id")
    if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", value):
        return value
    return None


def response_dimensions(body):
    ui = body.get("ui_state")
    ui = ui if isinstance(ui, dict) else {}
    final = body.get("final_json")
    final = final if isinstance(final, dict) else {}
    phase = ui.get("workflow_phase") or ui.get("phase")
    collected = body.get("collected")
    collected = collected if isinstance(collected, dict) else {}
    return (
        phase if isinstance(phase, str) and phase in PHASES else None,
        work_order_id(body.get("intent_id")) or work_order_id(final.get("intent_id"))
        or work_order_id(collected.get("intent_id")) or work_order_id(ui.get("intent_id")),
        draft_identity(body, collected, final),
    )


def measure_stage(stage, classify=None):
    """Measure actual work only during a trusted trial request."""
    def decorate(function):
        @wraps(function)
        def measured(*args, **kwargs):
            steps = _STEPS.get()
            if steps is None or len(steps) >= 50:
                return function(*args, **kwargs)
            started = perf_counter()
            try:
                result = function(*args, **kwargs)
            except Exception:
                steps.append((stage, "error", "exception", round((perf_counter() - started) * 1000, 2), timestamp()))
                raise
            elapsed = round((perf_counter() - started) * 1000, 2)
            try:
                classification = classify(result, *args) if classify else ("ok", None)
                if classification is not None:
                    steps.append((stage, *classification, elapsed, timestamp()))
            except Exception:
                LOGGER.warning("Could not classify measured trial step %s", stage)
            return result
        return measured
    return decorate


def classify_intent(result, *_args):
    plan = result.interaction_plan
    operation = plan.operation if plan else "NONE"
    if operation not in ROUTE_OPERATIONS:
        operation = "NONE"
    return ("attention" if operation == "CLARIFY" else "ok", operation)


def classify_validation(result, *_args):
    state = getattr(result, "admission_status", result.overall_status)
    if state == "validation_error":
        return "error", state
    if state in {"blocked_hard", "blocked_soft"}:
        return "blocked", state
    if state in {"pending_runtime_validation", "missing"}:
        return "attention", state
    return "ok", state if state in VALIDATION_STATES else None


def classify_confirmation(_result, manager, *_args):
    if manager.phase == "done":
        return "ok", "done"
    if manager.phase in PHASES:
        return "blocked", manager.phase
    return "attention", None


def classify_automatic_dispatch(result, *_args):
    if not result:
        return None
    state = result.get("state")
    return dispatch_outcome(state) if state in DISPATCH_STATES else ("error", "unknown_outcome")


class UsageEvent(NamedTuple):
    request_id: str
    recorded_at: str
    row_id: int | None


class TrialMetrics:
    def __init__(self, directory):
        self.path = Path(directory) / "usage.sqlite3"
        self.pending = self.path.parent / "usage_pending"

    @contextmanager
    def _write(self):
        fd = os.open(self.path, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        with closing(sqlite3.connect(self.path, timeout=0.15)) as db, db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS metrics (
                    id INTEGER PRIMARY KEY,
                    request_id TEXT,
                    stage TEXT NOT NULL,
                    outcome TEXT NOT NULL,
                    reason TEXT,
                    elapsed_ms REAL,
                    phase TEXT,
                    intent_id TEXT,
                    feedback_id TEXT,
                    draft_id TEXT,
                    recorded_at TEXT NOT NULL
                )
            """)
            yield db

    def start(self, request_id, stage):
        recorded_at = timestamp()
        try:
            with self._write() as db:
                row_id = db.execute("""
                    INSERT INTO metrics (request_id, stage, outcome, recorded_at) VALUES (?, ?, 'pending', ?)
                """, (request_id, stage, recorded_at)).lastrowid
        except (OSError, sqlite3.Error):
            LOGGER.warning("Trial usage start unavailable for %s", stage)
            row_id = None
        return UsageEvent(request_id, recorded_at, row_id)

    def finish(self, event, stage, status, body, elapsed_ms, reference=None):
        body = body if isinstance(body, dict) else {}
        outcome, reason = api_outcome(stage, status, body)
        phase, intent_id, draft_id = response_dimensions(body)
        intent_id = intent_id or work_order_id(reference)
        feedback_id = identifier(body.get("id")) if stage == "feedback" else None
        result = dict(event._asdict(), stage=stage, outcome=outcome, reason=reason, elapsed_ms=elapsed_ms,
                      phase=phase, intent_id=intent_id, feedback_id=feedback_id, draft_id=draft_id)
        try:
            self._complete(result)
        except (OSError, sqlite3.Error):
            # Keep only classified fields. Never stage the raw response or retry the business operation.
            try:
                if not REQUEST_ID.fullmatch(event.request_id):
                    raise ValueError("invalid request id")
                atomic_bytes(self.pending / f"{event.request_id}.json", json.dumps(result).encode())
            except (OSError, ValueError, TypeError):
                LOGGER.warning("Trial usage result unavailable for %s", stage)

    def _complete(self, result):
        with self._write() as db:
            updated = db.execute("""
                UPDATE metrics SET outcome=:outcome, reason=:reason, elapsed_ms=:elapsed_ms, phase=:phase,
                    intent_id=:intent_id, feedback_id=:feedback_id, draft_id=:draft_id
                WHERE id=:row_id AND request_id=:request_id AND stage=:stage AND outcome='pending'
            """, result)
            if not updated.rowcount:
                # Start may have failed, or a previous recovery committed before removing its file.
                db.execute("""
                    INSERT INTO metrics (request_id, stage, outcome, reason, elapsed_ms, phase, intent_id,
                                         feedback_id, draft_id, recorded_at)
                    SELECT :request_id, :stage, :outcome, :reason, :elapsed_ms, :phase, :intent_id,
                           :feedback_id, :draft_id, :recorded_at
                    WHERE NOT EXISTS (SELECT 1 FROM metrics WHERE request_id=:request_id AND stage=:stage)
                """, result)

    def recover(self, limit=50):
        for path in pending_batch(self.pending, limit):
            try:
                result = json.loads(path.read_bytes())
                if re.fullmatch(r"steps-[a-f0-9]{32}", path.stem):
                    self._store_steps(path.stem, result)
                    path.unlink(missing_ok=True)
                    continue
                if (not REQUEST_ID.fullmatch(path.stem) or not isinstance(result, dict)
                        or result.get("request_id") != path.stem or result.get("stage") not in STAGE_LABELS
                        or result.get("outcome") not in OUTCOME_LABELS or result["outcome"] == "pending"):
                    raise ValueError("invalid staged measurement")
                self._complete(result)
                path.unlink(missing_ok=True)
            except FileNotFoundError:
                continue
            except (ValueError, KeyError, TypeError, sqlite3.ProgrammingError):
                LOGGER.warning("Invalid staged trial usage result in %s", path.name)
            except OSError:
                LOGGER.warning("Could not read or remove staged usage file %s", path.name)
            except sqlite3.Error:
                # Bound the delay of a report request when the database is still locked.
                break

    def steps(self, request_id, steps, intent_id=None):
        if not steps:
            return
        batch_id = "steps-" + uuid4().hex
        result = dict(request_id=request_id, intent_id=work_order_id(intent_id), steps=list(steps))
        try:
            self._store_steps(batch_id, result)
        except (TypeError, ValueError):
            LOGGER.warning("Invalid trial measurements")
            return False
        except (OSError, sqlite3.Error):
            try:
                atomic_bytes(self.pending / (batch_id + ".json"), json.dumps(result).encode())
            except (OSError, TypeError, ValueError):
                LOGGER.warning("Trial step measurements unavailable")
                return False
        return True

    def _store_steps(self, batch_id, result):
        # Batch identity makes reprocessing idempotent without collapsing repeated model calls.
        rows = []
        for stage, outcome, reason, elapsed, at in result["steps"]:
            if stage not in STAGE_LABELS or outcome not in OUTCOME_LABELS:
                raise ValueError("Invalid trial measurement")
            rows.append((result["request_id"], stage, outcome, reason, elapsed,
                         work_order_id(result["intent_id"]), at))
        with self._write() as db:
            db.execute("CREATE TABLE IF NOT EXISTS measurement_batches (batch_id TEXT PRIMARY KEY)")
            if not db.execute("INSERT OR IGNORE INTO measurement_batches VALUES (?)", (batch_id,)).rowcount:
                return
            db.executemany("""
                INSERT INTO metrics (request_id, stage, outcome, reason, elapsed_ms, intent_id, recorded_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, rows)

    def browser(self, stage):
        outcome = "error" if stage not in {"workspace_open", "monitor_open"} else "ok"
        return self.steps(None, [(stage, outcome, None, None, timestamp())])

    def _read(self, sql, args=()):
        if not self.path.is_file():
            return []
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=0.15)) as db:
            db.row_factory = sqlite3.Row
            columns = {row["name"] for row in db.execute("PRAGMA table_info(metrics)")}
            draft_column = "draft_id" if "draft_id" in columns else "NULL AS draft_id"
            return [dict(row) for row in db.execute(sql.format(draft_column=draft_column), args)]

    def _with_commits(self, rows):
        # Resolve at read time so a late worker proof also repairs reports after restart.
        # Preserve transport outcome and latency separately from business completion.
        from src.trial_operations import operation_commits

        tracked = [row for row in rows if row["stage"] in {"conversation", "review", "dispatch"}]
        proofs, unavailable = operation_commits(self.path.parent, [row["request_id"] for row in tracked])
        for row in tracked:
            rid = row["request_id"]
            if rid in unavailable:
                row["evidence_unavailable"] = True
            proof = proofs.get(rid)
            if not proof or REQUEST_STAGES.get(proof.get("path")) != row["stage"]:
                continue
            if row["stage"] == "review":
                row.update(intent_id=proof["intent_id"], review_state=proof["review_state"],
                           acknowledged=proof["acknowledged"])
                continue
            if row["stage"] == "dispatch":
                row.update(intent_id=proof["intent_id"], dispatch_result=proof["state"])
                continue
            if proof.get("control_outcome"):
                row.update(control_outcome=proof["control_outcome"], action=proof["action"],
                           intent_id=proof["intent_id"])
            elif proof.get("outcome") == "archived" and row["outcome"] != "ok":
                row.update(business_outcome="archived", intent_id=proof["intent_id"], phase="done",
                           draft_id=proof.get("draft_id") or row["draft_id"])
            elif proof.get("business_outcome") in {"committed", "acknowledged", "rolled_back"}:
                row.update(business_outcome=proof["business_outcome"], phase=proof.get("phase"),
                           draft_id=proof.get("draft_id"), slot_version=proof.get("slot_version"))
        return rows

    def summary(self):
        totals = defaultdict(Counter)
        timings = defaultdict(list)
        phases = Counter()
        failures = Counter()
        draft_orders, ready_orders, reviewed_orders = set(), set(), set()
        counts = self._with_commits(self._read(
            "SELECT request_id, stage, outcome, reason, elapsed_ms, phase, intent_id, {draft_column} FROM metrics"
        ))
        for row in counts:
            stage, outcome = row["stage"], row["outcome"]
            totals[stage][outcome] += 1
            if row["elapsed_ms"] is not None:
                timings[stage].append(row["elapsed_ms"])
            if row["phase"] is not None:
                phases[row["phase"]] += 1
            order = row["intent_id"]
            draft = row["draft_id"] or order
            business = row.get("business_outcome")
            completed = business in {"archived", "committed", "acknowledged"} if business else outcome == "ok"
            if draft and stage == "conversation" and completed and not row.get("control_outcome"):
                draft_orders.add(draft)
                if row["phase"] in {"confirming", "done"}:
                    ready_orders.add(draft)
            if order and stage == "review" and (outcome == "ok" or row.get("review_state") == "ready"):
                reviewed_orders.add(order)
            if outcome in {"error", "blocked"}:
                failures[(stage, row["reason"] or outcome)] += 1
        stages = []
        for stage in STAGE_LABELS:
            values = sorted(timings[stage])
            stages.append(dict(stage=stage, count=totals[stage].total(), outcomes=dict(totals[stage]),
                               p50=values[math.ceil(len(values) * 0.50) - 1] if values else None,
                               p95=values[math.ceil(len(values) * 0.95) - 1] if values else None))
        return {
            "stages": stages, "phases": dict(phases),
            "draft_orders": len(draft_orders), "ready_orders": len(ready_orders),
            "reviewed_orders": len(reviewed_orders),
            "recovered_edits": sum(row.get("business_outcome") in {"committed", "acknowledged"}
                                   and row["outcome"] != "ok" for row in counts),
            "recovered_archives": sum(row.get("business_outcome") == "archived" for row in counts),
            "failures": [{"stage": stage, "reason": reason, "count": count}
                         for (stage, reason), count in failures.most_common()],
        }

    def evidence_requests(self):
        return {
            item["request_id"]: item["outcome"] for item in self._read("""
                SELECT request_id, outcome FROM metrics WHERE stage IN ('conversation', 'voice')
                AND (reason IS NULL OR reason != 'HTTP_413')
            """) if item["request_id"]
        }

    def recent(self, limit=80):
        return self._with_commits(self._read("""
            SELECT id, request_id, stage, outcome, reason, elapsed_ms, phase, intent_id, feedback_id, {draft_column}, recorded_at
            FROM metrics WHERE stage != 'due_scan' OR outcome = 'error' OR reason = 'reminder_created'
            ORDER BY recorded_at DESC, id DESC LIMIT ?
        """, (limit,)))
