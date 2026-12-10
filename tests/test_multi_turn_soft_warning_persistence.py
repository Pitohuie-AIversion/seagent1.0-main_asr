"""
tests/test_multi_turn_soft_warning_persistence.py

回归测试：验证用户在多轮任务收集交互中“忽略软警告”后的持久有效性。
场景：
1. 第一轮：输入任务信息触发软警告（如巡检起点附近的 C010 定位风险软警告），Phase -> blocked_soft；
2. 第二轮：用户输入“忽略警告”，Phase 放行恢复收集 -> collecting，软警告被写入 SlotStore.validation_acknowledgements；
3. 第三轮：用户补充下一个未填槽位（如“水深 350 米”），task_version 自增从 1 到 2，校验结果重新刷新；
4. 验证：
   - 之前已确认的软警告不会在第三轮再次触发 blocked_soft！
   - 之前忽略的软警告被判定为有效继承，UI 状态 constraint_state.ignored_soft_warnings 中包含该确认，soft_warnings 为空！
   - 流程正常推进，不重复弹窗骚扰用户。
"""

import unittest
from unittest.mock import patch, MagicMock

from src.dialogue_manager import DialogueManager
from src.knowledge_retriever import KnowledgeBase
from src.validator import ValidationResult, Violation
from src.ui_state_builder import build_frontend_ui_state
from tests.interaction_plan_support import ScriptedLLM, extraction_result, make_plan, slot_candidate
from tests.test_constraint_coverage_matrix import DVL_RISK_POINT
from tests.test_slot_consistency import seed_complete_valid_pipeline_task


class TestMultiTurnSoftWarningPersistence(unittest.TestCase):
    def setUp(self):
        self.mock_llm = MagicMock()
        self.mock_kb = MagicMock()
        # Mock 基础 schema 与配置
        self.mock_kb.get_all_task_type_values.return_value = ["pipeline_inspection"]
        
    def test_soft_warning_ack_persists_across_slot_updates(self):
        """在同一遥测版本、同一警告证据下，补充其他槽位后保留确认。"""
        kb = KnowledgeBase()
        llm = ScriptedLLM()
        dm = DialogueManager(llm, kb)
        seed_complete_valid_pipeline_task(dm, kb)
        dm.slot_store.slots["start_point"].value = dict(DVL_RISK_POINT)
        dm._rebuild_cache()
        dm.refresh_external_state_constraints()
        self.assertEqual(dm.phase, "blocked_soft")
        self.assertIn("C010", {item.constraint_id for item in dm._blocking_violations})

        self.assertIn("已记录您对当前软警告的确认", dm.process("忽略警告"))
        self.assertEqual(dm.phase, "confirming")
        before = dm.slot_store.version
        llm.queue_plan(make_plan("WRITE"))
        llm.queue_extraction(extraction_result(slot_candidate("water_depth", 350.0)))

        dm.process("把水深改成350米")

        self.assertGreater(dm.slot_store.version, before)
        self.assertEqual(dm.slot_store.get_task_state()["water_depth"], 350.0)
        self.assertEqual(dm.phase, "confirming")
        constraint = build_frontend_ui_state(dm)["constraint_state"]
        self.assertEqual(constraint["soft_warnings"], [])
        self.assertEqual({item["constraint_id"] for item in constraint["ignored_soft_warnings"]}, {"C010"})

    def test_external_state_refresh_auto_unblocks_constraints(self):
        """测试在 blocked_hard 或 blocked_soft 状态下，若管理员后台刷新了状态消除了违规，下一轮消息立刻自动解封并清空前后端警告。"""
        dm = DialogueManager(self.mock_llm, self.mock_kb)
        dm.task_state = {
            "task_type_key": "pipeline_inspection",
            "pipeline_type": "optical_fiber",
        }
        dm.phase = "blocked_hard"
        hard_v = Violation(
            constraint_id="C999",
            constraint_name="通信中断",
            message="设备掉线",
            severity="hard",
            related_fields=[],
        )
        dm._blocking_violations = [hard_v]
        dm.slot_store.validation_result = ValidationResult(
            overall_status="blocked_hard",
            validated_at="2026-08-18T09:00:00Z",
            task_version=1,
            validation_version=1,
            validation_fingerprint="fp_old",
            state_snapshot={"status_ref": "ref_offline", "state_version": 1},
            violations=[hard_v],
        )

        # 模拟后台管理员更新了遥测/状态文件，重新校验时违规已全部消除 (violations = [])
        clean_res = ValidationResult(
            overall_status="none",
            validated_at="2026-08-18T10:00:00Z",
            task_version=1,
            validation_version=2,
            validation_fingerprint="fp_clean",
            state_snapshot={"status_ref": "ref_online", "state_version": 2},
            violations=[],
        )
        def mock_clean_refresh(purpose="interactive", changed_fields=None):
            dm.slot_store.validation_result = clean_res
            return clean_res

        with patch.object(dm.intent_router, "route") as mock_route:
            mock_route_res = MagicMock()
            mock_route_res.dialogue_mode = "task_collection"
            mock_route_res.interaction_type = "QUERY"
            mock_route_res.interaction_plan = None
            mock_route.return_value = mock_route_res

            with patch.object(dm, "_refresh_validation", side_effect=mock_clean_refresh):
                reply = dm.process("确认")

        # 1. 验证 Phase 已经从 blocked_hard 自动跟随解封恢复为 collecting 或 confirming
        self.assertNotEqual(dm.phase, "blocked_hard")
        self.assertIn(dm.phase, ("collecting", "confirming"))
        self.assertEqual(len(dm._blocking_violations), 0)

        # 2. 验证 reply 中没有拒绝对话
        self.assertNotIn("重新校验发现硬约束", reply)

        # 3. 验证 ui_state 中 hard_violations 与 soft_warnings 均为空列表，右侧边栏卡片清空
        ui_state = build_frontend_ui_state(dm)
        cs = ui_state.get("constraint_state", {})
        self.assertEqual(len(cs.get("hard_violations", [])), 0)
        self.assertEqual(len(cs.get("soft_warnings", [])), 0)
        self.assertEqual(cs.get("status"), "none")


if __name__ == "__main__":
    unittest.main()
