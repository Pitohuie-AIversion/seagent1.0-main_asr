"""Deterministic edge cases for the Intake compatibility and recovery rules."""

import unittest
from unittest.mock import Mock

from src.dialogue_manager import DialogueManager
from src.extractor import ParameterExtractor


class IntakeFixesTest(unittest.TestCase):
    def test_rov_candidates_keep_rank_and_unique_registered_models(self):
        llm = Mock()
        llm.extract_json.return_value = ["B", "B", "unknown", {"model": "A"}, "C", "A", "D"]
        models = [
            {"model": model, "full_name": model, "category": "ROV", "max_depth_m": 800, "brief": ""}
            for model in ("A", "B", "C", "D")
        ]

        candidates = ParameterExtractor(llm).resolve_rov_description("深水工作ROV", models, None)

        self.assertEqual([row["model"] for row in candidates], ["B", "C", "A"])
        schema = llm.extract_json.call_args.kwargs["json_schema"]
        self.assertEqual(schema["maxItems"], 3)
        self.assertNotIn("uniqueItems", schema)

    def test_partial_emergency_reply_still_lists_all_missing_fields(self):
        reply = DialogueManager._ground_write_reply(
            "仍需补充任务开始时间。",
            accepted_updates={},
            unresolved_inputs=[],
            missing_fields=[
                {"label": "任务开始时间"}, {"label": "油田经纬度坐标"},
                {"label": "水深（米）"}, {"label": "具体机器人编号"},
            ],
            list_all_missing=True,
        )

        self.assertIn("仍需补充：任务开始时间、油田经纬度坐标、水深（米）、具体机器人编号。", reply)

    def test_literal_payload_recovery_respects_robot_catalog_and_existing_state(self):
        payload = "多波束声呐系统"
        required = [{"key": "payload", "allowed_values": [payload]}]
        for message, fields, state, existing_mutations, expected in (
            (f"水深300米，携带{payload}，支持船681。", required, {}, [], [payload]),
            (f"水深300米，不携带{payload}。", required, {}, [], []),
            (f"水深300米，携带{payload}？", required, {}, [], []),
            (f"水深300米，携带{payload}。", [{"key": "payload", "allowed_values": ["激光标尺"]}], {}, [], []),
            (f"水深300米，携带{payload}。", required, {"payload": ["激光标尺"]}, [], []),
            (f"水深300米，携带{payload}。", required, {}, [{"field": "payload", "operation": "clear"}], []),
        ):
            with self.subTest(message=message, fields=fields, state=state, mutations=existing_mutations):
                extraction = {"slot_candidates": [], "list_mutations": list(existing_mutations)}
                DialogueManager._restore_explicit_payload_addition(extraction, message, fields, state)
                recovered = extraction["list_mutations"][len(existing_mutations):]
                self.assertEqual([item for change in recovered for item in change["items"]], expected)
                self.assertTrue(all(change["operation"] == "add" for change in recovered))
