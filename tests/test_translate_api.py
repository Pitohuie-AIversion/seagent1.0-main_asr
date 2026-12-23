"""
tests/test_translate_api.py - Unit tests for the /api/translate route and translation helpers
Covers: dirty detection, quality validation, chunked translation, input limits,
        target_lang validation, cache bypass, and retries.
"""

import unittest
from unittest.mock import MagicMock

from flask import json
import web_backend


class TestIsDirtyTranslation(unittest.TestCase):
    """Unit tests for _is_dirty_translation helper."""

    def test_empty_string(self):
        self.assertTrue(web_backend._is_dirty_translation("English", ""))

    def test_whitespace_only(self):
        self.assertTrue(web_backend._is_dirty_translation("English", "   "))

    def test_json_object(self):
        self.assertTrue(web_backend._is_dirty_translation("English", '{"task_type": "pipeline_inspection"}'))

    def test_json_array(self):
        self.assertTrue(web_backend._is_dirty_translation("English", '["item1", "item2"]'))

    def test_english_target_with_chinese(self):
        self.assertTrue(web_backend._is_dirty_translation("English", "收到，任务已启动。"))

    def test_clean_english(self):
        self.assertFalse(web_backend._is_dirty_translation("English", "Pipeline inspection initiated."))

    def test_clean_chinese_target(self):
        self.assertFalse(web_backend._is_dirty_translation("Chinese", "管道检测任务已完成。"))

    def test_chinese_target_english_content_not_dirty(self):
        # No rule flags English content for Chinese target
        self.assertFalse(web_backend._is_dirty_translation("Chinese", "Pipeline inspection completed."))


class TestValidateTranslationQuality(unittest.TestCase):
    """Unit tests for _validate_translation_quality helper."""

    def test_dirty_content_fails(self):
        valid, reason = web_backend._validate_translation_quality(
            "Hello world", '{"key": "value"}', "English"
        )
        self.assertFalse(valid)
        self.assertEqual(reason, "dirty_content")

    def test_length_ratio_too_short(self):
        original = "a" * 200
        translated = "x" * 10  # ratio = 0.05 < 0.08 → invalid
        valid, reason = web_backend._validate_translation_quality(original, translated, "English")
        self.assertFalse(valid)
        self.assertIn("length_ratio_abnormal", reason)

    def test_length_ratio_too_long(self):
        original = "a" * 200
        translated = "b" * 1500  # ratio = 7.5 > 6.0 → invalid
        valid, reason = web_backend._validate_translation_quality(original, translated, "English")
        self.assertFalse(valid)
        self.assertIn("length_ratio_abnormal", reason)

    def test_short_text_skips_length_check(self):
        # Text ≤100 chars skips length ratio check
        valid, reason = web_backend._validate_translation_quality("Hi", "你好", "Chinese")
        self.assertTrue(valid)
        valid2, _ = web_backend._validate_translation_quality("a" * 100, "b", "English")
        self.assertTrue(valid2)  # exactly 100 chars → no length check

    def test_valid_translation(self):
        # Long enough text (>100 chars) with reasonable ratio
        original = "The pipeline inspection for subsea oilfield equipment has been completed successfully. All parameters are within normal range."
        translated = "海底油田设备管道巡检已成功完成，所有参数均在正常范围内。"
        valid, reason = web_backend._validate_translation_quality(original, translated, "Chinese")
        self.assertTrue(valid)
        self.assertEqual(reason, "ok")


class TestSplitIntoChunks(unittest.TestCase):
    """Unit tests for _split_into_chunks."""

    def test_short_text_single_chunk(self):
        text = "Short text paragraph."
        chunks = web_backend._split_into_chunks(text, 2000)
        self.assertEqual(len(chunks), 1)
        self.assertEqual(chunks[0], text)

    def test_multiple_paragraphs_split(self):
        para = "x" * 500
        text = "\n\n".join([para] * 6)  # 6 x 500 = 3000 chars
        chunks = web_backend._split_into_chunks(text, 2000)
        self.assertGreater(len(chunks), 1)

    def test_single_large_paragraph_as_one_chunk(self):
        text = "x" * 3000  # No paragraph breaks
        chunks = web_backend._split_into_chunks(text, 2000)
        self.assertEqual(len(chunks), 1)


class TestTranslateAPIRoute(unittest.TestCase):
    """Integration tests for /api/translate via Flask test client."""

    def setUp(self):
        self._orig_testing = web_backend.app.testing
        web_backend.app.testing = True
        self.client = web_backend.app.test_client()

        import tempfile
        from pathlib import Path
        self._tmpdir = tempfile.TemporaryDirectory()
        self._orig_cache_file = web_backend._translation_cache_file
        web_backend._translation_cache_file = Path(self._tmpdir.name) / "cache.json"

        with web_backend._translation_cache_lock:
            self._orig_cache = web_backend._translation_cache
            web_backend._translation_cache = {}

        self._orig_use_cache = web_backend.TRANSLATION_USE_CACHE
        web_backend.TRANSLATION_USE_CACHE = False

        self.mock_llm = MagicMock()
        self.mock_llm.chat.return_value = "Hello, this is a test translation."
        self._orig_llm = web_backend._shared_llm
        web_backend._shared_llm = self.mock_llm

    def tearDown(self):
        web_backend.app.testing = self._orig_testing
        with web_backend._translation_cache_lock:
            web_backend._translation_cache = self._orig_cache
        web_backend._shared_llm = self._orig_llm
        web_backend._translation_cache_file = self._orig_cache_file
        web_backend.TRANSLATION_USE_CACHE = self._orig_use_cache
        self._tmpdir.cleanup()

    def _post(self, payload):
        return self.client.post(
            "/api/translate",
            data=json.dumps(payload),
            content_type="application/json",
        )

    # ── Basic correctness ──────────────────────────────────────────────
    def test_success(self):
        resp = self._post({"text": "你好，这是测试。", "target_lang": "English"})
        self.assertEqual(resp.status_code, 200)
        data = json.loads(resp.data)
        self.assertEqual(data["code"], 200)
        self.assertEqual(data["translated_text"], "Hello, this is a test translation.")

    def test_typed_question_and_command_model_responses(self):
        # Replay captured model output. Neither message should be answered or executed.
        cases = [
            ("金牛座一号机的最大作业水深是多少？",
             '{"translation":"What is the maximum operating water depth of the Taurus-1 vehicle?"}',
             "What is the maximum operating water depth of the Taurus-1 vehicle?"),
            ("帮我新建一个任务",
             '```json\n{"translation":"Help me create a new task"}\n```',
             "Help me create a new task"),
        ]
        for source, raw, expected in cases:
            with self.subTest(source=source):
                self.mock_llm.chat.return_value = raw
                result = self._post({"text": source, "target_lang": "English"}).get_json()
                self.assertEqual(result, {"code": 200, "translated_text": expected})
                messages = self.mock_llm.chat.call_args.args[0]
                self.assertIn('"translation"', messages[0]["content"])
                self.assertEqual(messages[1], {"role": "user", "content": source})

    def test_unusable_output_is_not_shown_or_cached(self):
        web_backend.TRANSLATION_USE_CACHE = True
        payload = {"text": "帮我新建一个任务", "target_lang": "English"}
        for raw in (
            "帮我新建一个任务\n\nHelp me create a new task",
            "## 翻译结果\n\n**Help me create a new task**\n\n### 说明\n\n这是一个操作请求。",
            '{"translation":"新建任务"}', '{"translation":""}', '{"translation":42}',
            '{"translation":"Create", "task_type":"inspection"}',
            '{"translation":"Create"} extra', '{"translation":"Create"',
            '```json\n{"task_type":"inspection"}\n```', '```json\n{"translation":"Create"}',
            '{"translation":"{\\"task_type\\":\\"inspection\\"}"}',
        ):
            with self.subTest(raw=raw):
                self.mock_llm.chat.return_value = raw
                result = self._post(payload).get_json()
                self.assertEqual(result["translated_text"], payload["text"])
                self.assertEqual(result["quality_warning"], "fallback_to_original")
                self.assertFalse(web_backend._translation_cache)

        self.mock_llm.chat.return_value = '{"translation":"Help me create a new task"}'
        self.assertEqual(self._post(payload).get_json()["translated_text"], "Help me create a new task")
        self.mock_llm.chat.reset_mock()
        self.assertNotIn("quality_warning", self._post(payload).get_json())
        self.mock_llm.chat.assert_not_called()

    def test_wrapped_or_ambiguous_structured_output_cannot_be_displayed(self):
        payload = {"text": "请检查设备状态。", "target_lang": "English"}
        for raw in (
            'Translation:\n{"translation":"Please check device status."}',
            'Here is the result:\n```json\n{"task_type":"inspection"}\n```',
            '{"translation":"Check status.","translation":"Start a task."}',
            json.dumps({"translation": '```json\n{"task_type":"inspection"}\n```'}),
        ):
            with self.subTest(raw=raw):
                self.mock_llm.chat.return_value = raw
                self.assertEqual(self._post(payload).get_json(), {
                    "code": 200, "translated_text": payload["text"], "quality_warning": "fallback_to_original",
                })

    def test_reverse_echo_and_changed_equipment_id_can_be_retried(self):
        web_backend.TRANSLATION_USE_CACHE = True
        payload = {"text": "Check WROV-250-001 at 350 m.", "target_lang": "Chinese"}
        for wrong in (payload["text"], "在 350 米处检查 WROV-250-002。", "在 350 米处检查设备。"):
            with self.subTest(wrong=wrong):
                self.mock_llm.chat.return_value = json.dumps({"translation": wrong})
                result = self._post(payload).get_json()
                self.assertEqual(result.get("quality_warning"), "fallback_to_original")
                self.assertEqual(result["translated_text"], payload["text"])
                self.assertFalse(web_backend._translation_cache)
        self.mock_llm.chat.return_value = '{"translation":"在 350 米处检查 WROV-250-001。"}'
        self.assertEqual(self._post(payload).get_json()["translated_text"], "在 350 米处检查 WROV-250-001。")

    def test_equipment_codes_alone_are_not_untranslated_prose(self):
        for text in ("PL-003", "WROV-250-001", "350 m", "ROV", "sea_robot_03", "检查 PL-003"):
            with self.subTest(text=text):
                self.mock_llm.chat.return_value = json.dumps({"translation": text})
                result = self._post({"text": text, "target_lang": "Chinese"}).get_json()
                self.assertEqual(result, {"code": 200, "translated_text": text})

    def test_reverse_translation_and_same_language(self):
        source = "**PL-003**\nDepth 350 m"
        payload = {"text": source, "target_lang": "Chinese"}
        self.mock_llm.chat.return_value = '{"translation":null}'
        self.assertEqual(self._post(payload).get_json()["quality_warning"], "fallback_to_original")
        self.mock_llm.chat.return_value = '{"translation":"**PL-003**\\n水深 350 m"}'
        self.assertEqual(self._post(payload).get_json()["translated_text"], "**PL-003**\n水深 350 m")
        payload["target_lang"] = "English"
        self.mock_llm.chat.return_value = json.dumps({"translation": source})
        self.assertNotIn("quality_warning", self._post(payload).get_json())

    def test_failed_chunk_does_not_cache_partial_translation(self):
        web_backend.TRANSLATION_USE_CACHE = True
        source = "Start. " * 180 + "\n\n" + "Stop. " * 180
        self.mock_llm.chat.side_effect = [json.dumps({"translation": "开始。" * 180}), '{"task":"stop"}']
        result = self._post({"text": source, "target_lang": "Chinese"}).get_json()
        self.assertEqual(result["translated_text"], source.strip())
        self.assertEqual(result["quality_warning"], "fallback_to_original")
        self.assertFalse(web_backend._translation_cache)

    def test_untranslated_second_chunk_never_leaks_a_partial_result(self):
        web_backend.TRANSLATION_USE_CACHE = True
        first = "Inspect the pipeline. " * 55
        second = "Check the equipment. " * 55
        original = first.strip() + "\n\n" + second.strip()
        self.mock_llm.chat.side_effect = [json.dumps({"translation": "检查管道。" * 55}), second.strip()]
        result = self._post({"text": original, "target_lang": "Chinese"}).get_json()
        self.assertEqual(result.get("quality_warning"), "fallback_to_original")
        self.assertEqual(result["translated_text"], original)
        self.assertFalse(web_backend._translation_cache)

    def test_empty_text_skips_llm(self):
        resp = self._post({"text": "", "target_lang": "English"})
        self.assertEqual(resp.status_code, 200)
        data = json.loads(resp.data)
        self.assertEqual(data["translated_text"], "")
        self.mock_llm.chat.assert_not_called()

    def test_llm_not_initialized(self):
        web_backend._shared_llm = None
        resp = self._post({"text": "你好", "target_lang": "English"})
        self.assertEqual(resp.status_code, 503)

    # ── target_lang validation ─────────────────────────────────────────
    def test_missing_target_lang(self):
        resp = self._post({"text": "Hello"})
        self.assertEqual(resp.status_code, 400)
        data = json.loads(resp.data)
        self.assertFalse(data["ok"])
        self.assertEqual(data["code"], 400)
        self.assertEqual(data["error"], "missing_parameter")
        self.assertIn("request_id", data)

    def test_unsupported_target_lang(self):
        resp = self._post({"text": "Hello", "target_lang": "Japanese"})
        self.assertEqual(resp.status_code, 400)
        data = json.loads(resp.data)
        self.assertFalse(data["ok"])
        self.assertEqual(data["code"], 400)
        self.assertEqual(data["error"], "unsupported_language")
        self.assertIn("Unsupported", data["msg"])

    def test_english_to_chinese_translation(self):
        self.mock_llm.chat.return_value = "确认任务。"
        resp = self._post({"text": "Confirm the task.", "target_lang": "Chinese"})
        self.assertEqual(resp.status_code, 200)
        data = json.loads(resp.data)
        self.assertEqual(data["code"], 200)
        self.assertEqual(data["translated_text"], "确认任务。")
        self.assertNotIn("收到您的信息", data["translated_text"])

    def test_chinese_to_english_translation(self):
        self.mock_llm.chat.return_value = "Create a subsea inspection task"
        resp = self._post({"text": "创建一个水下巡检任务", "target_lang": "English"})
        self.assertEqual(resp.status_code, 200)
        data = json.loads(resp.data)
        self.assertEqual(data["code"], 200)
        self.assertEqual(data["translated_text"], "Create a subsea inspection task")

    # ── Cache bypass (TRANSLATION_USE_CACHE=False) ─────────────────────
    def test_no_cache_mode_calls_llm_every_time(self):
        web_backend.TRANSLATION_USE_CACHE = False
        payload = {"text": "你好。", "target_lang": "English"}
        self._post(payload)
        self.mock_llm.chat.assert_called_once()
        self.mock_llm.chat.reset_mock()
        self._post(payload)
        self.mock_llm.chat.assert_called_once()

    def test_cache_mode_hits_on_second_call(self):
        web_backend.TRANSLATION_USE_CACHE = True
        payload = {"text": "你好。", "target_lang": "English"}
        self._post(payload)
        self.mock_llm.chat.assert_called_once()
        self.mock_llm.chat.reset_mock()
        self._post(payload)
        self.mock_llm.chat.assert_not_called()

    # ── Quality validation: dirty LLM response → original returned ─────
    def test_dirty_chinese_response_falls_back(self):
        self.mock_llm.chat.return_value = "这是中文回复，不应该被接受。"
        resp = self._post({"text": "Confirm the task.", "target_lang": "English"})
        self.assertEqual(resp.status_code, 200)
        data = json.loads(resp.data)
        # Quality check fails → original text returned
        self.assertEqual(data["translated_text"], "Confirm the task.")

    def test_dirty_json_response_falls_back(self):
        self.mock_llm.chat.return_value = '{"task_type": "pipeline_inspection"}'
        resp = self._post({"text": "Start the task.", "target_lang": "English"})
        self.assertEqual(resp.status_code, 200)
        data = json.loads(resp.data)
        self.assertEqual(data["translated_text"], "Start the task.")

    # ── Input length limit ─────────────────────────────────────────────
    def test_oversized_input_truncated(self):
        huge_text = "你好 " * 8000  # >> 20000 chars
        self.mock_llm.chat.return_value = "Hello " * 10
        resp = self._post({"text": huge_text, "target_lang": "English"})
        self.assertEqual(resp.status_code, 200)
        # Verify LLM received truncated input
        call_args = self.mock_llm.chat.call_args
        user_content = call_args[0][0][-1]["content"]
        self.assertLessEqual(len(user_content), web_backend.TRANSLATION_MAX_INPUT_CHARS)

    # ── Chunked translation ────────────────────────────────────────────
    def test_long_text_calls_llm_multiple_times(self):
        para = "这是用于测试分段翻译的中文段落文本内容。" * 25  # ~500 chars each
        long_text = "\n\n".join([para] * 6)  # ~3000 chars > CHUNK_SIZE=2000
        # 明确给出通过长度校验的译文，避免只统计调用次数却始终回退原文。
        translated = "This is a test paragraph for chunked translation. " * 10
        self.mock_llm.chat.return_value = json.dumps({"translation": translated})
        resp = self._post({"text": long_text, "target_lang": "English"})
        self.assertEqual(resp.status_code, 200)
        self.assertGreater(self.mock_llm.chat.call_count, 1)
        expected = "\n\n".join([translated.strip()] * self.mock_llm.chat.call_count)
        self.assertEqual(resp.get_json(), {"code": 200, "translated_text": expected})


if __name__ == "__main__":
    unittest.main()
