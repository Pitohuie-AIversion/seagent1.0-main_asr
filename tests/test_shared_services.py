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
