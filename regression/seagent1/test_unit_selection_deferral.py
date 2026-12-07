"""The user's explicit deferral takes precedence over automatic unit selection."""

import unittest

from src.dialogue_manager import DialogueManager
from tests.interaction_plan_support import ScriptedLLM, extraction_result, make_plan, slot_candidate


class UnitSelectionDeferralTest(unittest.TestCase):
    def test_waits_for_explicit_unit_across_new_and_followup_turns(self):
        unit_id = "WROV-250-001"
        unit = slot_candidate("equipment_unit_id", unit_id)
        llm = ScriptedLLM(
            plans=[make_plan("WRITE") for _ in range(4)],
            extractions=[
                extraction_result(slot_candidate("task_type", "采油树控制面板插入")),
                extraction_result(slot_candidate("equipment_class", "工作级ROV"), unit),
                extraction_result(slot_candidate("water_depth", 300), unit),
                extraction_result(slot_candidate("water_depth", 350), unit),
                extraction_result(unit),
            ],
        )
        manager = DialogueManager(llm)

        manager.process("准备做采油树控制面板插入，机器人先定轻型工作级，具体用一号机还是二号机我还没决定。")
        self.assertIsNone(manager.task_state.get("equipment_unit_id"))
        self.assertIsNone(manager.task_state.get("equipment_name"))
        self.assertIn("equipment_unit_id", {field["key"] for field in manager.get_status()["missing"]})

        manager.process("水深300米。")
        self.assertIsNone(manager.task_state.get("equipment_unit_id"))
        self.assertEqual(manager.task_state.get("water_depth"), 300)

        manager.process(f"不用 {unit_id}，水深改为350米。")
        self.assertIsNone(manager.task_state.get("equipment_unit_id"))
        self.assertEqual(manager.task_state.get("water_depth"), 350)

        manager.process(f"具体机器人编号确定为 {unit_id}。")
        self.assertEqual(manager.task_state.get("equipment_unit_id"), unit_id)

    def test_restored_draft_keeps_the_unit_unselected(self):
        manager = DialogueManager(ScriptedLLM(
            plans=[make_plan("WRITE")],
            extractions=[
                extraction_result(slot_candidate("task_type", "采油树控制面板插入")),
                extraction_result(slot_candidate("equipment_type", "通用工作级深海机器人 250HP")),
            ],
        ))
        manager.process("准备做采油树控制面板插入，机器人单机编号待定。")
        restored = DialogueManager(ScriptedLLM(
            plans=[make_plan("WRITE")],
            extractions=[extraction_result(slot_candidate("water_depth", 300))],
        ))
        restored.slot_store.restore_snapshot(manager.slot_store.export_snapshot())
        restored._rebuild_cache()

        restored.process("水深300米。")

        self.assertIsNone(restored.task_state.get("equipment_unit_id"))
        self.assertEqual(restored.task_state.get("water_depth"), 300)

    def test_ordinary_unique_selection_keeps_its_automatic_assignment(self):
        llm = ScriptedLLM(
            plans=[make_plan("WRITE")],
            extractions=[
                extraction_result(slot_candidate("task_type", "采油树控制面板插入")),
                extraction_result(slot_candidate("equipment_type", "通用工作级深海机器人 250HP")),
            ],
        )
        manager = DialogueManager(llm)

        manager.process("准备做采油树控制面板插入，使用通用工作级深海机器人 250HP。")

        self.assertEqual(manager.task_state.get("equipment_unit_id"), "WROV-250-001")

    def test_truncated_unit_number_is_recovered_only_from_a_complete_registered_alias(self):
        for message, expected in (
            ("给我开个管缆巡检草稿，机器人就用观察级一号机。", "OBSROV-75-001"),
            ("给我开个管缆巡检草稿，机器人就用一号机。", None),
            ("给我开个管缆巡检草稿，机器人不要用观察级一号机。", None),
        ):
            with self.subTest(message=message):
                llm = ScriptedLLM(
                    plans=[make_plan("WRITE")],
                    extractions=[
                        extraction_result(slot_candidate("task_type", "管缆巡检")),
                        extraction_result(slot_candidate("equipment_unit_id", "一号机")),
                    ],
                )
                manager = DialogueManager(llm)

                manager.process(message)

                self.assertEqual(manager.task_state.get("equipment_unit_id"), expected)
