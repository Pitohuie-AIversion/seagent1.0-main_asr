"""One active tester, with independent link and trial lifetimes."""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import hmac
import json
from pathlib import Path
import re
import secrets
from threading import RLock
import time

from src.trial_runtime import TrialRuntime


MAX_MINUTES = 24 * 60


class TrialError(ValueError):
    def __init__(self, message: str, status: int):
        super().__init__(message)
        self.status = status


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

    @property
    def entry(self):
        return f"/trial/{self.id}/proxy/{self.runtime.port}/"

    def summary(self):
        def stamp(value):
            return value.isoformat() if value else None

        return {
            "id": self.id,
            "status": self.status,
            "duration_minutes": self.duration_minutes,
            "created_at": stamp(self.created_at),
            "claim_expires_at": stamp(self.claim_expires_at),
            "claimed_at": stamp(self.claimed_at),
            "ends_at": stamp(self.ends_at),
            "ended_at": stamp(self.ended_at),
            "reason": self.reason,
        }


class TrialRounds:
    def __init__(self, root: Path, *, runtime_factory=TrialRuntime,
                 clock=time.monotonic, wall_clock=utc_now):
        self.root = root
        self.runtime_factory = runtime_factory
        self.clock = clock
        self.wall_clock = wall_clock
        self._lock = RLock()
        self._latest: TrialRound | None = None
        self._close_interrupted_rounds()

    @staticmethod
    def _persist(directory: Path, summary: dict):
        path = directory / "trial.json"
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(path)

    def _close_interrupted_rounds(self):
        for path in self.root.glob("*/trial.json"):
            if not re.fullmatch(r"[a-f0-9]{16}", path.parent.name):
                continue
            summary = json.loads(path.read_text(encoding="utf-8"))
            if summary["status"] in {"waiting", "active"}:
                summary.update(status="ended", reason="supervisor_restarted", ended_at=self.wall_clock().isoformat())
                self._persist(path.parent, summary)

    @staticmethod
    def _minutes(value):
        if type(value) is not int or not 1 <= value <= MAX_MINUTES:
            raise TrialError("请输入 1 至 1440 分钟的整数。", 400)
        return value

    def _current(self):
        trial = self._latest
        if trial is None or trial.status not in {"waiting", "active"}:
            return None
        deadline = trial.deadline if trial.status == "active" else trial.claim_deadline
        if self.clock() >= deadline:
            self._end(trial, "expired", "time_limit")
            return None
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
        trial.status = status
        trial.reason = reason
        trial.ended_at = self.wall_clock()
        trial.claim_token = None
        trial.lease = None
        try:
            self._persist(trial.directory, trial.summary())
        finally:
            trial.runtime.stop()

    def status(self):
        with self._lock:
            self._current()
            return self._latest.summary() if self._latest else None

    def management_state(self):
        with self._lock:
            self._current()
            if self._latest is None:
                return None, None
            return self._latest.summary(), self._latest.claim_token

    def create(self, claim_minutes, duration_minutes):
        claim_minutes, duration_minutes = self._minutes(claim_minutes), self._minutes(duration_minutes)
        with self._lock:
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
                    trial_id, directory, runtime, secrets.token_urlsafe(), duration_minutes,
                    self.clock() + claim_minutes * 60, now, now + timedelta(minutes=claim_minutes),
                )
                self._persist(directory, trial.summary())
            except Exception:
                runtime.stop()
                raise
            self._latest = trial
            return trial.summary(), trial.claim_token

    def reissue(self, trial_id, claim_minutes):
        claim_minutes = self._minutes(claim_minutes)
        with self._lock:
            trial = self._require_current(trial_id)
            if trial.status != "waiting":
                raise TrialError("链接已领取，可延长或结束当前场次。", 409)
            trial = replace(
                trial, claim_token=secrets.token_urlsafe(), claim_deadline=self.clock() + claim_minutes * 60,
                claim_expires_at=self.wall_clock() + timedelta(minutes=claim_minutes),
            )
            self._persist(trial.directory, trial.summary())
            self._latest = trial
            return trial.summary(), trial.claim_token

    def claim(self, token):
        with self._lock:
            trial = self._current()
            if (not trial or trial.status != "waiting" or not isinstance(token, str)
                    or not token.isascii() or not hmac.compare_digest(token, trial.claim_token)):
                raise TrialError("试用链接无效、已被领取或已过期。", 410)
            claimed_at = self.wall_clock()
            trial = replace(
                trial, status="active", claim_token=None, lease=secrets.token_urlsafe(),
                claimed_at=claimed_at, deadline=self.clock() + trial.duration_minutes * 60,
                ends_at=claimed_at + timedelta(minutes=trial.duration_minutes),
            )
            self._persist(trial.directory, trial.summary())
            self._latest = trial
            return trial.entry, trial.lease

    def authorize(self, trial_id, port, lease):
        with self._lock:
            trial = self._require_current(trial_id)
            if trial.status != "active" or port != trial.runtime.port or not lease or not hmac.compare_digest(
                lease.encode("utf-8"), trial.lease.encode("ascii")
            ):
                raise TrialError("当前浏览器没有本场试用权限。", 403)
            return trial

    def extend(self, trial_id, minutes):
        minutes = self._minutes(minutes)
        with self._lock:
            trial = self._require_current(trial_id)
            if trial.status != "active":
                raise TrialError("链接领取后才可延长试用。", 409)
            trial = replace(trial, deadline=trial.deadline + minutes * 60,
                            ends_at=trial.ends_at + timedelta(minutes=minutes))
            self._persist(trial.directory, trial.summary())
            self._latest = trial
            return trial.summary()

    def end(self, trial_id):
        with self._lock:
            trial = self._require_current(trial_id)
            self._end(trial, "ended", "operator_ended")
            return trial.summary()

    def close(self):
        with self._lock:
            trial = self._current()
            if trial:
                self._end(trial, "ended", "supervisor_stopped")
