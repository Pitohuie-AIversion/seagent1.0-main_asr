"""Regression tests for task writes, independent of model sampling."""

from types import SimpleNamespace
import unittest

from src.dialogue_manager import DialogueManager
from src.knowledge_retriever import KnowledgeBase
from src.slot_store import Slot, SlotStore
from tests.interaction_plan_support import ScriptedLLM, extraction_result, make_plan, slot_candidate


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

    def test_invalid_extracted_replacement_candidate_does_not_mask_confirmed_payload(self):
        old, requested = "多波束声呐系统", "虚构测试工具 ZZZ-TEST-999"
        llm = ScriptedLLM(
            plans=[make_plan("WRITE")],
            extractions=[extraction_result(slot_candidate("payload", [requested]))],
        )
        manager = DialogueManager(llm, self.kb)
        manager.slot_store.init_task_slots(manager.builder.get_schema("pipeline_inspection", "normal"))
        slots = manager.slot_store.clone_slots()
        for key, value in {
            "task_type": "管缆巡检",
            "task_type_key": "pipeline_inspection",
            "equipment_type": "观察级深海机器人 75HP",
            "equipment_unit_id": "OBSROV-75-001",
            "payload": [old],
        }.items():
            slots[key].value = value
            slots[key].status = "valid"
        manager.slot_store.commit_transaction(slots, [], request_id="test-seed-invalid-replacement")
        manager._rebuild_cache()

        reply = manager.process(f"把{old}换成{requested}。查不到就保留原工具，别推荐替代品。")

        self.assertEqual(manager.task_state["payload"], [old])
        self.assertEqual(manager.slot_store.slots["payload"].status, "valid")
        self.assertNotIn("payload", [field["key"] for field in manager.get_status()["missing"]])
        self.assertIn("操作失败", reply)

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

