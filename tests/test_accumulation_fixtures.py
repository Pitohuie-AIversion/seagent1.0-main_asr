import os
import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch

import yaml

from tests.run_accumulation_integration_tests import (
    FORBIDDEN_PIPELINE_START,
    LIUHUA_COORDINATES,
    LINGSHUI_COORDINATES,
    SAFE_PIPELINE_END,
    SAFE_PIPELINE_START,
    build_burial_task,
    build_idempotent_publish_verifications,
    build_pipeline_task,
    build_robot_state,
    preserve_file_bytes,
    run_test_action,
    verify_collected_unit,
    verify_complete_pipeline_extraction,
    verify_end_time_order_hard_block,
    verify_past_start_time_soft_warning,
    verify_retired_vessel_does_not_block_update,
    build_tree_task,
)


ROOT = Path(__file__).resolve().parents[1]


def parse_point(value):
    latitude, longitude = value.strip("()").split(",")
    return float(latitude), float(longitude)


def contains(area, point):
    latitude, longitude = point
    return (
        area["lat_range"][0] <= latitude <= area["lat_range"][1]
        and area["lon_range"][0] <= longitude <= area["lon_range"][1]
    )


class AccumulationFixtureConsistencyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with (ROOT / "config/oilfield.yaml").open(encoding="utf-8") as stream:
            cls.environment = yaml.safe_load(stream)
        with (ROOT / "config/robot_fleet.yaml").open(encoding="utf-8") as stream:
            cls.fleet = yaml.safe_load(stream)

    def test_safe_pipeline_avoids_warning_areas(self):
        warning_areas = (
            self.environment["forbidden_areas"]
            + self.environment["dvl_bottom_lock_failure_areas"]
        )
        for point_text in (SAFE_PIPELINE_START, SAFE_PIPELINE_END):
            point = parse_point(point_text)
            self.assertFalse(
                any(contains(area, point) for area in warning_areas),
                f"safe pipeline point {point_text} overlaps a warning area",
            )

    def test_forbidden_pipeline_really_hits_forbidden_area(self):
        point = parse_point(FORBIDDEN_PIPELINE_START)
        self.assertTrue(
            any(contains(area, point) for area in self.environment["forbidden_areas"])
        )

    def test_oilfield_coordinates_match_seabed_baseline(self):
        oilfields = {item["id"]: item for item in self.environment["oil_fields"]}
        for field_id, point_text, seabed in (
            ("lingshui_17_2", LINGSHUI_COORDINATES, "soft"),
            ("liuhua_11_1", LIUHUA_COORDINATES, "soft"),
        ):
            field = oilfields[field_id]
            self.assertTrue(contains(field, parse_point(point_text)))
            self.assertEqual(field["seabed_type"], seabed)

    def test_factories_use_current_fleet_units(self):
        unit_ids = {item["unit_id"] for item in self.fleet["fleet_units"]}
        status_refs = {item["status_ref"] for item in self.fleet["fleet_units"]}
        self.assertIn("OBSROV-75-001", unit_ids)
        self.assertIn("WROV-250-001", unit_ids)
        self.assertIn("OBSROV-75-001", status_refs)
        self.assertIn("WROV-250-001", status_refs)
        self.assertIn("AUV-324cc-001", status_refs)
        self.assertIn("CRAWLER-1600-001", status_refs)
        self.assertIn("SPECIAL-600-001", status_refs)
        self.assertIn("LROV-150-001", status_refs)
        self.assertIn("OBSROV-75-001", build_pipeline_task())
        self.assertIn("管缆类型为海底油气管道", build_pipeline_task())
        self.assertIn("WROV-250-001", build_tree_task())
        self.assertIn(
            "OBSROV-75-001",
            build_tree_task(
                equipment_model="观察级深海机器人",
                unit_id="OBSROV-75-001",
            ),
        )
        self.assertIn(
            "CRAWLER-1600-001",
            build_burial_task(
                equipment_model="履带式海底重载作业机器人 1600HP",
                unit_id="CRAWLER-1600-001",
            ),
        )
        self.assertEqual(build_robot_state("now", turbidity=9)["turbidity"], 9)

    def test_unit_verifier_can_separate_resolution_from_completion(self):
        incomplete = {
            "collected": {"equipment_unit_id": "LROV-150-001"},
            "missing": ["cable_type"],
        }
        resolved_only = verify_collected_unit("LROV-150-001", require_complete=False)
        completed = verify_collected_unit("LROV-150-001")
        self.assertTrue(resolved_only(0, incomplete)[0])
        self.assertFalse(completed(0, incomplete)[0])
        self.assertTrue(
            completed(1, {**incomplete, "missing": []})[0]
        )

    def test_action_runner_propagates_callback_failures(self):
        self.assertEqual(run_test_action(lambda: (True, {"ok": True})), (True, ""))

        passed, message = run_test_action(lambda: (False, "state API unavailable"))
        self.assertFalse(passed)
        self.assertIn("state API unavailable", message)

        def raise_error():
            raise RuntimeError("state update crashed")

        passed, message = run_test_action(raise_error)
        self.assertFalse(passed)
        self.assertIn("RuntimeError", message)

    def test_complete_pipeline_verifier_checks_all_stable_values(self):
        response = {
            "task_type": "pipeline_inspection",
            "missing": [],
            "collected": {
                "task_type": "管缆巡检",
                "task_type_key": "pipeline_inspection",
                "equipment_family": "观察级深海机器人",
                "equipment_type": "观察级深海机器人 75HP",
                "equipment_name": "观察级深海机器人 75HP-001",
                "start_time": "2026-07-29T15:00:00",
                "end_time": "2026-07-29T20:00:00",
                "cable_type": "海底油气管道",
                "start_point": {"lat": 17.6, "lon": 111.0},
                "end_point": {"lat": 17.7, "lon": 111.1},
                "water_depth": 300.0,
                "equipment_unit_id": "OBSROV-75-001",
                "payload": ["多波束声呐系统"],
            },
        }

        self.assertTrue(verify_complete_pipeline_extraction(0, response)[0])

        response["collected"]["end_point"] = {"lat": 17.8, "lon": 111.2}
        passed, message = verify_complete_pipeline_extraction(0, response)
        self.assertFalse(passed)
        self.assertIn("end_point", message)

    def test_complete_pipeline_verifier_rejects_wrong_time_window(self):
        response = {
            "task_type": "pipeline_inspection",
            "missing": [],
            "collected": {
                "task_type": "管缆巡检",
                "task_type_key": "pipeline_inspection",
                "equipment_family": "观察级深海机器人",
                "equipment_type": "观察级深海机器人 75HP",
                "equipment_name": "观察级深海机器人 75HP-001",
                "start_time": "2026-07-29T15:00:00",
                "end_time": "2026-07-29T21:00:00",
                "cable_type": "海底油气管道",
                "start_point": {"lat": 17.6, "lon": 111.0},
                "end_point": {"lat": 17.7, "lon": 111.1},
                "water_depth": 300.0,
                "equipment_unit_id": "OBSROV-75-001",
                "payload": ["多波束声呐系统"],
            },
        }

        passed, message = verify_complete_pipeline_extraction(0, response)
        self.assertFalse(passed)
        self.assertIn("time_window", message)

    def test_constraint_verifiers_require_canonical_ids_and_publication_state(self):
        cases = (
            (
                verify_end_time_order_hard_block,
                "⛔ 硬性违规 [C031] 任务结束时间必须晚于任务开始时间",
                "C031",
            ),
            (
                verify_past_start_time_soft_warning,
                "⚠️ 软性警告 [C030] 任务开始时间不能早于当前时间",
                "C030",
            ),
        )
        for verifier, reply, constraint_id in cases:
            with self.subTest(constraint_id=constraint_id):
                response = {"done": False, "final_json": None, "reply": reply}
                self.assertTrue(verifier(0, response)[0])
                response["reply"] = response["reply"].replace(constraint_id, "C999")
                self.assertFalse(verifier(0, response)[0])
                response.update(done=True, final_json={"intent_id": "TI2026072901"})
                self.assertFalse(verifier(0, response)[0])

    def test_vessel_retirement_verifier_requires_the_requested_depth_update(self):
        response = {"done": False, "final_json": None, "collected": {"water_depth": 320}, "missing": []}
        self.assertTrue(verify_retired_vessel_does_not_block_update(1, response)[0])
        for override in (
            {"collected": {"water_depth": 300}},
            {"collected": {"water_depth": 320, "support_vessel": "海洋石油708"}},
            {"missing": ["support_vessel"]},
            {"reply": "硬性违规 C007"},
            {"done": True},
        ):
            with self.subTest(override=override):
                self.assertFalse(verify_retired_vessel_does_not_block_update(1, {**response, **override})[0])

    def test_idempotent_publish_verifier_detects_new_task_artifact(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            result_dir = Path(temp_dir)
            task_dir = result_dir / "task"
            history_dir = result_dir / "history"
            task_dir.mkdir()
            history_dir.mkdir()
            intent_id = "TI2026072901"
            task_file = task_dir / f"task_intent_{intent_id}.json"
            history_file = history_dir / f"history_{intent_id}.json"
            task_file.write_bytes(b"stable-task-intent")
            history_file.write_bytes(b"initial-history")
            response = {
                "done": True,
                "final_json": {"intent_id": intent_id, "task_id": "PI2026072901"},
                "reply": "任务已发布，无需重复发布。",
            }

            with (
                patch.dict(
                    os.environ,
                    {
                        "SEAGENT_VERIFY_ARTIFACTS": "1",
                        "SEAGENT_RESULT_DIR": str(result_dir),
                    },
                    clear=False,
                ),
                patch(
                    "tests.run_accumulation_integration_tests.verify_publish_result",
                    return_value=(True, ""),
                ),
            ):
                verifications = build_idempotent_publish_verifications()
                self.assertTrue(verifications[2](2, response)[0])
                self.assertTrue(verifications[3](3, response)[0])

                (task_dir / "task_intent_TI2026072902.json").write_bytes(b"duplicate")
                passed, message = verifications[3](3, response)
                self.assertFalse(passed)
                self.assertIn("created or rewrote", message)

    def test_state_file_guard_restores_existing_file_byte_for_byte(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = Path(temp_dir) / "state.yaml"
            original = b"robots:\n  OBSROV-75-001:\n    current_velocity: 0.3\n"
            state_file.write_bytes(original)
            with preserve_file_bytes(state_file):
                state_file.write_text("robots: {}\n", encoding="utf-8")
            self.assertEqual(original, state_file.read_bytes())

    def test_state_file_guard_removes_file_created_inside_context(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = Path(temp_dir) / "state.yaml"
            with preserve_file_bytes(state_file):
                state_file.write_text("robots: {}\n", encoding="utf-8")
            self.assertFalse(state_file.exists())

    def test_manual_docs_do_not_restore_stale_baselines(self):
        stale_tokens = (
            "localhost:8888",
            "localhost:6006",
            "2026-06-",
            "(19.8,113.5)",
            "(20.5,114.2)",
            "设备名称sealien_",
            '"robot_name":"sealien_',
        )
        for name in ("测试集05.md", "测试机.md"):
            text = (ROOT / "tests/test_accumulation" / name).read_text(encoding="utf-8")
            for token in stale_tokens:
                self.assertNotIn(token, text, f"{name} still contains {token}")


if __name__ == "__main__":
    unittest.main()
