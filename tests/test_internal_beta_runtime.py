from pathlib import Path
from unittest.mock import Mock

import pytest

from internal_beta import isolated_runtime


def test_beta_runtime_does_not_reuse_or_overwrite_inherited_paths(tmp_path, monkeypatch):
    import os

    existing = tmp_path / "existing"
    existing.mkdir()
    sentinel = existing / "state.yaml"
    sentinel.write_text("existing instance")
    monkeypatch.setenv("SEAGENT_STATE_FILE", str(sentinel))
    root = tmp_path / "beta"
    with isolated_runtime(root):
        assert root.stat().st_mode & 0o777 == 0o700
        assert Path(os.environ["SEAGENT_STATE_FILE"]) == root / "state.yaml"
        assert Path(os.environ["SEAGENT_LOG_DIR"]) == root / "log"
        with pytest.raises(BlockingIOError), isolated_runtime(root):
            pass
    assert os.environ["SEAGENT_STATE_FILE"] == str(sentinel)
    assert sentinel.read_text() == "existing instance"
    with pytest.raises(ValueError), isolated_runtime(existing):
        pass


def test_beta_shared_model_check_does_not_start_any_service(monkeypatch):
    import run

    ensure = Mock()
    monkeypatch.setattr(run, "ensure_service", ensure)
    monkeypatch.setattr(run, "model_ready", Mock(return_value=False))
    with pytest.raises(RuntimeError, match="Existing model"):
        run.start_shared_models(reuse_only=True)
    ensure.assert_not_called()


def test_beta_ignores_real_gateway_environment_and_refuses_global_controls(tmp_path, monkeypatch):
    import run
    from src.knowledge_retriever import KnowledgeBase

    monkeypatch.setenv("MCP_HOST", "192.0.2.1")
    monkeypatch.setenv("MCP_MODE", "real")
    monkeypatch.setattr(run, "_mock_rosbridge_srv", None)
    monkeypatch.setattr(run.web_backend, "_shared_mcp_bridge", None)
    monkeypatch.setitem(run.app.config, "INTERNAL_BETA", True)
    with isolated_runtime(tmp_path / "beta"):
        kb = KnowledgeBase()
        run._init_mcp_service_if_requested(kb, strict_mock=True)
        bridge = run.web_backend.get_mcp_bridge()
        try:
            assert (bridge.host, bridge.port, bridge.gateway_mode) == ("127.0.0.1", run._mock_rosbridge_srv.port, "mock")
            assert set(bridge.gateway_locked_fields) == {"host", "port", "mode"}
            client = run.app.test_client()
            assert client.get("/api/dev/reload-events").get_json()["events"] == []
            for url in ("/api/time/set", "/api/mcp/gateway", "/api/mcp/task-manage",
                        "/api/robot/set-state-info", "/api/dev/reload"):
                assert client.post(url, json={"mode": "real"}).status_code == 403
        finally:
            bridge.stop()
            run._mock_rosbridge_srv.stop()


def test_beta_text_runtime_starts_when_only_asr_is_unavailable(monkeypatch):
    import run

    probe = Mock(side_effect=[True, False])
    monkeypatch.setattr(run, "model_ready", probe)
    monkeypatch.setattr(run, "ensure_service", Mock())
    monkeypatch.setattr(run.web_backend, "_shared_asr", object())
    monkeypatch.setattr(run.web_backend, "init_manager", Mock())
    kb = run.start_shared_models(reuse_only=True)
    assert kb is not None
    assert len(probe.call_args_list) == 2
    run.ensure_service.assert_not_called()
    assert run.app.test_client().post("/api/asr").status_code == 503


@pytest.mark.parametrize("validation", ["review_scheduled", "validate_current_intent"])
def test_review_clock_follows_inflight_simulator_sample(monkeypatch, validation):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event, Lock
    from internal_beta import simulator_observer
    import web_backend as web

    writing, release, waiting = Event(), Event(), Event()
    clock = [1]

    class SampleLock:
        def __init__(self):
            self.lock = Lock()

        def __enter__(self):
            if self.lock.locked():
                waiting.set()
            self.lock.acquire()

        def __exit__(self, *args):
            self.lock.release()

    lock = SampleLock()
    monkeypatch.setitem(web.app.config, "BETA_SAMPLE_LOCK", lock)
    monkeypatch.setattr(web, "_execution_now", lambda: clock[0])

    def write(*args, **kwargs):
        writing.set()
        assert release.wait(5)
        clock[0] += 1

    bridge = Mock()
    bridge.runtime_snapshot.return_value = {"telemetry_fresh": True}
    state = Mock()
    state.set_status.side_effect = write
    sample = simulator_observer(bridge, state, sample_lock=lock)
    with ThreadPoolExecutor(max_workers=2) as pool:
        worker = pool.submit(sample)
        try:
            assert writing.wait(5)
            check = Mock(side_effect=lambda intent, kb, now: (now, clock[0]))
            monkeypatch.setattr(web, validation, check)
            if validation == "validate_current_intent":
                monkeypatch.setattr(web, "_check_send_operator", Mock())
                job = pool.submit(web._check_dispatch_window, {})
            else:
                job = pool.submit(web._validate_at_current_time, web.review_scheduled, {})
            assert waiting.wait(3)
            check.assert_not_called()
        finally:
            release.set()
        worker.result(timeout=5)
        job.result(timeout=5)
        assert check.call_args.args[2] == clock[0] > 1


def test_simulator_guard_releases_after_rejected_review(monkeypatch):
    from threading import Lock
    import web_backend as web
    from src.ros_execution import ExecutionReviewRequired

    lock = Lock()
    monkeypatch.setitem(web.app.config, "BETA_SAMPLE_LOCK", lock)
    rejected = Mock(side_effect=ExecutionReviewRequired("需重新复检"))
    with pytest.raises(ExecutionReviewRequired):
        web._validate_at_current_time(rejected, {})
    assert not lock.locked()
    rejected.assert_called_once()
