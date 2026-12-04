from concurrent.futures import ThreadPoolExecutor
import fcntl
import os
import stat
from threading import Event

from src import history_manager


def test_history_writer_waits_for_lock_and_updates_existing_snapshot(tmp_path, monkeypatch):
    monkeypatch.setenv("SEAGENT_HISTORY_DIR", str(tmp_path))
    filename = "history_TI2026083101.json"
    (tmp_path / filename).write_text('{"conversation_history": [], "saved_at": "2026-08-31"}', encoding="utf-8")

    real_flock = fcntl.flock
    attempting = Event()

    def observed_flock(fd, operation):
        attempting.set()
        real_flock(fd, operation)

    with (tmp_path / ".history_manager.lock").open("w") as held, ThreadPoolExecutor(max_workers=1) as pool:
        real_flock(held, fcntl.LOCK_EX)
        monkeypatch.setattr(history_manager.fcntl, "flock", observed_flock)
        try:
            writer = pool.submit(history_manager.save_conversation, "session", [], {}, {}, "normal", "done",
                                 intent_id="TI2026083101")
            assert attempting.wait(timeout=3)
            assert not writer.done()
            assert history_manager.load_history(filename)["saved_at"] == "2026-08-31"
        finally:
            real_flock(held, fcntl.LOCK_UN)
        assert writer.result(timeout=3) == filename
    assert history_manager.load_history(filename)["session_id"] == "session"
    assert not list(tmp_path.glob(".history-write-*"))


def test_history_save_syncs_file_and_directory(tmp_path, monkeypatch):
    monkeypatch.setenv("SEAGENT_HISTORY_DIR", str(tmp_path))
    modes = []
    real_fsync = os.fsync

    def observed_fsync(fd):
        modes.append(os.fstat(fd).st_mode)
        real_fsync(fd)

    monkeypatch.setattr(history_manager.os, "fsync", observed_fsync)
    history_manager.save_conversation("session", [], {}, {}, "normal", "done")
    assert len(modes) == 2
    assert stat.S_ISREG(modes[0])
    assert stat.S_ISDIR(modes[1])
