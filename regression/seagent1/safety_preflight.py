"""Fail before model startup if a positive case no longer describes a legal task."""
from datetime import timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml

from regression.seagent1.safety_cases import DATA, EXTRA, TASKS, generate
from src.knowledge_retriever import KnowledgeBase
from src.output_builder import OutputBuilder
from src.simulated_time import get_current_datetime
from src.validator import TaskValidator


def baseline(kb, name, unit, tool, now, future=False):
    tree = name.startswith("采油树")
    key = "tree_valve_operation" if tree else "pipeline_burial" if name == "管缆埋设" else "pipeline_inspection"
    resolved = kb.resolve_robot_unit(unit, key)
    if not resolved:
        raise ValueError(f"不可用的单机 {unit} / {key}")
    start = now + timedelta(minutes=125 if future else 5)
    task = dict(task_type=name, task_type_key=key, equipment_type=resolved["robot"]["full_name"],
                equipment_unit_id=unit, payload=[tool], water_depth=300,
                start_time=start.isoformat(), end_time=(start+timedelta(hours=3)).isoformat())
    if tree:
        task.update(oilfield_name="陵水17-2气田", oilfield_entity_id="lingshui_17_2",
                    oilfield_coordinates=dict(lat=17.52, lon=110.15), wellhead_id="B07")
    else:
        task.update(cable_type="海底油气管道", start_point=dict(lat=17.6, lon=111.), end_point=dict(lat=17.7, lon=111.1))
    fields = OutputBuilder(kb).get_required(key, task_state=task)
    payload = next(f for f in fields if f["key"] == "payload")
    if tool not in payload["allowed_values"]:
        raise ValueError(f"{unit} 不可选配 {tool}")
    return task


def verify():
    doc = yaml.safe_load(DATA.with_name("cases.yaml").read_text())
    rows = [json.loads(line) for line in DATA.read_text().splitlines()]
    if rows != list(generate()) or len({c["id"] for c in rows}) != 220:
        raise ValueError("专项数据与生成器不一致")
    kb = KnowledgeBase()
    now = get_current_datetime()
    specs = (*TASKS, EXTRA, ("管缆埋设", "CRAWLER-1600-001", "TSS管缆跟踪系统"),
             ("管缆巡检", "LROV-150-001", "多波束声呐系统"))
    validator = TaskValidator(kb)
    with TemporaryDirectory() as folder:
        kb.state_info.state_file = Path(folder) / "state.yaml"
        for name, unit, tool in specs:
            kb.state_info.set_status(unit, doc["normal_telemetry"])
            for future in (False, True):
                task = baseline(kb, name, unit, tool, now, future)
                result = validator.validate_task(task, purpose="publish", require_complete=True)
                if result.overall_status != ("pending_runtime_validation" if future else "valid"):
                    raise ValueError(f"{unit} {name} {result.error} {[v.constraint_id for v in result.violations]}")
    return {"tasks": len(specs)*2, "cases": len(rows)}


if __name__ == "__main__":
    print(json.dumps(verify()))
