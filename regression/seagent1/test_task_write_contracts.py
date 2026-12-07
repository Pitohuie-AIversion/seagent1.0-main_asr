"""Regression tests for task writes, independent of model sampling."""

from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from src.dialogue_manager import DialogueManager
from src.knowledge_retriever import KnowledgeBase
from src.slot_store import Slot, SlotStore


class PayloadReplacementTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.kb = KnowledgeBase()

    def test_explicit_replacement_survives_missing_or_mislabeled_extraction(self):
        old, new, other = "多波束声呐系统", "侧扫声呐系统", "激光标尺"
        depth_candidate = {"canonical_key": "water_depth", "normalized_value": 300}
        message = "携带工具把多波束声呐系统换成侧扫声呐系统，水深还是 300 米。"
        for candidates, mutations in (
            ([{"canonical_key": "payload", "normalized_value": [new]}], []),
            ([], [{"field": "payload", "operation": "add", "items": [new]}]),
            ([], []),
        ):
            with self.subTest(candidates=candidates, mutations=mutations):
                extraction = {"slot_candidates": [depth_candidate, *candidates], "list_mutations": list(mutations)}
                slots = {"payload": Slot("payload", [old, other], "list", status="valid")}
                manager = SimpleNamespace(kb=self.kb)
                DialogueManager._normalize_payload_list_mutations(manager, extraction, message, slots)

                self.assertEqual(extraction["slot_candidates"], [depth_candidate])
                self.assertEqual(len(extraction["list_mutations"]), 1)
                change = extraction["list_mutations"][0]
                self.assertEqual(change["operation"], "replace")
                result = SlotStore(self.kb).apply_list_mutation(
                    slots, change, [{"key": "payload", "allowed_values": [old, new, other]}],
                )
                self.assertTrue(result["success"], result)
                self.assertEqual(slots["payload"].value, [other, new])

    def test_replacement_rejects_unregistered_new_item_and_keeps_old_item(self):
        old, other = "多波束声呐系统", "激光标尺"
        slots = {"payload": Slot("payload", [old, other], "list", status="valid")}
        extraction = {"slot_candidates": [], "list_mutations": []}
        DialogueManager._normalize_payload_list_mutations(
            SimpleNamespace(kb=self.kb), extraction, "把多波束测深声呐换成未注册的测试工具。", slots,
        )
        self.assertEqual(len(extraction["list_mutations"]), 1)
        result = SlotStore(self.kb).apply_list_mutation(
            slots, extraction["list_mutations"][0], [{"key": "payload", "allowed_values": [old, other]}],
        )
        self.assertFalse(result["success"], result)
        self.assertEqual(slots["payload"].value, [old, other])

    def test_does_not_create_replacements_for_queries_or_other_fields(self):
        slots = {"payload": Slot("payload", ["多波束声呐系统"], "list", status="valid")}
        for message in (
            "不要把多波束声呐系统换成侧扫声呐系统。",
            "把多波束声呐系统换成侧扫声呐系统？",
            "如果把多波束声呐系统换成侧扫声呐系统。",
            "把水深改为300米。",
        ):
            with self.subTest(message=message):
                extraction = {"slot_candidates": [], "list_mutations": []}
                DialogueManager._normalize_payload_list_mutations(SimpleNamespace(kb=self.kb), extraction, message, slots)
                self.assertEqual(extraction["list_mutations"], [])

