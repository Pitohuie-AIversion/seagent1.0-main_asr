import io
import os
import subprocess
import sys


def _check_asr_errors_after_reload():
    from pathlib import Path
    from tempfile import TemporaryDirectory

    import web_backend
    from src.asr_service import ASRConfig, ASRService
    from src import hot_reload, session_state, slot_store

    service = ASRService(ASRConfig(model_path=Path("unused")))
    service.model = object()
    web_backend.init_asr_service(service)

    # Exercise the real automatic watcher in this disposable child.
    os.environ.pop("DISABLE_HOT_RELOAD", None)
    conversation_type = session_state.ConversationState
    validation_error = slot_store.SnapshotValidationError
    with TemporaryDirectory() as folder:
        hot_reload.CONFIG_DIR = Path(folder)
        hot_reload.SRC_DIR = Path(folder)
        state_file = Path(folder) / "state.yaml"
        state_file.write_text("state: old\n")
        assert hot_reload.maybe_auto_reload() is None
        previous = state_file.stat().st_mtime
        state_file.write_text("state: new\n")
        os.utime(state_file, (previous, previous + 2))
        ok, message = hot_reload.maybe_auto_reload()
        assert ok, message
        assert "src.asr_service" in hot_reload.get_reload_events()[-1]["reloaded_modules"]
        assert session_state.ConversationState is not conversation_type
        assert slot_store.SnapshotValidationError is not validation_error
    os.environ["DISABLE_HOT_RELOAD"] = "1"
    with web_backend.app.test_client() as client:
        invalid = client.post("/api/asr", data={"audio": (io.BytesIO(b""), "录音.wav")})
        assert (invalid.status_code, invalid.json["error"]) == (400, "invalid_audio")
        service.model = None
        unavailable = client.post("/api/asr", data={"audio": (io.BytesIO(b""), "录音.wav")})
        assert (unavailable.status_code, unavailable.json["error"]) == (503, "service_unavailable")


def test_asr_error_status_survives_hot_reload():
    # Reload in a child so other tests keep their original bindings.
    result = subprocess.run(
        [sys.executable, "-c", "import runpy\nimport sys\nrunpy.run_path(sys.argv[1], run_name='__main__')", __file__],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


if __name__ == "__main__":
    _check_asr_errors_after_reload()
