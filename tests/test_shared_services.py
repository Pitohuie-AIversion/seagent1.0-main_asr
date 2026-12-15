from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts import ensure_local_models as launcher
from src.asr_service import RemoteASRService
from src.llm_client import LLMClient
from src.model_http import ModelHTTP


def test_ready_endpoint_is_reused_without_spawning(monkeypatch):
    monkeypatch.setattr(launcher, "model_ready", lambda *args: True)
    spawn = Mock()
    monkeypatch.setattr(launcher.subprocess, "Popen", spawn)
    assert launcher.ensure_service("qwen4") == "reused"
    spawn.assert_not_called()


def test_missing_endpoint_starts_once_and_writes_pid(monkeypatch, tmp_path):
    ready = Mock(side_effect=[False, False, True, True])
    monkeypatch.setattr(launcher, "model_ready", ready)
    monkeypatch.setattr(launcher, "port_in_use", lambda port: False)
    monkeypatch.setattr(launcher.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(launcher, "configured_command", lambda *args: (["launch-test"], {}, tmp_path / "weights"))
    spawn = Mock(return_value=Mock(pid=123))
    monkeypatch.setattr(launcher.subprocess, "Popen", spawn)
    assert launcher.ensure_service("qwen4") == "started"
    assert launcher.ensure_service("qwen4") == "reused"
    spawn.assert_called_once()
    assert (tmp_path / ".local/state/qwen4-35b-a3b-gguf/server.pid").read_text() == "123\n"


def test_wrong_model_is_rejected_without_spawning(monkeypatch):
    responses = iter([SimpleNamespace(status=200), SimpleNamespace(status=200, read=lambda: '{"data":[{"id":"other"}]}')])
    connection = Mock()
    connection.return_value.getresponse.side_effect = lambda: next(responses)
    monkeypatch.setattr(launcher, "HTTPConnection", connection)
    spawn = Mock()
    monkeypatch.setattr(launcher.subprocess, "Popen", spawn)
    with pytest.raises(RuntimeError, match="different model"):
        launcher.ensure_service("qwen4")
    spawn.assert_not_called()


def test_shared_llm_preserves_structured_response(monkeypatch):
    transport = ModelHTTP(launcher.QWEN_URL, launcher.QWEN_ID)
    post = Mock(return_value={"choices": [{"message": {"content": '{"operation":"READ"}'}}]})
    monkeypatch.setattr(transport, "post", post)
    client = LLMClient(remote=transport)
    plan = client.classify_interaction([{"role": "user", "content": "查询状态"}])
    assert not client.is_mock
    assert plan == {"operation": "READ"}
    endpoint, body, mime = post.call_args.args
    assert endpoint == "/chat/completions"
    assert b'"json_schema"' in body and b'"operation"' in body
    assert mime == "application/json"


def test_shared_asr_preserves_frontend_response(monkeypatch, tmp_path):
    import numpy as np

    audio = tmp_path / "sample.wav"
    audio.write_bytes(b"WAV fixture")
    monkeypatch.setattr(
        "src.asr_service.ASRService._decode_audio", lambda path: (np.array([0.1], dtype=np.float32), 16000)
    )
    transport = ModelHTTP(launcher.ASR_URL, launcher.ASR_ID)
    post = Mock(return_value={"text": "水深三百米"})
    monkeypatch.setattr(transport, "post", post)
    result = RemoteASRService(transport).transcribe_file(audio, "English")
    assert result["text"] == "水深三百米"
    assert result["language_hint"] == "English"
    assert result["device"] == "remote"
    assert result["segments"] == [{"text": "水深三百米"}]
    endpoint, body, mime = post.call_args.args
    assert endpoint == "/audio/transcriptions"
    assert b'\r\nen\r\n' in body and b"WAV fixture" in body
    assert mime.startswith("multipart/form-data; boundary=")


def test_startup_timeout_reaps_only_the_process_started_here(monkeypatch, tmp_path):
    import sys

    monkeypatch.setattr(launcher, "model_ready", lambda *args: False)
    monkeypatch.setattr(launcher, "port_in_use", lambda port: False)
    monkeypatch.setattr(launcher.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(launcher, "configured_command", lambda *args: (
        [sys.executable, "-c", "import time; time.sleep(60)"], {}, tmp_path / "weights",
    ))
    spawned = []
    popen = launcher.subprocess.Popen

    def record(*args, **kwargs):
        process = popen(*args, **kwargs)
        spawned.append(process)
        return process

    monkeypatch.setattr(launcher.subprocess, "Popen", record)
    try:
        with pytest.raises(RuntimeError, match="did not become ready"):
            launcher.ensure_service("qwen4", timeout=0)
        assert len(spawned) == 1
        assert spawned[0].poll() is not None
        assert not list(tmp_path.rglob("server.pid"))
    finally:
        for process in spawned:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)


def test_existing_model_process_is_left_alone_when_readiness_times_out(monkeypatch, tmp_path):
    monkeypatch.setattr(launcher, "model_ready", lambda *args: False)
    monkeypatch.setattr(launcher, "port_in_use", lambda port: False)
    monkeypatch.setattr(launcher.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(launcher, "configured_command", lambda *args: (["test"], {}, tmp_path / "weights"))
    monkeypatch.setattr(launcher, "known_process", lambda *args: True)
    spawn = Mock()
    monkeypatch.setattr(launcher.subprocess, "Popen", spawn)
    pid_path = tmp_path / ".local/state/qwen4-35b-a3b-gguf/server.pid"
    pid_path.parent.mkdir(parents=True)
    pid_path.write_text("123\n")
    with pytest.raises(RuntimeError, match="did not become ready"):
        launcher.ensure_service("qwen4", timeout=0)
    spawn.assert_not_called()
    assert pid_path.read_text() == "123\n"


def test_early_exit_reclaims_worker_and_clears_pid(monkeypatch, tmp_path):
    import fcntl
    import sys

    worker = """
import fcntl, pathlib, signal, sys, time
root = pathlib.Path(sys.argv[1])
signal.signal(signal.SIGTERM, signal.SIG_IGN)
with (root / 'worker.lock').open('a') as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    (root / 'worker.ready').touch()
    time.sleep(15)
"""
    leader = """
import pathlib, subprocess, sys, time
subprocess.Popen([sys.executable, '-c', sys.argv[1], sys.argv[2]])
ready = pathlib.Path(sys.argv[2]) / 'worker.ready'
deadline = time.monotonic() + 5
while not ready.exists() and time.monotonic() < deadline:
    time.sleep(0.02)
sys.exit(17 if ready.exists() else 18)
"""
    monkeypatch.setattr(launcher, "model_ready", lambda *args: False)
    monkeypatch.setattr(launcher, "port_in_use", lambda port: False)
    monkeypatch.setattr(launcher.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(launcher, "configured_command", lambda *args: (
        [sys.executable, "-c", leader, worker, str(tmp_path)], {}, tmp_path / "weights",
    ))
    with pytest.raises(RuntimeError, match="exited with status 17"):
        launcher.ensure_service("qwen4", timeout=10)
    assert not list(tmp_path.rglob("server.pid"))
    with (tmp_path / "worker.lock").open() as lock:
        deadline = launcher.time.monotonic() + 2
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if launcher.time.monotonic() >= deadline:
                    pytest.fail("The failed model startup left its worker running")
                launcher.time.sleep(0.02)


def test_concurrent_startup_has_one_owner(monkeypatch, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier, Event, local

    first_probe = Barrier(2)
    healthy = Event()
    thread = local()

    def ready(*args):
        if not getattr(thread, "probed", False):
            thread.probed = True
            first_probe.wait(timeout=5)
            return False
        return healthy.is_set()

    def spawn(*args, **kwargs):
        healthy.set()
        return Mock(pid=123)

    monkeypatch.setattr(launcher, "model_ready", ready)
    monkeypatch.setattr(launcher, "port_in_use", lambda port: False)
    monkeypatch.setattr(launcher.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(launcher, "configured_command", lambda *args: (["test"], {}, tmp_path / "weights"))
    launcher_probe = Mock(side_effect=spawn)
    monkeypatch.setattr(launcher.subprocess, "Popen", launcher_probe)
    with ThreadPoolExecutor(max_workers=2) as pool:
        states = list(pool.map(launcher.ensure_service, ("qwen4", "qwen4")))
    assert sorted(states) == ["reused", "started"]
    launcher_probe.assert_called_once()
