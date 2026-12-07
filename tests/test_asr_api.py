"""
tests/test_asr_api.py - Unit tests for the ASR API route
"""

import sys
import io
from pathlib import Path
from unittest.mock import MagicMock, patch

# Mock deep learning modules before importing web_backend which imports src modules
sys.modules['vllm'] = MagicMock()
sys.modules['vllm.SamplingParams'] = MagicMock()
sys.modules['transformers'] = MagicMock()

import unittest
from flask import json
import web_backend
from src.asr_service import ASRInputError, ASRUnavailableError

class TestASRAPI(unittest.TestCase):
    def setUp(self):
        web_backend.app.testing = True
        self.client = web_backend.app.test_client()

        translation = patch.object(web_backend, "_translate_text_internal")
        self.mock_translate = translation.start()
        self.addCleanup(translation.stop)

        # Mock ASR Service
        self.mock_asr = MagicMock()
        self.old_asr = web_backend._shared_asr
        web_backend._shared_asr = self.mock_asr

    def tearDown(self):
        web_backend._shared_asr = self.old_asr

    def test_asr_chinese_success(self):
        # Transcribe result mock for Chinese
        self.mock_asr.transcribe_file.return_value = {
            "text": "流花油田进行采油树控制面板插入。",
            "language_hint": "Chinese",
            "device": "mock",
            "elapsed_ms": 50,
            "segments": [{"text": "流花油田进行采油树控制面板插入。"}]
        }

        data = {
            "audio": (io.BytesIO(b"fake wav data"), "录音.WAV"),
            "language": "Chinese"
        }

        response = self.client.post(
            "/api/asr",
            data=data,
            content_type="multipart/form-data"
        )

        self.assertEqual(response.status_code, 200)
        res_data = json.loads(response.data)
        self.assertEqual(res_data["code"], 200)
        self.mock_translate.assert_not_called()
        self.assertEqual(res_data["text"], "流花油田进行采油树控制面板插入。")
        self.assertEqual(res_data["corrected_text"], "流花油田进行采油树控制面板插入。")
        stored_path = Path(self.mock_asr.transcribe_file.call_args.args[0])
        self.assertRegex(stored_path.name, r"^audio_[0-9a-f]{32}\.wav$")

    def test_asr_english_success(self):
        transcript = "Using manipulator arm at Liuhua oilfield for xmas tree insertion."
        self.mock_asr.transcribe_file.return_value = {
            "text": transcript,
            "language_hint": "English",
            "device": "mock",
            "elapsed_ms": 50,
            "segments": [{"text": transcript}]
        }

        data = {
            "audio": (io.BytesIO(b"fake wav data"), "test.wav"),
            "language": "English"
        }

        response = self.client.post(
            "/api/asr",
            data=data,
            content_type="multipart/form-data"
        )

        self.assertEqual(response.status_code, 200)
        res_data = json.loads(response.data)
        self.assertEqual(res_data["code"], 200)
        self.mock_translate.assert_not_called()
        self.assertEqual(self.mock_asr.transcribe_file.call_args.kwargs["language"], "English")
        self.assertEqual(res_data["language_hint"], "English")
        for key in ("text", "transcript", "corrected_text"):
            self.assertEqual(res_data[key], transcript)
        self.assertFalse(res_data["normalization_changed"])
        self.assertEqual(res_data["replacements"], [])
        self.assertEqual(res_data["warnings"], [])

    def test_asr_unavailable_returns_503_without_transcript(self):
        self.mock_asr.transcribe_file.side_effect = ASRUnavailableError(
            "ASR service is unavailable"
        )
        response = self.client.post(
            "/api/asr",
            data={"audio": (io.BytesIO(b"fake wav data"), "test.wav")},
            content_type="multipart/form-data",
        )

        self.assertEqual(503, response.status_code)
        res_data = json.loads(response.data)
        self.assertEqual("service_unavailable", res_data["error"])
        self.assertNotIn("text", res_data)

    def test_invalid_audio_returns_non_retryable_400(self):
        self.mock_asr.transcribe_file.side_effect = ASRInputError("无法解码音频")
        response = self.client.post(
            "/api/asr",
            data={"audio": (io.BytesIO(b"broken audio"), "broken.wav")},
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json["error"], "invalid_audio")
        self.assertFalse(response.json["retryable"])

    def test_disallowed_suffix_never_reaches_the_transcriber(self):
        response = self.client.post(
            "/api/asr",
            data={"audio": (io.BytesIO(b"unrecognized"), "录音.wav.exe")},
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json["error"], "unsupported_format")
        self.mock_asr.transcribe_file.assert_not_called()

if __name__ == "__main__":
    unittest.main()
