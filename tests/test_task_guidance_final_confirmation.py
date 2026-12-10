"""
tests/test_task_guidance_final_confirmation.py

最终发布与软警告确认的安全边界测试：
- 普通确认词不得发布任务；
- 只有最终发布确认路径可以调用 publisher；
- 软警告确认与最终发布必须分离；
- 忽略软警告后不得把自动字段列为 missing。
"""

import unittest
from unittest.mock import patch

from src.dialogue_manager import DialogueManager
from src.knowledge_retriever import KnowledgeBase
from tests.interaction_plan_support import ScriptedLLM, make_plan


class TestTaskGuidanceFinalConfirmation(unittest.TestCase):
    def setUp(self):
        self.llm = ScriptedLLM(
            plans=[
                make_plan("WRITE", warning_action="acknowledge"),
            ]
        )
        self.kb = KnowledgeBase()
        self.dm = DialogueManager(self.llm, self.kb, session_id="test_sess_confirm")

    def test_02_confirming_phase_with_haode_does_not_publish(self):
        """2. confirming + “好的” -> phase 仍为 confirming，不调用 publish"""
        self.dm.phase = "confirming"
        with patch.object(self.dm, "_handle_final_publish_confirmation", side_effect=AssertionError("Publish should not be called")):
            reply = self.dm.process("好的")
        self.assertEqual(self.dm.phase, "confirming")
        self.assertIn("当前任务尚未发布", reply)
        self.assertIn("确认发布", reply)

    def test_03_confirming_phase_with_queren_does_not_publish(self):
        """3. confirming + “确认” -> phase 仍为 confirming，不调用 publish"""
        self.dm.phase = "confirming"
        with patch.object(self.dm, "_handle_final_publish_confirmation", side_effect=AssertionError("Publish should not be called")):
            reply = self.dm.process("确认")
        self.assertEqual(self.dm.phase, "confirming")
        self.assertIn("当前任务尚未发布", reply)

    def test_04_confirming_phase_with_queren_fabu_triggers_publish(self):
        """4. confirming + “确认发布” -> 进入正式 publish handler"""
        self.dm.phase = "confirming"
        with patch.object(self.dm, "_handle_final_publish_confirmation", return_value="任务下发成功") as mock_pub:
            reply = self.dm.process("确认发布")
        mock_pub.assert_called_once()
        self.assertEqual(reply, "任务下发成功")

    def test_05_blocked_soft_phase_with_queren_fabu_does_not_ignore_warning(self):
        """5. blocked_soft + “确认发布” -> 不生成 soft acknowledgement，保持 blocked_soft"""
        self.dm.phase = "blocked_soft"
        reply = self.dm.process("确认发布")
        self.assertEqual(self.dm.phase, "blocked_soft")
        self.assertIn("当前仍存在软警告", reply)
        self.assertIn("接受当前软警告", reply)

    def test_06_blocked_soft_phase_with_hulve_jianguo_creates_acknowledgement(self):
        """6. blocked_soft + “忽略警告” -> 触发 soft warning 确认逻辑"""
        self.dm.phase = "blocked_soft"
        with patch.object(self.dm, "_handle_soft_warning_confirmation", return_value="已忽略警告") as mock_ack:
            reply = self.dm.process("忽略警告")
        mock_ack.assert_called_once()
        self.assertEqual(reply, "已忽略警告")

    def test_07_soft_ack_missing_slots_never_contain_auto_or_fixed_fields(self):
        """7. blocked_soft -> 忽略警告 -> missing 为空 -> confirming -> missing 中无 task_id / intent_id / internal_id"""
        from tests.test_slot_consistency import seed_complete_valid_pipeline_task

        seed_complete_valid_pipeline_task(self.dm, self.kb)
        unit_id = self.dm.task_state["equipment_unit_id"]
        self.kb.state_info.set_status(unit_id, {"water_turbidity": 15, "turbidity": 15})
        self.dm.refresh_external_state_constraints()
        self.assertEqual(self.dm.phase, "blocked_soft")
        reply = self.dm._handle_soft_warning_confirmation("忽略警告", "req_test_07")

        self.assertEqual(self.dm.phase, "confirming")
        missing_keys = [m["key"] if isinstance(m, dict) else str(m) for m in self.dm._last_missing]
        self.assertNotIn("task_id", missing_keys)
        self.assertNotIn("intent_id", missing_keys)
        self.assertNotIn("internal_id", missing_keys)
        self.assertEqual(len(missing_keys), 0)
        self.assertIn("任务尚未发布", reply)
        self.assertIn("确认发布", reply)
        self.assertEqual(self.llm.chat_calls, [])



if __name__ == "__main__":
    unittest.main()
