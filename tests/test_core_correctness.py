"""Regressions for configuration, ROS startup, and absolute work-order time."""

from datetime import datetime, timezone
import subprocess
import sys

import pytest

import web_backend
from src import hot_reload, knowledge_retriever, simulated_time
from src.dialogue_manager import DialogueManager
from src.llm_client import LLMClient
from src.normalizer import FieldNormalizer
from src.output_builder import OutputBuilder
from src.relative_time_parser import parse_time_range
from src.task_intent_builder import TaskIntentBuilder


@pytest.mark.parametrize("field,value,match", [
    ("check_type", "misspelled", "check_type"),
    ("applies_to", ["unregistered_task"], "applies_to"),
    ("severity", "unknown", "severity"),
    ("thresholds", {"max_age_seconds": float("nan")}, "max_age_seconds"),
    ("thresholds", {"max_age_seconds": -5}, "max_age_seconds"),
    ("id", "C001", "duplicate"),
])
def test_invalid_constraint_cannot_start_or_replace_live_state(tmp_path, monkeypatch, field, value, match):
    import shutil
    import yaml

    for filename in ("task_schemas.yaml", "robot_fleet.yaml", "assets.yaml", "constraints.yaml", "oilfield.yaml"):
        shutil.copyfile(knowledge_retriever.CONFIG_DIR / filename, tmp_path / filename)
    monkeypatch.setattr(knowledge_retriever, "CONFIG_DIR", tmp_path)
    path = tmp_path / "constraints.yaml"
    old_kb = knowledge_retriever.KnowledgeBase()
    manager = DialogueManager(LLMClient(None, None), old_kb, session_id="active")
    manager.conversation_history = [{"role": "user", "content": "已输入的草稿"}]
    monkeypatch.setattr(web_backend, "_shared_kb", old_kb)
    monkeypatch.setattr(web_backend, "_sessions_manager", {"active": manager})
    rules = yaml.safe_load(path.read_text())
    next(rule for rule in rules["constraints"] if rule["id"] == "C019")[field] = value
    path.write_text(yaml.safe_dump(rules))
    with pytest.raises(ValueError, match=match) as error:
        knowledge_retriever.KnowledgeBase()
    assert "constraints.yaml" in str(error.value)
    success, message, reloaded = hot_reload.perform_reload([str(path)])
    assert not success and "constraints.yaml" in message and not reloaded
    assert web_backend._shared_kb is old_kb
    assert web_backend._sessions_manager["active"] is manager
    assert manager.conversation_history[0]["content"] == "已输入的草稿"


@pytest.mark.parametrize("first,second", [
    ("src.review_events", "mcp.core.bridge_service"),
    ("src.ros_execution", "mcp.core.bridge_service"),
    ("mcp.core.bridge_service", "src.review_events"),
])
def test_ros_execution_imports_in_a_fresh_process(first, second):
    result = subprocess.run([sys.executable, "-c", f"import {first}\nimport {second}"],
                            capture_output=True, text=True, timeout=35)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("start", [
    "2026-12-14T09:00:00-05:00", "2026-12-14T14:00:00Z", "2026-12-14T22:00:00+08:00",
])
def test_work_order_timestamps_agree_across_offsets(start):
    from src.ros_execution import ExecutionReviewRequired, check_schedule, task_time

    normalized = FieldNormalizer._normalize_datetime(start)
    assert normalized and OutputBuilder._validate_datetime(normalized)
    assert OutputBuilder._validate_datetime("2026-02-30T22:00:00+08:00") is None
    # The unqualified end is on the next day in the legacy Beijing convention.
    end = "2026-12-15T00:00:00"
    interval = parse_time_range(normalized, None, end)
    assert interval.success and interval.duration.total_seconds == 7200

    builder = TaskIntentBuilder(None)
    intent = {"time": {"start": builder._normalize_task_time(normalized), "end": end}}
    instant = datetime(2026, 12, 14, 14, tzinfo=timezone.utc)
    assert task_time(intent, "start") == instant
    with pytest.raises(ExecutionReviewRequired, match="计划时间"):
        check_schedule(intent, instant.replace(hour=13))
    check_schedule(intent, instant)
    with pytest.raises(ExecutionReviewRequired, match="窗口已经结束"):
        check_schedule(intent, instant.replace(hour=16))


def test_simulation_progress_uses_monotonic_time(monkeypatch):
    clock = simulated_time.SimulatedTime()
    now = datetime(2026, 12, 14, 13, tzinfo=timezone.utc)
    elapsed = {"monotonic": 100, "wall": 1000}
    monkeypatch.setattr(simulated_time.time, "monotonic", lambda: elapsed["monotonic"])
    monkeypatch.setattr(simulated_time.time, "time", lambda: elapsed["wall"])
    clock.set_current_time(now)
    elapsed.update(monotonic=110, wall=1010)
    first = clock.get_current_time()
    assert (first - now).total_seconds() == 10
    elapsed.update(monotonic=120, wall=600)
    assert (clock.get_current_time() - first).total_seconds() == 10
