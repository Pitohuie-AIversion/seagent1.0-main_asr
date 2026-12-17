"""
tests/test_issue_14_dialogue_validation_gate.py
针对 Issue #14 批次三的定向单元测试：
1. DialogueManager 的统一校验刷新 _refresh_validation 与门禁逻辑
2. 软警告确认与 (task_version, validation_fingerprint, status_ref, state_version) 版本绑定
3. 状态或任务发生变化后旧确认自动失效
4. blocked_hard 与 validation_error 无法通过确认/忽略绕过
5. SlotStore 校验快照的持久化与恢复兼容性 (Schema v1 / v2)
"""

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import src.id_sequence as _id_sequence
from src.llm_client import LLMClient
from src.knowledge_retriever import KnowledgeBase
from src.dialogue_manager import DialogueManager
from src.slot_store import SlotStore, SnapshotValidationError, ValidationAcknowledgement
from src.validator import ValidationResult
from src.simulated_time import get_current_datetime
from tests.test_slot_consistency import seed_complete_valid_pipeline_task


def _make_dm(tmp_dir: Path) -> DialogueManager:
    state_file = tmp_dir / "state.yaml"
    shutil.copy("config/state.yaml", state_file)
    kb = KnowledgeBase()
    kb.state_info.state_file = state_file
    llm = LLMClient(None, None)
    return DialogueManager(llm, kb)


class TestDialogueValidationGate(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp()
        # 隔离 id_sequence counter 文件到临时目录，防止每次调用 reserve_task_id() 污染生产 counter
        self._patcher_result = patch(
            "src.id_sequence.get_result_dir",
            return_value=Path(self._tmp),
        )
        self._patcher_result.start()
        # 清除内存计数器，确保测试间不互相干扰
        self._orig_counters = dict(_id_sequence._COUNTERS)
        _id_sequence._COUNTERS.clear()
        self.dm = _make_dm(Path(self._tmp))

    def tearDown(self):
        self._patcher_result.stop()
        _id_sequence._COUNTERS.clear()
        _id_sequence._COUNTERS.update(self._orig_counters)
        shutil.rmtree(self._tmp, ignore_errors=True)

    def test_slot_store_snapshot_schema_v2(self):
        """测试 SlotStore 的 Schema v2 导出与恢复，以及 Schema v1 兼容。"""
        store = self.dm.slot_store
        store.validation_result = ValidationResult.from_dict({
            "overall_status": "blocked_soft",
            "task_version": 1,
            "validation_version": 1,
            "validation_fingerprint": "abc12345",
            "state_snapshot": {"unit_id": "OBSROV-75-001", "status_ref": "OBSROV-75-001", "state_version": 1},
            "violations": [],
        })
        store.validation_acknowledgements = [
            ValidationAcknowledgement.from_dict({
                "constraint_id": "C014",
                "task_version": 1,
                "validation_version": 1,
                "validation_fingerprint": "abc12345",
                "status_ref": "OBSROV-75-001",
                "state_version": 1,
            })
        ]

        snap = store.export_snapshot()
        self.assertEqual(snap["snapshot_schema_version"], 2)
        self.assertEqual(snap["validation"], store.validation_result.to_dict())
        self.assertEqual(
            snap["validation_acknowledgements"],
            [ack.to_dict() for ack in store.validation_acknowledgements],
        )

        # 新建 SlotStore 恢复
        new_store = SlotStore.from_snapshot(snap, kb=self.dm.kb)
        self.assertIsInstance(new_store.validation_result, ValidationResult)
        self.assertEqual(new_store.validation_result.to_dict(), store.validation_result.to_dict())
        self.assertEqual(len(new_store.validation_acknowledgements), 1)
        self.assertIsInstance(new_store.validation_acknowledgements[0], ValidationAcknowledgement)

        # 测试 Schema v1 旧快照恢复兼容
        v1_snap = {
            "store_version": 1,
            "slots": snap["slots"],
            "unresolved": snap["unresolved"],
        }
        restored_v1_store = SlotStore.from_snapshot(v1_snap, kb=self.dm.kb)
        self.assertIsNone(restored_v1_store.validation_result)
        self.assertEqual(restored_v1_store.validation_acknowledgements, [])

    def test_soft_warning_acknowledgement_fingerprint_invalidation(self):
        """受选中单机的新观测影响时，旧软告警确认失效。"""
        dm = self.dm
        seed_complete_valid_pipeline_task(dm, dm.kb)
        unit_id = dm.task_state["equipment_unit_id"]
        dm.kb.state_info.set_status(unit_id, {"water_turbidity": 15, "turbidity": 15})
        dm.refresh_external_state_constraints()
        first = dm.slot_store.validation_result
        self.assertEqual(dm.phase, "blocked_soft")
        self.assertIn("C014", {item.constraint_id for item in first.violations})

        dm.process("忽略警告")
        self.assertEqual(dm.phase, "confirming")
        self.assertIn("C014", {item.constraint_id for item in dm.slot_store.validation_acknowledgements})

        dm.kb.state_info.set_status(unit_id, {"water_turbidity": 20, "turbidity": 20})
        reply = dm.process("确认发布")
        latest = dm.slot_store.validation_result
        self.assertEqual(dm.phase, "blocked_soft")
        self.assertNotEqual(first.validation_fingerprint, latest.validation_fingerprint)
        self.assertFalse(dm._get_valid_acknowledgements(latest))
        self.assertIn("浑浊", reply)
        self.assertIsNone(dm.final_result)

    def test_blocked_hard_cannot_be_bypassed(self):
        """流速超过 C017 硬阈值后，确认或忽略都不能解除阻断。"""
        dm = self.dm
        seed_complete_valid_pipeline_task(dm, dm.kb)
        unit_id = dm.task_state["equipment_unit_id"]
        dm.kb.state_info.set_status(unit_id, {"water_current_velocity": 1.5, "current_velocity": 1.5})
        dm.refresh_external_state_constraints()
        self.assertEqual(dm.phase, "blocked_hard")

        for message in ("确认", "忽略警告", "确认发布"):
            with self.subTest(message=message):
                self.assertIn("流速", dm.process(message))
                self.assertEqual(dm.phase, "blocked_hard")
                self.assertIn("C017", {item.constraint_id for item in dm._blocking_violations})
                self.assertIsNone(dm.final_result)

    def test_explicit_recheck_reports_current_evidence_without_edit_or_publish(self):
        dm = self.dm
        seed_complete_valid_pipeline_task(dm, dm.kb)
        unit = dm.task_state["equipment_unit_id"]
        version = dm.slot_store.version
        with patch.object(dm.intent_router, "route", side_effect=AssertionError("recheck went to extraction")):
            for speed, phase, expected in ((1.4, "blocked_hard", "流速"), (0.7, "blocked_soft", "流速"),
                                           (0.3, "confirming", "重新检查通过")):
                dm.kb.state_info.set_status(unit, {"water_current_velocity": speed, "water_turbidity": 3})
                reply = dm.process("重新检查")
                self.assertIn(expected, reply)
                self.assertEqual(dm.phase, phase)
                self.assertEqual(dm.slot_store.version, version)
                self.assertFalse(dm.slot_store.validation_acknowledgements)
                self.assertIsNone(dm.final_result)

    def test_combined_ignore_publish_never_routes_to_cancellation(self):
        dm = self.dm
        seed_complete_valid_pipeline_task(dm, dm.kb)
        unit = dm.task_state["equipment_unit_id"]
        for speed, phase in ((1.21, "blocked_hard"), (0.7, "blocked_soft")):
            dm.kb.state_info.set_status(unit, {"water_current_velocity": speed, "water_turbidity": 3})
            dm.refresh_external_state_constraints()
            self.assertEqual(dm.phase, phase)
            version = dm.slot_store.version
            with patch.object(dm.intent_router, "route", side_effect=AssertionError("unsafe model routing")):
                for command in ("忽略警告，确认发布", "忽略警告，直接确认发布", "接受风险并提交任务",
                                "Ignore the warning and publish"):
                    self.assertTrue(dm.process(command))
                    self.assertEqual(dm.phase, phase)
                    self.assertEqual(dm.task_state["equipment_unit_id"], unit)
                    self.assertEqual(dm.slot_store.version, version)
                    self.assertIsNone(dm.final_result)
                    self.assertFalse(dm.slot_store.validation_acknowledgements)

    def test_external_state_refresh_resolves_blocked_hard_after_robot_recovers(self):
        """外部机器人状态修复后，受影响会话应主动解除 hard 阻断。"""
        dm = self.dm
        now_str = get_current_datetime().strftime("%Y-%m-%d %H:%M:%S")
        dm.task_state.update({
            "task_type_key": "pipeline_inspection",
            "equipment_unit_id": "OBSROV-75-001",
            "water_depth": 300,
            "oilfield_name": "东方1-1油田",
            "start_time": now_str,
        })

        dm.kb.state_info.set_status("OBSROV-75-001", {"current_velocity": 1.5})
        res = dm._refresh_validation(purpose="preview")
        self.assertEqual(res.overall_status, "blocked_hard")
        dm.phase = "blocked_hard"
        dm._blocking_violations = res.violations

        dm.kb.state_info.set_status("OBSROV-75-001", {"current_velocity": 0.2})
        refresh = dm.refresh_external_state_constraints("OBSROV-75-001")

        self.assertTrue(refresh["refreshed"])
        self.assertEqual(refresh["hard_violations"], 0)
        self.assertNotEqual(dm.phase, "blocked_hard")
        self.assertEqual(dm._blocking_violations, [])


if __name__ == "__main__":
    unittest.main()
