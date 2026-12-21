"""Deterministic checks for English input and its relationship to mission state."""

from datetime import datetime
from types import SimpleNamespace
import unittest
from zoneinfo import ZoneInfo

from src.coord_parser import parse_coordinate_updates
from src.dialogue_manager import DialogueManager
from src.english_operation_window import extract_english_window
from src.extractor import ParameterExtractor
from src.knowledge_retriever import KnowledgeBase
from src.output_builder import OutputBuilder


def recover_cable_type(message, fields):
    """Exercise the production extraction boundary with no proposed fields."""
    llm = SimpleNamespace(extract_json=lambda *a, **kw: {"slot_candidates": []})
    result = ParameterExtractor(llm).extract_updates(
        message, {}, "pipeline_inspection", required=fields
    )
    cables = [c for c in result["slot_candidates"] if c["canonical_key"] == "cable_type"]
    assert len(cables) <= 1
    return cables[0] if cables else None


class EnglishMissionTest(unittest.TestCase):
    def test_shared_utc_window_rolls_over_in_the_source_zone(self):
        _, points = extract_english_window(
            "Schedule a pipeline inspection on 31 August 2026 from 23:00 to 01:00 UTC.",
            ZoneInfo("Asia/Shanghai"),
        )
        self.assertEqual(points, (datetime(2026, 9, 1, 7), datetime(2026, 9, 1, 9)))

    def test_ambiguous_time_zone_is_reported_and_historical_window_is_ignored(self):
        zone = ZoneInfo("Asia/Shanghai")
        _, points = extract_english_window("Schedule it on 31 August 2026 from 11:00 to 15:00 CST.", zone)
        self.assertIsNone(points)
        self.assertIsNone(extract_english_window(
            "The previous inspection ran on 31 August 2026 from 11:00 to 15:00 UTC.", zone,
        ))

    def test_labeled_coordinate_order_is_independent_of_message_order(self):
        points = parse_coordinate_updates(
            "End point: 111.10 E, 17.70 N. Start point: 17.60 S, 111.00 W.",
            {"start_point", "end_point"},
        )
        self.assertEqual(points, {
            "start_point": {"lat": -17.6, "lon": -111.0},
            "end_point": {"lat": 17.7, "lon": 111.1},
        })

    def test_soft_warning_and_publication_commands_are_separate(self):
        acknowledge = DialogueManager._is_ignore_warning
        publish = DialogueManager._is_final_publish_confirmation
        self.assertTrue(acknowledge("Acknowledge risk and continue checks."))
        self.assertFalse(publish("Acknowledge risk and continue checks."))
        self.assertFalse(acknowledge("Acknowledge risk?"))
        self.assertFalse(acknowledge("Do not acknowledge risk."))
        self.assertTrue(publish("Confirm and publish."))
        self.assertFalse(publish("Confirm and publish?"))
        self.assertFalse(publish("Do not publish."))
        self.assertTrue(publish("确认发布"))

    def test_english_receipt_uses_current_field_state(self):
        reply = DialogueManager._ground_write_reply(
            SimpleNamespace(_reply_in_english=True), "The task has been published.",
            accepted_updates={}, unresolved_inputs=[], missing_fields=[{"key": "water_depth"}],
        )
        self.assertIn("The task has not been published", reply)
        self.assertIn("Still required: Water depth (m).", reply)
        fallback = DialogueManager._ground_write_reply(
            SimpleNamespace(_reply_in_english=True), "您好，系统正在准备并校验您的作业任务。",
            accepted_updates={}, unresolved_inputs=[], missing_fields=[{"key": "water_depth"}],
        )
        self.assertNotIn("您好", fallback)
        self.assertIn("Still required: Water depth (m).", fallback)

    def test_omitted_literal_cable_type_uses_registered_alias_only(self):
        required = [{
            "key": "cable_type", "allowed_values": ["海底油气管道"],
            "alias_mappings": {"subsea oil and gas pipeline": "海底油气管道"},
        }]
        resolve = recover_cable_type
        entry = resolve("Schedule a pipeline inspection. Use a subsea oil and gas pipeline, depth 300 m.", required)
        self.assertEqual(entry["normalized_value"], "海底油气管道")
        self.assertIsNone(resolve("Do not use a subsea oil and gas pipeline.", required))
        self.assertIsNone(resolve("Use a subsea pipeline of unknown type.", required))

    def test_pipeline_schema_exposes_registered_aliases_to_literal_recovery(self):
        fields = OutputBuilder(KnowledgeBase()).get_required("pipeline_inspection")
        cable = next(field for field in fields if field["key"] == "cable_type")
        alias = "subsea oil and gas pipeline"
        self.assertNotIn(alias, cable["allowed_values"])
        applied = recover_cable_type(
            f"Schedule a pipeline inspection. Use a {alias}, start point (17.60,111.00).",
            fields,
        )
        self.assertIsNotNone(applied)
        self.assertEqual(applied["normalized_value"], "海底油气管道")
