"""
tests/test_asr_api.py - Unit test for the ASR API route and translation gateway
"""

import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from flask import json
import web_backend
from src.asr.asr_service import ASRUnavailableError

class TestASRAPI(unittest.TestCase):
    def setUp(self):
        old_testing = web_backend.app.testing
        web_backend.app.testing = True
        self.addCleanup(setattr, web_backend.app, "testing", old_testing)
        self.client = web_backend.app.test_client()

        # Mock translation cache file to use a temporary one
        self.test_cache_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.test_cache_dir.cleanup)
        old_cache_file = web_backend._translation_cache_file
        web_backend._translation_cache_file = Path(self.test_cache_dir.name) / "test_cache.json"
        self.addCleanup(setattr, web_backend, "_translation_cache_file", old_cache_file)

        # Clear translation cache before each test and restore afterwards
        with web_backend._translation_cache_lock:
            old_cache = dict(web_backend._translation_cache)
            web_backend._translation_cache.clear()
        self.addCleanup(self._restore_translation_cache, old_cache)

        # Mock LLM Client for Translation
        self.mock_llm = MagicMock()
        self.mock_llm.chat.return_value = "在流花油田使用机械臂进行采油树控制面板插入。"
        old_llm = web_backend._shared_llm
        web_backend._shared_llm = self.mock_llm
        self.addCleanup(setattr, web_backend, "_shared_llm", old_llm)

        # Mock ASR Service
        self.mock_asr = MagicMock()
        old_asr = web_backend._shared_asr
        web_backend._shared_asr = self.mock_asr
        self.addCleanup(setattr, web_backend, "_shared_asr", old_asr)

    def _restore_translation_cache(self, old_cache):
        with web_backend._translation_cache_lock:
            web_backend._translation_cache.clear()
            web_backend._translation_cache.update(old_cache)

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
            "audio": (io.BytesIO(b"fake wav data"), "test.wav"),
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
        # Should NOT trigger translation
        self.mock_llm.chat.assert_not_called()
        self.assertEqual(res_data["text"], "流花油田进行采油树控制面板插入。")
        self.assertEqual(res_data["corrected_text"], "流花油田进行采油树控制面板插入。")

    def test_asr_english_success(self):
        # Transcribe result mock for English
        self.mock_asr.transcribe_file.return_value = {
            "text": "Using manipulator arm at Liuhua oilfield for xmas tree insertion.",
            "language_hint": "English",
            "device": "mock",
            "elapsed_ms": 50,
            "segments": [{"text": "Using manipulator arm at Liuhua oilfield for xmas tree insertion."}]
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
        # Should trigger translation
        self.mock_llm.chat.assert_called_once()
        self.assertEqual(res_data["text"], "Using manipulator arm at Liuhua oilfield for xmas tree insertion.")
        # The translated text from mock_llm is "在流花油田使用机械臂进行采油树控制面板插入。"
        self.assertEqual(res_data["corrected_text"], "在流花油田使用机械臂进行采油树控制面板插入。")
        self.assertTrue(res_data["normalization_changed"])

    def test_english_source_transcript_skips_translation_and_preserves_corrections(self):
        raw = "Track the ROV using U S B L."
        self.mock_asr.transcribe_file.return_value = {
            "text": raw, "language_hint": "English", "device": "mock",
            "elapsed_ms": 10, "segments": [{"text": raw}],
        }
        response = self.client.post("/api/asr", data={
            "audio": (io.BytesIO(b"audio"), "sample.wav"),
            "language": "English",
            "translate_to_chinese": "false",
        })

        self.assertEqual(response.status_code, 200)
        self.mock_llm.chat.assert_not_called()
        self.assertEqual(self.mock_asr.transcribe_file.call_args.kwargs["language"], "English")
        self.assertEqual(response.json["text"], raw)
        self.assertEqual(response.json["corrected_text"], "Track the ROV using USBL.")
        self.assertTrue(response.json["normalization_changed"])
        self.assertEqual(response.json["replacements"][0]["target"], "USBL")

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

if __name__ == "__main__":
    unittest.main()
