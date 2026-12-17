"""Durable handoff records for authorized TaskIntent artifacts."""

from contextlib import closing, contextmanager
from datetime import datetime, timezone
import fcntl
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

from .id_sequence import validate_intent_id
from .review_schedule_index import enqueue_missing_archives, ensure_review_index, schedule_times, write_review_index


class DispatchStateError(RuntimeError):
    """The archived intent cannot safely enter the transport."""


class DispatchOutcomeUnknown(DispatchStateError):
    """Bytes may have been sent. A second send is unsafe."""


class DispatchArchiveUnconfirmed(DispatchStateError):
    """The final archive has no durable confirmation."""


class DispatchPreflightBlocked(DispatchStateError):
    """The task or its validation snapshot must be refreshed before sending."""


class ControlNotSent(DispatchPreflightBlocked):
    """A control instruction failed before its transport attempted to send."""


def intent_digest(intent: dict) -> str:
    canonical = json.dumps(intent, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(canonical.encode("utf-8")).hexdigest()


def _utc_time(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _now() -> str:
    return _utc_time(datetime.now(timezone.utc))


class DispatchJournal:
    def __init__(self, task_dir: Path):
        self.path = Path(task_dir) / ".dispatch.sqlite3"

    @contextmanager
    def _db(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA synchronous = FULL")
                db.execute("""
                    CREATE TABLE IF NOT EXISTS dispatch (
                        intent_id TEXT PRIMARY KEY, digest TEXT NOT NULL,
                        task_id INTEGER UNIQUE, task_type INTEGER, gateway TEXT,
                        state TEXT NOT NULL CHECK(state IN ('PENDING','SENDING','SENT','UNKNOWN','CONFIRMED')),
                        updated_at TEXT NOT NULL, error TEXT
                    )
                """)
                # A separate table preserves P3 receipts without trusting its legacy pending rows.
                db.execute("""
                    CREATE TABLE IF NOT EXISTS dispatch_archives (
                        intent_id TEXT PRIMARY KEY NOT NULL, digest TEXT NOT NULL
                    )
                """)
                db.execute("""
                    CREATE TABLE IF NOT EXISTS dispatch_execution (
                        intent_id TEXT PRIMARY KEY NOT NULL, control TEXT, risk_token TEXT
                    )
                """)
                db.execute("""
                    CREATE TABLE IF NOT EXISTS trial_plan_reviews (
                        intent_id TEXT PRIMARY KEY, review_id TEXT NOT NULL,
                        fingerprint TEXT NOT NULL, state TEXT NOT NULL, acknowledged INTEGER NOT NULL
                    )
                """)
                db.execute("""
                    CREATE TABLE IF NOT EXISTS dispatch_controls (
                        intent_id TEXT PRIMARY KEY NOT NULL, action TEXT NOT NULL,
                        outcome TEXT NOT NULL, command_id INTEGER
                    )
                """)
                db.execute("""
                    CREATE TABLE IF NOT EXISTS dispatch_send_attempts (
                        intent_id TEXT PRIMARY KEY NOT NULL, started_at TEXT NOT NULL
                    )
                """)
                db.execute("""
                    CREATE TABLE IF NOT EXISTS dispatch_attempt_evidence (
                        intent_id TEXT NOT NULL, started_at TEXT NOT NULL, task_id INTEGER NOT NULL,
                        gateway TEXT NOT NULL, evidence TEXT NOT NULL, PRIMARY KEY (intent_id, started_at)
                    )
                """)
                db.execute("""
                    CREATE TABLE IF NOT EXISTS dispatch_reviews (
                        review_id INTEGER PRIMARY KEY, intent_id TEXT NOT NULL, digest TEXT NOT NULL,
                        task_id INTEGER NOT NULL, task_type INTEGER NOT NULL, gateway TEXT NOT NULL,
                        attempt_token TEXT NOT NULL, attempt_started_at TEXT NOT NULL,
                        attempt_state TEXT NOT NULL, attempt_error TEXT,
                        operator TEXT NOT NULL, verdict TEXT NOT NULL, evidence TEXT NOT NULL,
                        reviewed_at TEXT NOT NULL, UNIQUE(intent_id, attempt_token, operator, verdict, evidence)
                    )
                """)
                db.execute("""
                    CREATE TABLE IF NOT EXISTS dispatch_retry_review (
                        intent_id TEXT PRIMARY KEY NOT NULL, review_id INTEGER NOT NULL UNIQUE
                    )
                """)
                db.execute("""
                    CREATE TABLE IF NOT EXISTS dispatch_control_reviews (
                        review_id INTEGER PRIMARY KEY, intent_id TEXT NOT NULL, action TEXT NOT NULL,
                        command_id INTEGER, gateway TEXT NOT NULL, verdict TEXT NOT NULL,
                        evidence TEXT NOT NULL, reviewed_at TEXT NOT NULL
                    )
                """)
                db.execute("""
                    CREATE TABLE IF NOT EXISTS execution_review_events (
                        event_id INTEGER PRIMARY KEY, intent_id TEXT NOT NULL, digest TEXT NOT NULL,
                        scheduled_for TEXT NOT NULL, expires_at TEXT, UNIQUE(intent_id, scheduled_for)
                    )
                """)
                yield db
        except sqlite3.Error as exc:
            raise DispatchStateError("无法安全读写下发记录，请检查任务目录") from exc

    @staticmethod
    def _fetch(db, intent_id: str) -> dict | None:
        row = db.execute("""
            SELECT dispatch.*, dispatch_archives.intent_id IS NOT NULL AS archive_confirmed
            FROM dispatch LEFT JOIN dispatch_archives USING (intent_id, digest)
            WHERE dispatch.intent_id = ?
        """, (intent_id,)).fetchone()
        return dict(row) if row is not None else None

    @staticmethod
    def _matching_record(db, intent: dict) -> dict:
        record = DispatchJournal._fetch(db, intent.get("intent_id"))
        if record is None:
            raise DispatchArchiveUnconfirmed("工单缺少可信的归档或下发记录，请先人工核查")
        if record["digest"] != intent_digest(intent):
            raise DispatchStateError("工单内容与已登记的下发记录不一致")
        return record

    def register_archived(self, intent: dict) -> None:
        """Record the archive only after the file and its directory have been synced."""
        intent_id = intent.get("intent_id")
        if not validate_intent_id(intent_id):
            raise DispatchStateError("下发登记要求有效的正式 intent_id")
        digest = intent_digest(intent)
        times = schedule_times(intent)
        with self._db() as db:
            ensure_review_index(db)
            db.execute("""
                INSERT INTO dispatch (intent_id, digest, state, updated_at)
                VALUES (?, ?, 'PENDING', ?) ON CONFLICT(intent_id) DO NOTHING
            """, (intent_id, digest, _now()))
            db.execute("""
                UPDATE dispatch SET digest = ?, updated_at = ?
                WHERE intent_id = ? AND state = 'PENDING' AND task_id IS NULL AND digest != ?
                  AND NOT EXISTS (
                    SELECT 1 FROM dispatch_archives WHERE dispatch_archives.intent_id = dispatch.intent_id
                  )
            """, (digest, _now(), intent_id, digest))
            record = self._matching_record(db, intent)
            if record["state"] != "PENDING" or record["task_id"] is not None:
                raise DispatchStateError("该编号已有下发记录，请先人工核查")
            db.execute("""
                INSERT INTO dispatch_archives (intent_id, digest)
                VALUES (?, ?) ON CONFLICT(intent_id) DO NOTHING
            """, (intent_id, digest))
            if not self._matching_record(db, intent)["archive_confirmed"]:
                raise DispatchArchiveUnconfirmed("工单归档确认与已登记内容不一致，请先人工核查")
            write_review_index(db, [(intent_id, digest, *times)])

    def get(self, intent: dict) -> dict | None:
        if not self.path.exists():
            return None
        with self._db() as db:
            if self._fetch(db, intent.get("intent_id")) is None:
                return None
            return self._matching_record(db, intent)

    @staticmethod
    def _retry_review(db, intent_id):
        return db.execute("""
            SELECT r.* FROM dispatch_retry_review AS retry JOIN dispatch_reviews AS r USING (review_id)
            WHERE retry.intent_id = ?
        """, (intent_id,)).fetchone()

    @staticmethod
    def _retry_token(review):
        return intent_digest({"retry_review": review["review_id"], "digest": review["digest"],
                              "gateway": review["gateway"], "previous_task_id": review["task_id"]})

    def _check_retry_review(self, db, intent_id, gateway, retry_token):
        review = self._retry_review(db, intent_id)
        if review and (gateway != review["gateway"] or retry_token != self._retry_token(review)):
            raise DispatchPreflightBlocked("核销后的下发须在原网关独立确认并重新准入")
        if review is None and retry_token is not None:
            raise DispatchPreflightBlocked("下发重试确认已失效，请重新查看工单")
        return review

    def reserve(self, intent: dict, task_type: int, generate_id, *, gateway=None, retry_token=None) -> dict:
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            record = self._matching_record(db, intent)
            if record["state"] == "PENDING" and not record["archive_confirmed"]:
                raise DispatchArchiveUnconfirmed("工单缺少可信的归档确认，请先人工核查")
            retry = (self._check_retry_review(db, record["intent_id"], gateway, retry_token)
                     if record["state"] == "PENDING" else None)
            if record["task_id"] is None or (retry and record["task_id"] == retry["task_id"]):
                task_id = generate_id()
                if db.execute("SELECT 1 FROM dispatch_reviews WHERE task_id = ?", (task_id,)).fetchone():
                    raise DispatchPreflightBlocked("重新下发必须使用未核销过的新 ROS 编号")
                db.execute("UPDATE dispatch SET task_id = ?, task_type = ?, updated_at = ? WHERE intent_id = ?",
                           (task_id, task_type, _now(), record["intent_id"]))
                record.update(task_id=task_id, task_type=task_type)
            return record

    def begin(self, intent_id: str, gateway: str, *, risk_token: str | None = None, retry_token=None) -> None:
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            self._check_retry_review(db, intent_id, gateway, retry_token)
            execution = db.execute("SELECT control, risk_token FROM dispatch_execution WHERE intent_id = ?", (intent_id,)).fetchone()
            if execution is not None and execution["control"] in {"pause", "cancel", "stop", "abort"}:
                raise DispatchPreflightBlocked("该工单存在暂停或撤销记录，已拦截下发")
            if risk_token is not None and (execution is None or execution["risk_token"] != risk_token):
                raise DispatchPreflightBlocked("执行风险确认已变化，请重新复检")
            started_at = _now()
            changed = db.execute("""
                UPDATE dispatch SET state = 'SENDING', gateway = ?, updated_at = ?, error = NULL
                WHERE intent_id = ? AND state = 'PENDING' AND task_id IS NOT NULL
                  AND EXISTS (
                    SELECT 1 FROM dispatch_archives
                    WHERE dispatch_archives.intent_id = dispatch.intent_id AND dispatch_archives.digest = dispatch.digest
                  )
            """, (gateway, started_at, intent_id)).rowcount
            if changed != 1:
                raise DispatchOutcomeUnknown("另一进程已取得下发权，请查询现有任务状态")
            db.execute("""
                INSERT INTO dispatch_send_attempts VALUES (?, ?)
                ON CONFLICT(intent_id) DO UPDATE SET started_at = excluded.started_at
            """, (intent_id, started_at))

    def record_attempt_evidence(self, intent_id, evidence):
        payload = json.dumps(evidence, ensure_ascii=False, allow_nan=False, sort_keys=True)
        with self._db() as db:
            changed = db.execute("""
                INSERT INTO dispatch_attempt_evidence (intent_id, started_at, task_id, gateway, evidence)
                SELECT d.intent_id, a.started_at, d.task_id, d.gateway, ?
                FROM dispatch d JOIN dispatch_send_attempts a USING (intent_id)
                WHERE d.intent_id = ? AND d.state = 'SENDING'
            """, (payload, intent_id)).rowcount
            if changed != 1:
                raise DispatchPreflightBlocked("无法保存此下发尝试的现场证据")

    def release_unsent_claim(self, intent_id: str, error: str) -> None:
        """Release only a claim whose callback failed before writing any bytes."""
        with self._db() as db:
            changed = db.execute("""
                UPDATE dispatch SET state = 'PENDING', gateway = NULL, error = ?, updated_at = ?
                WHERE intent_id = ? AND state = 'SENDING'
            """, (error, _now(), intent_id)).rowcount
            if changed != 1:
                raise DispatchOutcomeUnknown("下发状态已变化，请核对原网关回执")
            db.execute("DELETE FROM dispatch_send_attempts WHERE intent_id = ?", (intent_id,))

    def execution_record(self, intent: dict) -> dict:
        with self._db() as db:
            self._matching_record(db, intent)
            record = db.execute("SELECT control, risk_token FROM dispatch_execution WHERE intent_id = ?",
                                (intent["intent_id"],)).fetchone()
            return dict(record) if record is not None else {}

    def plan_review(self, intent):
        """The last explicit trial review, never an approval inferred from a GET."""
        with self._db() as db:
            self._matching_record(db, intent)
            row = db.execute("SELECT * FROM trial_plan_reviews WHERE intent_id=?",
                             (intent["intent_id"],)).fetchone()
            return dict(row) if row else None

    def save_plan_review(self, intent, fingerprint, risk, *, acknowledge=False, expected=None):
        """Bind a risk decision to one review generation and replace both atomically."""
        order = intent["intent_id"]
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            self._check_pending_archive(db, intent)
            if db.execute("SELECT 1 FROM dispatch_execution WHERE intent_id=? AND control IS NOT NULL",
                          (order,)).fetchone():
                raise DispatchPreflightBlocked("工单已暂停或撤销，无法复检")
            if acknowledge:
                prior = db.execute("SELECT * FROM trial_plan_reviews WHERE intent_id=?", (order,)).fetchone()
                if (not risk or not prior or prior["state"] != "needs_ack"
                        or prior["review_id"] != expected or prior["fingerprint"] != fingerprint):
                    raise DispatchPreflightBlocked("告警依据或复检版本已变化，请重新复检")
            row = dict(intent_id=order, review_id=uuid4().hex, fingerprint=fingerprint,
                       state="needs_ack" if risk and not acknowledge else "ready", acknowledged=acknowledge)
            db.execute("""INSERT OR REPLACE INTO trial_plan_reviews
                          (intent_id, review_id, fingerprint, state, acknowledged)
                          VALUES (:intent_id,:review_id,:fingerprint,:state,:acknowledged)""", row)
            db.execute("""INSERT INTO dispatch_execution (intent_id,risk_token) VALUES (?,?)
                          ON CONFLICT(intent_id) DO UPDATE SET risk_token=excluded.risk_token""",
                       (order, risk if acknowledge else None))
        return row

    def acknowledge_risk(self, intent: dict, risk_token: str) -> None:
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            self._check_pending_archive(db, intent)
            db.execute("""
                INSERT INTO dispatch_execution (intent_id, risk_token) VALUES (?, ?)
                ON CONFLICT(intent_id) DO UPDATE SET risk_token = excluded.risk_token
            """, (intent["intent_id"], risk_token))

    def control_pending(self, intent: dict, action: str) -> None:
        if action not in {"pause", "cancel", "stop", "abort", "resume"}:
            raise ValueError("不支持的执行控制动作")
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            self._check_pending_archive(db, intent)
            current = db.execute("SELECT control FROM dispatch_execution WHERE intent_id = ?",
                                 (intent["intent_id"],)).fetchone()
            if current and current["control"] in {"cancel", "stop", "abort"}:
                if current["control"] == action:
                    return
                raise DispatchPreflightBlocked("该工单已撤销")
            if action == "resume" and (current is None or current["control"] != "pause"):
                raise DispatchPreflightBlocked("仅可恢复已暂停的待发工单")
            db.execute("""
                INSERT INTO dispatch_execution (intent_id, control) VALUES (?, ?)
                ON CONFLICT(intent_id) DO UPDATE SET control = excluded.control, risk_token = NULL
            """, (intent["intent_id"], None if action == "resume" else action))
            db.execute("DELETE FROM trial_plan_reviews WHERE intent_id=?", (intent["intent_id"],))

    @contextmanager
    def control_guard(self, intent: dict):
        intent_id = intent.get("intent_id")
        if not validate_intent_id(intent_id):
            raise DispatchStateError("执行控制需要正式工单编号")
        locks = self.path.parent / ".dispatch-control-locks"
        locks.mkdir(mode=0o700, exist_ok=True)
        with (locks / intent_id).open("a") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            yield

    @contextmanager
    def send_guard(self, intent, *, review=False):
        intent_id = intent.get("intent_id")
        if not validate_intent_id(intent_id):
            raise DispatchStateError("下发和核销要求正式工单编号")
        locks = self.path.parent / ".dispatch-send-locks"
        locks.mkdir(mode=0o700, exist_ok=True)
        with (locks / intent_id).open("a") as handle:
            try:
                fcntl.flock(handle.fileno(), (fcntl.LOCK_EX if review else fcntl.LOCK_SH) | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise DispatchPreflightBlocked("工单的下发或核销正在进行，请稍后核对") from exc
            yield

    def control_record(self, intent: dict) -> dict | None:
        with self._db() as db:
            self._matching_record(db, intent)
            row = db.execute("SELECT * FROM dispatch_controls WHERE intent_id = ?",
                             (intent["intent_id"],)).fetchone()
            return dict(row) if row is not None else None

    def begin_control(self, intent: dict, action: str, command_id: int) -> None:
        """Persist the command ID immediately before the first write attempt."""
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            record = self._matching_record(db, intent)
            if record["state"] not in {"SENT", "CONFIRMED"} or not record["task_id"]:
                raise DispatchPreflightBlocked("无法核验待控制任务的 ROS 编号")
            db.execute("""
                INSERT INTO dispatch_controls VALUES (?, ?, 'sending', ?)
                ON CONFLICT(intent_id) DO UPDATE SET action = excluded.action,
                    outcome = excluded.outcome, command_id = excluded.command_id
            """, (intent["intent_id"], action, command_id))

    def finish_control(self, intent: dict, outcome: str, command_id: int | None = None) -> None:
        with self._db() as db:
            db.execute("UPDATE dispatch_controls SET outcome = ?, command_id = ? "
                       "WHERE intent_id = ? AND outcome = 'sending'", (outcome, command_id, intent["intent_id"]))

    def reconcile_control(self, intent: dict, gateway: str, verdict: str, evidence: str, expected_token: str) -> dict:
        if verdict not in {"applied", "not_applied"} or not 8 <= len(evidence.strip()) <= 400:
            raise ValueError("请提供明确的执行结果及 8 到 400 字的核对依据")
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            archived = self._matching_record(db, intent)
            record = db.execute("SELECT * FROM dispatch_controls WHERE intent_id = ?",
                                (intent["intent_id"],)).fetchone()
            if archived["gateway"] != gateway or record is None or record["outcome"] not in {"sending", "unknown"}:
                raise DispatchPreflightBlocked("工单没有需要核对的原网关控制记录")
            if intent_digest(dict(record)) != expected_token:
                raise DispatchPreflightBlocked("待核对的控制记录已变化，请重新查看")
            cursor = db.execute("""
                INSERT INTO dispatch_control_reviews
                    (intent_id, action, command_id, gateway, verdict, evidence, reviewed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (intent["intent_id"], record["action"], record["command_id"], gateway, verdict, evidence, _now()))
            outcome = "confirmed" if verdict == "applied" else "not_applied"
            db.execute("UPDATE dispatch_controls SET outcome = ? WHERE intent_id = ?",
                       (outcome, intent["intent_id"]))
            return {"action": record["action"], "outcome": outcome,
                    "cmd_task_id": record["command_id"], "review_id": cursor.lastrowid}

    @staticmethod
    def _dispatch_attempt(db, record):
        attempt = db.execute("SELECT started_at FROM dispatch_send_attempts WHERE intent_id = ?",
                             (record["intent_id"],)).fetchone()
        if not record["archive_confirmed"] or not record["gateway"] or record["task_id"] is None or not attempt:
            return None
        return {key: record[key] for key in ("intent_id", "digest", "task_id", "task_type", "gateway")} | dict(attempt)

    def dispatch_review_status(self, intent):
        with self._db() as db:
            record = self._matching_record(db, intent)
            info = {}
            if record["state"] in {"SENDING", "UNKNOWN"} and (attempt := self._dispatch_attempt(db, record)):
                info["verification"] = {"gateway": attempt["gateway"], "task_id": attempt["task_id"],
                                        "started_at": attempt["started_at"], "token": intent_digest(attempt)}
            retry = self._retry_review(db, record["intent_id"])
            if record["state"] == "PENDING" and retry:
                info["retry_token"] = self._retry_token(retry)
            info["reviews"] = [dict(row) for row in db.execute("""
                SELECT review_id, task_id, gateway, attempt_started_at, attempt_state, attempt_error,
                       operator, verdict, evidence, reviewed_at
                FROM dispatch_reviews WHERE intent_id = ? ORDER BY review_id DESC LIMIT 20
            """, (record["intent_id"],))]
            return info

    def review_dispatch_result(self, intent, gateway, verdict, operator, evidence, expected_token):
        if (verdict not in ("received", "not_received", "indeterminate")
                or not isinstance(operator, str) or not 1 <= len(operator.strip()) <= 80
                or not isinstance(evidence, str) or not 8 <= len(evidence.strip()) <= 400
                or not isinstance(expected_token, str)):
            raise ValueError("请填写核销结果、核对人及 8 到 400 字的端侧证据")
        operator, evidence = operator.strip(), evidence.strip()
        with self.send_guard(intent, review=True), self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            record = self._matching_record(db, intent)
            intent_id = record["intent_id"]
            existing = db.execute("""
                SELECT review_id FROM dispatch_reviews WHERE intent_id = ? AND attempt_token = ?
                AND operator = ? AND verdict = ? AND evidence = ? AND gateway = ?
            """, (intent_id, expected_token, operator, verdict, evidence, gateway)).fetchone()
            if existing is not None:
                return {"review_id": existing["review_id"], "dispatch_state": record["state"], "duplicate": True}
            attempt = self._dispatch_attempt(db, record)
            if (record["state"] not in {"SENDING", "UNKNOWN"} or attempt is None
                    or attempt["gateway"] != gateway or intent_digest(attempt) != expected_token):
                raise DispatchPreflightBlocked("原网关的待核销下发记录不存在或已变化")
            reviewed_at = _now()
            cursor = db.execute("""
                INSERT INTO dispatch_reviews (intent_id, digest, task_id, task_type, gateway, attempt_token,
                                              attempt_started_at, attempt_state, attempt_error,
                                              operator, verdict, evidence, reviewed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (intent_id, attempt["digest"], attempt["task_id"], attempt["task_type"], gateway,
                  expected_token, attempt["started_at"], record["state"], record["error"],
                  operator, verdict, evidence, reviewed_at))
            review_id = cursor.lastrowid
            state = {"received": "CONFIRMED", "not_received": "PENDING", "indeterminate": "UNKNOWN"}[verdict]
            db.execute("UPDATE dispatch SET state = ?, updated_at = ?, error = ? WHERE intent_id = ?",
                       (state, reviewed_at, record["error"] if state == "UNKNOWN" else None, intent_id))
            if verdict == "not_received":
                db.execute("""
                    INSERT INTO dispatch_retry_review VALUES (?, ?)
                    ON CONFLICT(intent_id) DO UPDATE SET review_id = excluded.review_id
                """, (intent_id, review_id))
            return {"review_id": review_id, "dispatch_state": state, "duplicate": False}

    def _check_pending_archive(self, db, intent: dict) -> None:
        record = self._matching_record(db, intent)
        if not record["archive_confirmed"] or record["state"] != "PENDING":
            raise DispatchPreflightBlocked("工单归档或待发状态无法确认")

    def note_preflight_failure(self, intent_id: str, error: str) -> None:
        with self._db() as db:
            db.execute("UPDATE dispatch SET error = ?, updated_at = ? WHERE intent_id = ? AND state = 'PENDING'",
                       (error, _now(), intent_id))

    def finish(self, intent_id: str, *, sent: bool, error: str | None = None) -> None:
        with self._db() as db:
            db.execute("""
                UPDATE dispatch SET state = ?, error = ?, updated_at = ?
                WHERE intent_id = ? AND state = 'SENDING'
            """, ("SENT" if sent else "UNKNOWN", error, _now(), intent_id))

    def reconcile(self, gateway: str, observed_tasks: list[tuple[int, int]], *, received_at: str) -> None:
        if not self.path.exists() or not observed_tasks:
            return
        observed_at = datetime.fromisoformat(received_at).astimezone(timezone.utc).isoformat(timespec="microseconds")
        with self._db() as db:
            db.executemany("""
                UPDATE dispatch SET state = 'CONFIRMED', task_id = ?, gateway = ?, updated_at = ?, error = NULL
                WHERE state = 'PENDING' AND intent_id IN (
                    SELECT r.intent_id FROM dispatch_retry_review AS retry JOIN dispatch_reviews AS r USING (review_id)
                    WHERE r.gateway = ? AND r.task_id = ? AND r.task_type = ? AND ? >= r.attempt_started_at
                )
            """, [(task_id, gateway, _now(), gateway, task_id, task_type, observed_at)
                  for task_id, task_type in observed_tasks])
            db.executemany("""
                UPDATE dispatch SET state = 'CONFIRMED', updated_at = ?, error = NULL
                WHERE gateway = ? AND task_id = ? AND task_type = ? AND state IN ('SENDING','SENT','UNKNOWN')
                  AND ? >= COALESCE(
                    (SELECT started_at FROM dispatch_send_attempts WHERE intent_id = dispatch.intent_id), updated_at)
            """, [(_now(), gateway, task_id, task_type, observed_at) for task_id, task_type in observed_tasks])

    def review_candidates(self) -> list[str]:
        """Unindexed reference scan for comparing the index to existing archives."""
        if not self.path.exists():
            return []
        with self._db() as db:
            return [row["intent_id"] for row in db.execute("""
                SELECT d.intent_id FROM dispatch AS d
                JOIN dispatch_archives AS a USING (intent_id, digest)
                LEFT JOIN dispatch_execution AS x USING (intent_id)
                WHERE d.state = 'PENDING' AND x.control IS NULL
                  AND NOT EXISTS (
                    SELECT 1 FROM execution_review_events AS e
                    WHERE e.intent_id = d.intent_id AND e.digest = d.digest
                  )
                ORDER BY d.intent_id
            """)]

    def review_index_batch(self, now: datetime, *, limit: int) -> list[tuple[str, str]]:
        if not self.path.exists():
            return []
        with self._db() as db:
            ensure_review_index(db)
            return [tuple(row) for row in db.execute("""
                SELECT q.intent_id, q.digest FROM execution_review_index_queue AS q
                JOIN dispatch_archives USING (intent_id, digest)
                WHERE q.retry_at <= ? ORDER BY q.retry_at, q.intent_id LIMIT ?
            """, (_utc_time(now), limit))]

    def complete_review_index_batch(self, entries, retry_later, retry_at: datetime) -> None:
        with self._db() as db:
            write_review_index(db, entries)
            db.executemany("""
                UPDATE execution_review_index_queue SET retry_at = ? WHERE intent_id = ? AND digest = ?
            """, [(_utc_time(retry_at), intent_id, digest) for intent_id, digest in retry_later])

    def reset_review_index(self) -> None:
        if not self.path.exists():
            return
        with self._db() as db:
            ensure_review_index(db, repair=True)
            db.execute("DELETE FROM execution_review_schedule")
            db.execute("DELETE FROM execution_review_index_queue")
            enqueue_missing_archives(db)

    def indexed_review_candidates(self, now: datetime) -> list[str]:
        if not self.path.exists():
            return []
        current = _utc_time(now)
        with self._db() as db:
            ensure_review_index(db)
            return [row["intent_id"] for row in db.execute("""
                SELECT s.intent_id FROM execution_review_schedule AS s
                JOIN dispatch AS d USING (intent_id, digest)
                JOIN dispatch_archives AS a USING (intent_id, digest)
                LEFT JOIN dispatch_execution AS x USING (intent_id)
                WHERE s.scheduled_for <= ? AND (s.expires_at IS NULL OR s.expires_at > ?)
                  AND d.state = 'PENDING' AND x.control IS NULL
                  AND NOT EXISTS (
                    SELECT 1 FROM execution_review_events AS e
                    WHERE e.intent_id = s.intent_id AND e.digest = s.digest
                  )
                ORDER BY s.intent_id
            """, (current, current))]

    def record_review_due(self, intent: dict, scheduled_for: datetime, expires_at: datetime | None) -> bool:
        """Recheck eligibility and enqueue the event atomically across processes."""
        with self._db() as db:
            result = db.execute("""
                INSERT INTO execution_review_events (intent_id, digest, scheduled_for, expires_at)
                SELECT d.intent_id, d.digest, ?, ? FROM dispatch AS d
                JOIN dispatch_archives AS a USING (intent_id, digest)
                LEFT JOIN dispatch_execution AS x USING (intent_id)
                WHERE d.intent_id = ? AND d.digest = ? AND d.state = 'PENDING' AND x.control IS NULL
                ON CONFLICT(intent_id, scheduled_for) DO NOTHING
            """, (_utc_time(scheduled_for), _utc_time(expires_at) if expires_at else None,
                  intent["intent_id"], intent_digest(intent)))
            return result.rowcount == 1

    def review_events(self, now: datetime, *, after_id: int = 0, limit: int = 100) -> list[dict]:
        """Read reminders that still refer to due and actionable archived work."""
        if not self.path.exists():
            return []
        current = _utc_time(now)
        with self._db() as db:
            return [dict(row) for row in db.execute("""
                SELECT e.event_id, e.intent_id, e.scheduled_for FROM execution_review_events AS e
                JOIN dispatch AS d USING (intent_id, digest)
                JOIN dispatch_archives AS a USING (intent_id, digest)
                LEFT JOIN dispatch_execution AS x USING (intent_id)
                WHERE e.event_id > ? AND e.scheduled_for <= ? AND (e.expires_at IS NULL OR e.expires_at > ?)
                  AND d.state = 'PENDING' AND x.control IS NULL
                ORDER BY e.event_id LIMIT ?
            """, (after_id, current, current, limit))]

    def trial_attempt(self, intent_id, task_id=None, started_at=None):
        """Read only evidence for this attempt, even after a reviewed retry."""
        if not self.path.is_file():
            return None
        with closing(sqlite3.connect(self.path.absolute().as_uri() + "?mode=ro", uri=True, timeout=0.15)) as db:
            db.row_factory = sqlite3.Row
            row = db.execute("""
                SELECT d.task_id, s.started_at, d.state
                FROM dispatch d JOIN dispatch_archives a USING (intent_id, digest)
                JOIN dispatch_send_attempts s USING (intent_id)
                WHERE d.intent_id=? AND d.state IN ('SENDING','UNKNOWN','SENT','CONFIRMED')
            """, (intent_id,)).fetchone()
            if (row and (task_id is None or row["task_id"] == task_id)
                    and (started_at is None or row["started_at"] == started_at)):
                return dict(row)
            if task_id is not None and started_at:
                review = db.execute("""
                    SELECT verdict FROM dispatch_reviews WHERE intent_id=? AND task_id=? AND attempt_started_at=?
                    ORDER BY review_id DESC LIMIT 1
                """, (intent_id, task_id, started_at)).fetchone()
                if review:
                    state = {"received": "CONFIRMED", "not_received": "NOT_RECEIVED"}.get(review[0], "UNKNOWN")
                    return dict(task_id=task_id, started_at=started_at, state=state)
        return None

    def trial_outcomes(self, limit: int = 80) -> dict:
        """Read durable trial milestones without consulting live ROS or changing queue state."""
        empty = {"archives": 0, "reminders": 0, "reminded_orders": 0, "attempted_orders": 0,
                 "states": {}, "orders": []}
        if not self.path.is_file():
            return empty
        with closing(sqlite3.connect(self.path.absolute().as_uri() + "?mode=ro", uri=True, timeout=0.15)) as db:
            db.row_factory = sqlite3.Row
            tables = {row["name"] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            required = {"dispatch", "dispatch_archives", "dispatch_send_attempts", "execution_review_events"}
            if not required.issubset(tables):
                return empty
            states = {
                row["state"]: row["count"] for row in db.execute("""
                    SELECT d.state, COUNT(*) AS count FROM dispatch AS d
                    JOIN dispatch_archives AS a USING (intent_id, digest) GROUP BY d.state
                """)
            }
            reminders, reminded_orders = db.execute(
                "SELECT COUNT(*), COUNT(DISTINCT intent_id) FROM execution_review_events"
            ).fetchone()
            attempted = db.execute("""
                SELECT COUNT(*) FROM dispatch_send_attempts AS s
                JOIN dispatch_archives AS a USING (intent_id)
            """).fetchone()[0]
            orders = [dict(row) for row in db.execute("""
                SELECT d.intent_id, d.state, d.updated_at, s.started_at,
                       (SELECT MAX(e.scheduled_for) FROM execution_review_events AS e
                        WHERE e.intent_id = d.intent_id AND e.digest = d.digest) AS reminder_due_at
                FROM dispatch AS d
                JOIN dispatch_archives AS a USING (intent_id, digest)
                LEFT JOIN dispatch_send_attempts AS s USING (intent_id)
                ORDER BY d.updated_at DESC LIMIT ?
            """, (limit,))]
        for order in orders:
            order["receipt_ms"] = None
            if order["state"] == "CONFIRMED" and order["started_at"]:
                elapsed = datetime.fromisoformat(order["updated_at"]) - datetime.fromisoformat(order["started_at"])
                if elapsed.total_seconds() >= 0:
                    order["receipt_ms"] = round(elapsed.total_seconds() * 1000, 2)
        return {"archives": sum(states.values()), "reminders": reminders, "reminded_orders": reminded_orders,
                "attempted_orders": attempted, "states": states, "orders": orders}

    def records(self, *, gateway: str | None = None, limit: int = 200) -> list[dict]:
        if not self.path.exists():
            return []
        with self._db() as db:
            return [dict(row) for row in db.execute("""
                SELECT * FROM dispatch WHERE task_id IS NOT NULL AND (? IS NULL OR gateway = ?)
                ORDER BY task_id DESC LIMIT ?
            """, (gateway, gateway, limit))]
