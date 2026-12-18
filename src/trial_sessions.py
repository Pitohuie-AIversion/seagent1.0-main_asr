"""One active tester, with independent link and trial lifetimes."""

from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
import hmac
import json
import logging
from pathlib import Path
import re
import secrets
from threading import RLock
import time

from src.history_manager import recover_history
from src.trial_runtime import TrialRuntime, browser_lock


MAX_MINUTES = 24 * 60
RECOVERY_MINUTES = 10
FEEDBACK_GRACE_SECONDS = 5 * 60
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}\Z")
LOGGER = logging.getLogger(__name__)


def token_matches(left, right):
    return (isinstance(left, str) and isinstance(right, str) and TOKEN.fullmatch(left) is not None
            and TOKEN.fullmatch(right) is not None and hmac.compare_digest(left, right))


class TrialError(ValueError):
    def __init__(self, message: str, status: int):
        super().__init__(message)
        self.status = status


class SessionChanged(TrialError):
    def __init__(self):
        super().__init__("会话已切换，请核对最新会话后重试。", 409)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class TrialRound:
    id: str
    directory: Path
    runtime: TrialRuntime
    claim_token: str | None
    duration_minutes: int
    claim_deadline: float
    created_at: datetime
    claim_expires_at: datetime
    status: str = "waiting"
    lease: str | None = None
    claimed_at: datetime | None = None
    deadline: float | None = None
    ends_at: datetime | None = None
    ended_at: datetime | None = None
    reason: str | None = None
    browser: str | None = None
    accepted_token: str | None = None
    recovery_token: str | None = None
    recovery_deadline: float | None = None
    recovery_id: str | None = None
    last_extension: tuple[str, str, int] | None = None
    session_id: str | None = None
    session_epoch: int = 0
    browser_generation: int = 0
    summary_pending: bool = False
    pending_reset_id: str | None = None
    pending_reset_version: int | None = None
    revision: int = 0
    last_management: tuple | None = None
    first_turn_id: str | None = None
    last_reset: tuple[str, str | None, str | None] | None = None
    feedback_key: bytes = field(default_factory=lambda: secrets.token_bytes(32))

    @property
    def entry(self):
        return f"/trial/{self.id}/proxy/{self.runtime.port}/"

    def summary(self):
        def stamp(value):
            return value.isoformat() if value else None

        return {
            "id": self.id,
            "revision": self.revision,
            "browser_generation": self.browser_generation,
            "status": self.status,
            "duration_minutes": self.duration_minutes,
            "recovery_id": self.recovery_id,
            "created_at": stamp(self.created_at),
            "claim_expires_at": stamp(self.claim_expires_at),
            "claimed_at": stamp(self.claimed_at),
            "ends_at": stamp(self.ends_at),
            "ended_at": stamp(self.ended_at),
            "reason": self.reason,
        }


class SessionSelection:
    """Shared version and replay rules for a selected conversation."""

    @contextmanager
    def _selection(self, trial):
        with self._lock:
            yield self._require_current(trial.id)

    def session_snapshot(self, trial):
        with self._selection(trial) as current:
            return current.session_id, current.session_epoch, current.pending_reset_id

    def check_reset(self, trial, previous, operation, epoch, preserve_return, version=None):
        """Reject stale resets before forwarding a destructive request to the worker."""
        with self._selection(trial) as current:
            last = current.last_reset
            if operation and last and last[:2] == (operation, previous) and last[2] == current.session_id:
                return
            if epoch != current.session_epoch or (operation and current.session_id != previous):
                raise SessionChanged()
            if current.pending_reset_id and (current.pending_reset_id != operation
                                             or current.pending_reset_version != version):
                raise SessionChanged()
            if previous and preserve_return and isinstance(operation, str) and re.fullmatch(r"[a-f0-9]{32}", operation):
                # Retain the operation across a lost worker response and browser reload.
                current.pending_reset_id = operation
                current.pending_reset_version = version

    def reject_reset(self, trial, operation, epoch):
        """Release only a reset known to have failed before any session was removed."""
        with self._selection(trial) as current:
            if current.session_epoch == epoch and current.pending_reset_id == operation:
                current.pending_reset_id = None
                current.pending_reset_version = None

    def remember_reset(self, trial, previous, replacement, operation, epoch):
        with self._selection(trial) as current:
            if operation and current.last_reset == (operation, previous, replacement):
                if current.session_id != replacement:
                    raise SessionChanged()
                return current.session_epoch
            # Even an empty selection is a precondition: first chat retains the epoch.
            if (epoch != current.session_epoch or (operation and current.session_id != previous)
                    or (current.pending_reset_id and current.pending_reset_id != operation)):
                raise SessionChanged()
            current.session_id = replacement
            current.pending_reset_id = None
            current.pending_reset_version = None
            current.first_turn_id = None
            current.session_epoch += 1
            current.last_reset = (operation, previous, replacement) if operation else None
            return current.session_epoch

    def remember_session(self, trial, session_id, epoch, previous, first_turn_id=None):
        with self._selection(trial) as current:
            if (current.session_epoch != epoch or current.session_id != previous
                    or (current.pending_reset_id and previous != session_id)):
                raise SessionChanged()
            # A pending reset blocks reselection, not the receipt of an existing draft.
            if previous != session_id:
                # The first turn can be retried before the browser learns its session id.
                if previous is not None:
                    current.session_epoch += 1
                current.first_turn_id = first_turn_id if previous is None else None
                current.last_reset = None
                current.session_id = session_id
            return current.session_epoch


class TrialRounds(SessionSelection):
    def __init__(self, root: Path, *, runtime_factory=TrialRuntime,
                 clock=time.monotonic, wall_clock=utc_now):
        self.root = root
        self.runtime_factory = runtime_factory
        self.clock = clock
        self.wall_clock = wall_clock
        self._lock = RLock()
        self._latest: TrialRound | None = None
        self._feedback_grace = {}
        self._pending_ends: dict[str, dict] = {}
        self._close_interrupted_rounds()

    @staticmethod
    def _persist(directory: Path, summary: dict):
        TrialRounds._write_summary(directory / "trial.json", summary)

    @staticmethod
    def _write_summary(path, summary):
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(path)

    def _save_end(self, directory, summary):
        trial_id = directory.name
        marker = directory / "trial.end.json"
        try:
            self._persist(directory, summary)
        except OSError:
            if trial_id not in self._pending_ends:
                LOGGER.exception("Trial ended, metadata write pending for %s", trial_id)
                self._pending_ends[trial_id] = summary
                try:
                    self._write_summary(marker, summary)
                except OSError:
                    LOGGER.exception("Trial end retained in memory only for %s", trial_id)
            return
        self._pending_ends.pop(trial_id, None)
        try:
            marker.unlink(missing_ok=True)
        except OSError:
            LOGGER.warning("Could not remove obsolete trial end marker for %s", trial_id)

    def _retry_ends(self):
        for trial_id, summary in list(self._pending_ends.items()):
            self._save_end(self.root / trial_id, summary)

    def _summary(self, trial):
        summary = trial.summary()
        if trial.id in self._pending_ends or trial.summary_pending:
            summary["summary_pending"] = True
        return summary

    def report_summary(self, trial_id):
        with self._lock:
            if self._latest and self._latest.id == trial_id:
                self._current()
                return self._summary(self._latest)
            if trial_id in self._pending_ends:
                return dict(self._pending_ends[trial_id], summary_pending=True)
            return json.loads((self.root / trial_id / "trial.json").read_text(encoding="utf-8"))

    def _close_interrupted_rounds(self):
        for path in self.root.glob("*/trial.json"):
            if not re.fullmatch(r"[a-f0-9]{16}", path.parent.name):
                continue
            try:
                summary = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(summary, dict) or "status" not in summary:
                    raise ValueError("invalid trial metadata")
            except (OSError, ValueError):
                LOGGER.warning("Skipping unreadable historical trial metadata for %s", path.parent.name)
                continue
            if summary["status"] in {"waiting", "active"}:
                marker = path.parent / "trial.end.json"
                try:
                    saved = json.loads(marker.read_text(encoding="utf-8"))
                    if (not isinstance(saved, dict) or saved.get("id") != path.parent.name
                            or saved.get("status") not in {"ended", "expired"} or not saved.get("ended_at")):
                        raise ValueError("invalid end marker")
                except FileNotFoundError:
                    summary.update(status="ended", reason="supervisor_restarted", recovery_id=None,
                                   ended_at=self.wall_clock().isoformat())
                except (OSError, ValueError):
                    LOGGER.exception("Cannot verify trial end marker for %s", path.parent.name)
                    continue
                else:
                    summary = saved
                self._save_end(path.parent, summary)

    @staticmethod
    def _minutes(value):
        if type(value) is not int or not 1 <= value <= MAX_MINUTES:
            raise TrialError("请输入 1 至 1440 分钟的整数。", 400)
        return value

    def _save_live(self, trial):
        try:
            self._persist(trial.directory, trial.summary())
        except OSError:
            if not trial.summary_pending:
                LOGGER.warning("Trial recovery metadata write pending for %s", trial.id)
            trial.summary_pending = True
        else:
            trial.summary_pending = False

    def _current(self):
        now = self.clock()
        self._feedback_grace = {
            key: item for key, item in self._feedback_grace.items() if now < item[2]
        }
        trial = self._latest
        if trial is None or trial.status not in {"waiting", "active"}:
            return None
        deadline = trial.deadline if trial.status == "active" else trial.claim_deadline
        if now >= deadline:
            self._end(trial, "expired", "time_limit")
            return None
        if trial.recovery_deadline is not None and now >= trial.recovery_deadline:
            trial.revision += 1
            trial.recovery_id = trial.recovery_token = trial.recovery_deadline = None
            self._save_live(trial)
        elif trial.summary_pending:
            self._save_live(trial)
        if not trial.runtime.is_running():
            self._end(trial, "ended", "runtime_unavailable")
            return None
        return trial

    def _require_current(self, trial_id):
        trial = self._current()
        if not trial or trial.id != trial_id:
            raise TrialError("本场试用已结束或已切换。", 410)
        return trial

    def _end(self, trial, status, reason):
        if reason == "time_limit" and trial.status == "active" and trial.lease:
            self._feedback_grace[trial.id] = (
                trial, trial.lease, trial.deadline + FEEDBACK_GRACE_SECONDS,
                trial.ends_at + timedelta(seconds=FEEDBACK_GRACE_SECONDS),
            )
        trial.revision += 1
        trial.summary_pending = False
        trial.status = status
        trial.reason = reason
        trial.ended_at = self.wall_clock()
        trial.claim_token = None
        trial.lease = None
        trial.browser = None
        trial.accepted_token = None
        trial.recovery_id = trial.recovery_token = trial.recovery_deadline = None
        try:
            self._save_end(trial.directory, trial.summary())
        finally:
            trial.runtime.stop()
            try:
                recover_history(trial.directory)
            except OSError:
                LOGGER.warning("History recovery deferred for %s", trial.id)

    def status(self):
        with self._lock:
            self._retry_ends()
            self._current()
            return self._summary(self._latest) if self._latest else None

    def management_state(self):
        with self._lock:
            self._current()
            if self._latest is None:
                return None, None
            return self._summary(self._latest), self._latest.claim_token

    def create(self, claim_minutes, duration_minutes):
        claim_minutes, duration_minutes = self._minutes(claim_minutes), self._minutes(duration_minutes)
        with self._lock:
            self._retry_ends()
            if self._current():
                raise TrialError("请先结束当前场次。", 409)
            trial_id = secrets.token_hex(8)
            directory = self.root / trial_id
            directory.mkdir(mode=0o700)
            runtime = self.runtime_factory(directory)
            try:
                runtime.start()
                now = self.wall_clock()
                trial = TrialRound(
                    trial_id, directory, runtime, secrets.token_urlsafe(32), duration_minutes,
                    self.clock() + claim_minutes * 60, now, now + timedelta(minutes=claim_minutes),
                )
                self._persist(directory, trial.summary())
            except Exception:
                runtime.stop()
                raise
            self._latest = trial
            return trial.summary(), trial.claim_token

    def manage(self, trial_id, action, data):
        """Check the displayed revision and rotate a link or end the round under one lock."""
        revision = data.get("expected_revision")
        op = data.get("operation_id")
        guarded = "expected_revision" in data or "operation_id" in data
        if guarded and (type(revision) is not int or not isinstance(op, str)
                        or not re.fullmatch(r"[a-f0-9]{32}", op)):
            raise TrialError("管理操作缺少有效版本或操作编号。", 400)
        key = (op, action, revision, data.get("claim_minutes"))
        with self._lock:
            self._current()
            trial = self._latest
            if not trial or trial.id != trial_id:
                raise TrialError("本场试用已结束或已切换。", 410)
            if guarded and trial.last_management == key and trial.revision == revision + 1:
                token = trial.recovery_token if action == "recover" else trial.claim_token
                return self._summary(trial), token
            if guarded and (revision != trial.revision or
                            (trial.last_management and trial.last_management[0] == op)):
                raise TrialError("场次已更新，请核对最新状态后再操作。", 409)
            if action == "reissue":
                result = self.reissue(trial_id, data.get("claim_minutes"))
            elif action == "recover":
                result = self.recovery_link(trial_id)
            elif action == "end":
                result = self.end(trial_id), None
            else:
                raise TrialError("未知的场次操作。", 404)
            self._latest.last_management = key if guarded else None
            return result

    def reissue(self, trial_id, claim_minutes):
        claim_minutes = self._minutes(claim_minutes)
        with self._lock:
            trial = self._require_current(trial_id)
            if trial.status != "waiting":
                raise TrialError("链接已领取，可延长或结束当前场次。", 409)
            trial = replace(
                trial, revision=trial.revision + 1, claim_token=secrets.token_urlsafe(32), claim_deadline=self.clock() + claim_minutes * 60,
                claim_expires_at=self.wall_clock() + timedelta(minutes=claim_minutes),
            )
            self._persist(trial.directory, trial.summary())
            self._latest = trial
            return trial.summary(), trial.claim_token

    def recovery_link(self, trial_id):
        with self._lock:
            trial = self._require_current(trial_id)
            if trial.status != "active":
                raise TrialError("仅试用中的场次可补发恢复链接。", 409)
            trial.revision += 1
            trial.recovery_id = secrets.token_hex(12)
            trial.recovery_token = secrets.token_urlsafe(32)
            trial.recovery_deadline = min(trial.deadline, self.clock() + RECOVERY_MINUTES * 60)
            self._save_live(trial)
            return self._summary(trial), trial.recovery_token

    def claim(self, token, browser, *, on_attempt=None):
        with self._lock:
            trial = self._current()
            # Only associate a request with a round after matching its link or browser.
            if trial and on_attempt and (
                token_matches(token, trial.claim_token) or token_matches(token, trial.accepted_token)
                or token_matches(token, trial.recovery_token) or token_matches(browser, trial.browser)
            ):
                on_attempt(trial.directory)
            if trial and trial.status == "waiting" and token_matches(token, trial.claim_token):
                claimed_at = self.wall_clock()
                trial = replace(
                    trial, revision=trial.revision + 1, status="active", claim_token=None, lease=secrets.token_urlsafe(32),
                    browser=browser, accepted_token=token,
                    claimed_at=claimed_at, deadline=self.clock() + trial.duration_minutes * 60,
                    ends_at=claimed_at + timedelta(minutes=trial.duration_minutes),
                )
                self._persist(trial.directory, trial.summary())
                self._latest = trial
                return trial
            if trial and trial.status == "active":
                if (token is None or token_matches(token, trial.accepted_token)) and token_matches(browser, trial.browser):
                    return trial
                if (token_matches(token, trial.recovery_token)
                        and self.clock() < trial.recovery_deadline):
                    try:
                        with browser_lock(trial.directory, transferring=True):
                            updated = replace(
                                trial, revision=trial.revision + 1, session_epoch=trial.session_epoch + 1,
                                browser_generation=trial.browser_generation + 1, first_turn_id=None, summary_pending=False,
                                last_reset=None, browser=browser, lease=secrets.token_urlsafe(32),
                                accepted_token=token, recovery_id=None, recovery_token=None, recovery_deadline=None,
                            )
                            self._persist(updated.directory, updated.summary())
                            self._latest = updated
                            return updated
                    except BlockingIOError:
                        raise TrialError("原浏览器还有操作正在处理，请稍后重新进入。", 409) from None
                    except OSError:
                        raise TrialError("暂时无法保存接管状态，请稍后重新进入。", 503) from None
            raise TrialError("试用链接已过期或在其他浏览器领取，请联系内测负责人恢复。", 410)

    def authorize(self, trial_id, port, lease):
        with self._lock:
            trial = self._require_current(trial_id)
            if trial.status != "active" or port != trial.runtime.port or not token_matches(lease, trial.lease):
                raise TrialError("当前浏览器没有本场试用权限。", 403)
            return trial

    def feedback_grace(self, trial_id, port, lease):
        with self._lock:
            self._current()
            item = self._feedback_grace.get(trial_id)
            if item and item[0].runtime.port == port and token_matches(lease, item[1]):
                return item[0], item[3]
            return None

    def extend(self, trial_id, minutes, operation_id=None, expected_ends_at=None):
        minutes = self._minutes(minutes)
        operation = None
        if operation_id is not None or expected_ends_at is not None:
            if not (isinstance(operation_id, str) and re.fullmatch(r"[a-f0-9]{32}", operation_id)
                    and isinstance(expected_ends_at, str)):
                raise TrialError("延长请求缺少有效的操作编号或原截止时间。", 400)
            operation = (operation_id, expected_ends_at, minutes)
        with self._lock:
            trial = self._require_current(trial_id)
            if trial.status != "active":
                raise TrialError("链接领取后才可延长试用。", 409)
            if operation:
                if trial.last_extension == operation:
                    return trial.summary()
                if (trial.ends_at.isoformat() != expected_ends_at or
                        (trial.last_extension and trial.last_extension[0] == operation_id)):
                    raise TrialError("截止时间或延长参数已有变化，请核对最新场次状态。", 409)
            trial = replace(trial, revision=trial.revision + 1, deadline=trial.deadline + minutes * 60,
                            ends_at=trial.ends_at + timedelta(minutes=minutes), last_extension=operation,
                            summary_pending=False)
            self._persist(trial.directory, trial.summary())
            self._latest = trial
            return trial.summary()

    def end(self, trial_id):
        with self._lock:
            self._retry_ends()
            trial = self._latest
            if trial and trial.id == trial_id and trial.reason == "operator_ended":
                return self._summary(trial)
            trial = self._require_current(trial_id)
            self._end(trial, "ended", "operator_ended")
            return self._summary(trial)

    def close(self):
        with self._lock:
            self._retry_ends()
            trial = self._current()
            if trial:
                self._end(trial, "ended", "supervisor_stopped")
