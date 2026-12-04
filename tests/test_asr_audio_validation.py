import shutil
import struct
import subprocess
import wave
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.asr_service import ASRConfig, ASRInputError, ASRService


@pytest.fixture
def service(tmp_path):
    pytest.importorskip("librosa")
    pytest.importorskip("soundfile")
    asr = ASRService(ASRConfig(model_path=tmp_path))
    asr.model = Mock()
    asr.model.transcribe.return_value = [SimpleNamespace(text="可辨认文字")]
    return asr


def write_wav(path, sample):
    with wave.open(str(path), "wb") as audio:
        audio.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        audio.writeframes(struct.pack("<h", sample) * 4000)


def test_silent_pcm_bypasses_model(service, tmp_path):
    audio = tmp_path / "silent.wav"
    write_wav(audio, 0)
    assert service.transcribe_file(audio)["text"] == ""
    service.model.transcribe.assert_not_called()


def test_quiet_signal_is_decoded_under_lock_and_reaches_model(service, tmp_path, monkeypatch):
    audio = tmp_path / "quiet.wav"
    write_wav(audio, 1)
    decode = service._decode_audio

    def check_lock(path):
        assert service._lock.locked()
        return decode(path)

    monkeypatch.setattr(service, "_decode_audio", check_lock)
    assert service.transcribe_file(audio, language="English")["text"] == "可辨认文字"
    service.model.transcribe.assert_called_once()
    kwargs = service.model.transcribe.call_args.kwargs
    values, sample_rate = kwargs["audio"]
    assert sample_rate == 16000
    assert 0 < max(abs(values)) < 0.001
    assert kwargs["language"] == "English"


def test_browser_webm_silence_is_supported(service, tmp_path):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("ffmpeg is needed to generate browser-style WebM/Opus audio")
    source = tmp_path / "silence.wav"
    target = tmp_path / "recording.webm"
    write_wav(source, 0)
    subprocess.run([ffmpeg, "-loglevel", "error", "-i", str(source), "-c:a", "libopus", str(target)], check=True)
    assert service.transcribe_file(target)["text"] == ""
    service.model.transcribe.assert_not_called()


@pytest.mark.parametrize("payload", [b"", b"not an audio file"])
def test_bad_audio_does_not_reach_model(service, tmp_path, payload):
    audio = tmp_path / "invalid.wav"
    audio.write_bytes(payload)
    with pytest.raises(ASRInputError):
        service.transcribe_file(audio)
    service.model.transcribe.assert_not_called()
