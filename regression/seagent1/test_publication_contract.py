"""Publication requests must respect the current collection state."""

import unittest
from unittest.mock import Mock, patch

from src.dialogue_manager import DialogueManager
from tests.interaction_plan_support import ScriptedLLM


class PublicationContractTest(unittest.TestCase):
    def test_early_confirmation_reports_missing_fields_without_entering_extraction(self):
        for message, expected in (("确认并发布。", "管缆类型"), ("Confirm and publish.", "Cable type")):
            with self.subTest(message=message):
                manager = DialogueManager(ScriptedLLM())
                schema = manager.builder.get_schema("pipeline_inspection", "normal")
                manager.slot_store.init_task_slots(schema)
                manager._last_missing = [{"key": "cable_type", "label": "管缆类型"}]
                before = manager.slot_store.get_slot_snapshot()
                route = Mock(side_effect=AssertionError("A publication command must not enter field extraction"))
                with patch.object(manager.intent_router, "route", route):
                    reply = manager.process(message)

                self.assertIn(expected, reply)
                self.assertEqual(manager.slot_store.get_slot_snapshot(), before)
                self.assertEqual(manager.phase, "collecting")
                self.assertIsNone(manager.get_final_result())
                route.assert_not_called()

    def test_publication_questions_are_not_commands(self):
        for message in ("确认发布？", "是否确认发布", "确认并发布?", "Confirm and publish?"):
            with self.subTest(message=message):
                self.assertFalse(DialogueManager._is_final_publish_confirmation(message))
        self.assertTrue(DialogueManager._is_final_publish_confirmation("确认并发布。"))
