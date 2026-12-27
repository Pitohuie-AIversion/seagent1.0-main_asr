"""Backend logging setup for the Flask service."""

from __future__ import annotations

import atexit
from datetime import datetime
import logging
import os
from pathlib import Path
import sys
import tempfile
import threading
from typing import TextIO


REPO_ROOT = Path(__file__).resolve().parent
DEFAULT_LOG_DIR = REPO_ROOT / "log"
DEFAULT_APP_NAME = "seagent_backend"


class TeeStream:
    """Mirror writes to the original stream and a log file."""

    def __init__(self, stream: TextIO, log_file: TextIO):
        self._stream = stream
        self._log_file = log_file
        self._lock = threading.RLock()
        self.encoding = getattr(stream, "encoding", "utf-8")
        self.errors = getattr(stream, "errors", "replace")

    def write(self, data: str | bytes) -> int:
        if not data:
            return 0
        written = len(data)
        if isinstance(data, bytes):
            data = data.decode(self.encoding or "utf-8", errors="replace")
        with self._lock:
            try:
                self._stream.write(data)
            except UnicodeEncodeError as exc:
                # A legacy console may reject a Unicode project path at startup.
                # Escape only the console copy and keep the UTF-8 log lossless.
                escaped = data.encode(exc.encoding, errors="backslashreplace").decode(exc.encoding)
                self._stream.write(escaped)
            self._log_file.write(data)
        return written

    def flush(self) -> None:
        with self._lock:
            self._stream.flush()
            self._log_file.flush()

    def isatty(self) -> bool:
        return bool(getattr(self._stream, "isatty", lambda: False)())

    def fileno(self) -> int:
        return self._stream.fileno()


def setup_backend_logging(
    log_dir: str | Path | None = None,
    app_name: str = DEFAULT_APP_NAME,
) -> Path:
    """Write backend stdout/stderr and logging output to a timestamped log file.

    The service currently prints important startup and dialogue status messages
    directly to stdout. Mirroring stdout/stderr keeps those messages in the log
    file while preserving console output for interactive runs.
    """
    env_dir = os.environ.get("SEAGENT_LOG_DIR")
    if log_dir is not None:
        target_dir = Path(log_dir).expanduser().resolve()
    elif env_dir:
        target_dir = Path(env_dir).expanduser().resolve()
    else:
        target_dir = DEFAULT_LOG_DIR.expanduser().resolve()

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"{app_name}_{timestamp}.log"
    for directory in dict.fromkeys((target_dir, REPO_ROOT / "log")):
        try:
            directory.mkdir(parents=True, exist_ok=True)
            log_path = directory / filename
            log_file = log_path.open("a", encoding="utf-8", buffering=1)
            break
        except OSError as exc:
            # Existing directories may allow traversal but deny file creation.
            print(f"Cannot open backend log in {directory!a} (errno {exc.errno}), trying fallback", file=sys.stderr)
    else:
        directory = Path(tempfile.gettempdir()) / "seagent_log"
        directory.mkdir(parents=True, exist_ok=True)
        log_path = directory / filename
        log_file = log_path.open("a", encoding="utf-8", buffering=1)

    original_stdout = sys.stdout
    original_stderr = sys.stderr
    sys.stdout = TeeStream(original_stdout, log_file)
    sys.stderr = TeeStream(original_stderr, log_file)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        force=False,
    )

    def _shutdown_logging() -> None:
        try:
            sys.stdout.flush()
            sys.stderr.flush()
        finally:
            sys.stdout = original_stdout
            sys.stderr = original_stderr
            log_file.close()

    atexit.register(_shutdown_logging)
    print(f"Backend log file: {log_path}")
    return log_path
