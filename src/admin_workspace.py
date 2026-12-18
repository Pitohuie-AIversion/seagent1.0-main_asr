"""A persistent, privately supervised workspace, independent of trial leases."""

from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
import json
import logging
import os
from pathlib import Path
from threading import RLock

from src.trial_sessions import SessionSelection, TrialError

LOGGER = logging.getLogger(__name__)


@dataclass
class Selection:
    session_id: str | None = None
    session_epoch: int = 0
    first_turn_id: str | None = None
    last_reset: tuple | None = None
    pending_reset_id: str | None = None
    pending_reset_version: int | None = None
    browser_generation: int = 0


class AdminWorkspace(SessionSelection):
    # Outside the 16-hex trial namespace. No invitation, lease, or expiration job.
    id = "_admin"
    ends_at = None

    def __init__(self, root: Path, runtime_factory):
        self.directory = root / self.id
        self._factory = runtime_factory
        self._lock = RLock()
        self._state = None
        self.runtime = None
        self._closed = False

    @property
    def browser_generation(self):
        return self._state.browser_generation

    @property
    def first_turn_id(self):
        return self._state.first_turn_id

    @property
    def pending_reset_version(self):
        return self._state.pending_reset_version

    def _restore(self):
        directory = self.directory
        directory.mkdir(mode=0o700, exist_ok=True)
        if (directory.is_symlink() or directory.stat().st_uid != os.getuid()
                or directory.stat().st_mode & 0o077):
            raise ValueError("Invalid administrator workspace directory")
        path = directory / "trial.json"
        if not path.exists() and not (directory / "runtime").exists():
            self._save(Selection())
            return
        data = json.loads(path.read_bytes())
        if not isinstance(data, dict) or data.keys() != Selection.__annotations__.keys():
            raise ValueError("Incomplete administrator session metadata")
        for key in ("session_epoch", "browser_generation"):
            if type(data[key]) is not int or data[key] < 0:
                raise ValueError("Invalid administrator session version")
        if data["session_id"] is not None and not isinstance(data["session_id"], str):
            raise ValueError("Invalid administrator session id")
        if data["last_reset"] is not None:
            if not isinstance(data["last_reset"], list) or len(data["last_reset"]) != 3:
                raise ValueError("Invalid administrator reset receipt")
            data["last_reset"] = tuple(data["last_reset"])
        self._state = Selection(**data)

    def _save(self, state):
        # The worker reads browser_generation here under the same writer guard as trials.
        temp = self.directory / "selection.tmp"
        temp.write_text(json.dumps(asdict(state)), encoding="utf-8")
        temp.replace(self.directory / "trial.json")
        self._state = state

    @contextmanager
    def _selection(self, workspace):
        with self._lock:
            changed = replace(self._state)
            yield changed
            if changed != self._state:
                try:
                    self._save(changed)
                except OSError as exc:
                    raise TrialError("管理员会话状态保存失败，请重试原操作。", 503) from exc

    def open(self):
        with self._lock:
            if self._closed:
                raise TrialError("管理员工作台正在关闭。", 503)
            if self.runtime and self.runtime.is_running():
                return self
            try:
                if self.runtime:
                    self.runtime.stop()
                self._restore()
                self.runtime = self._factory(self.directory)
                self.runtime.start()
            except (OSError, RuntimeError, ValueError, TypeError) as exc:
                LOGGER.exception("Administrator workspace unavailable")
                if self.runtime:
                    self.runtime.stop()
                    self.runtime = None
                raise TrialError("管理员工作台暂时无法启动，请稍后重试。", 503) from exc
            return self

    def close(self):
        with self._lock:
            self._closed = True
            if self.runtime:
                self.runtime.stop()
                self.runtime = None
