"""Supervise one private, loopback-only SEAgent trial runtime."""

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import secrets
import signal
import subprocess
import sys
import time


PROJECT_ROOT = Path(__file__).resolve().parents[1]


BROWSER_GENERATION = "X-SEAgent-Browser-Generation"


@contextmanager
def browser_lock(directory, *, transferring=False):
    """Share a round-local lock across proxy and worker. Never wait for writers on handoff."""
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB if transferring else fcntl.LOCK_SH)
        yield
    finally:
        os.close(fd)


@contextmanager
def lock_trial_root(root: Path):
    root = root.absolute()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.resolve() != root or root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
        raise ValueError("试用目录必须为当前用户拥有的私有目录，且不能使用符号链接。")
    lock = root / ".single-trial"
    if not lock.is_file() and any(root.iterdir()):
        raise ValueError("请使用新目录或已有的单人试用管理目录。")
    with os.fdopen(os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "wb") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield root


class TrialRuntime:
    def __init__(self, directory: Path, *, text_only=False):
        self.text_only = text_only
        self.directory = directory
        self.recovery_token = secrets.token_urlsafe()
        self.port = None
        self.asr_available = False
        self._owner_fd = None
        self._process = None

    def start(self):
        runtime_dir = self.directory / "runtime"
        env = os.environ.copy()
        env.pop("SEAGENT_TRIAL_ADMIN_TOKEN", None)
        env.pop("SEAGENT_ROS_OPERATOR_TOKEN", None)
        env["SEAGENT_DISPATCH_RECOVERY_TOKEN"] = self.recovery_token
        env["SEAGENT_TRIAL_EVIDENCE_DIR"] = str(self.directory)
        env["SEAGENT_DRAFT_DB"] = str(runtime_dir / "drafts.sqlite3")

        child_fd, self._owner_fd = os.pipe()
        try:
            with (self.directory / "worker.log").open("ab") as output:
                self._process = subprocess.Popen(
                    [sys.executable, "-u", str(PROJECT_ROOT / "internal_beta.py"),
                     "--data-root", str(runtime_dir), "--port", "0", "--supervisor-fd", str(child_fd)]
                    + (["--text-only"] if self.text_only else []),
                    cwd=PROJECT_ROOT, env=env, pass_fds=(child_fd,),
                    stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                )
        finally:
            os.close(child_fd)
        self._wait_until_ready(runtime_dir / ".web-ready.json")

    def _wait_until_ready(self, ready_file):
        timeout = time.monotonic() + 25
        while time.monotonic() < timeout:
            if not self.is_running():
                raise RuntimeError("试用进程启动失败，请查阅该场次的 worker.log。")
            if ready_file.is_file():
                ready = json.loads(ready_file.read_text(encoding="utf-8"))
                # A persistent workspace may still contain the previous worker's port.
                if ready.get("pid") != self._process.pid:
                    time.sleep(0.1)
                    continue
                port = ready["port"]
                if type(port) is not int or not 1 <= port <= 65535:
                    raise RuntimeError("试用进程返回了无效端口。")
                self.port = port
                self.asr_available = ready.get("asr_available") is True
                return
            time.sleep(0.1)
        raise RuntimeError("试用进程在等待时间内未就绪，请查看 worker.log。")

    def is_running(self):
        return self._process is not None and self._process.poll() is None

    def stop(self):
        if self._owner_fd is not None:
            os.close(self._owner_fd)
            self._owner_fd = None
        if self._process is None:
            return
        for escalation in (None, signal.SIGTERM, signal.SIGKILL):
            if escalation is not None and self.is_running():
                self._process.send_signal(escalation)
            try:
                self._process.wait(timeout=4)
                return
            except subprocess.TimeoutExpired:
                continue
        raise RuntimeError("试用进程未退出。")
