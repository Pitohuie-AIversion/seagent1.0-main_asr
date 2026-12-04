import io
import subprocess
import sys


def _check_asr_errors_after_reload():
    from pathlib import Path

    import web_backend
    from src.asr_service import ASRConfig, ASRService
    from src.hot_reload import perform_reload

    service = ASRService(ASRConfig(model_path=Path("unused")))
    service.model = object()
    web_backend.init_asr_service(service)

    ok, message, modules = perform_reload()
    assert ok, message
    assert "src.asr_service" in modules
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
