"""Use an actual browser-created archive and a private telemetry file. No bridge."""
from datetime import timedelta
import json
from pathlib import Path
import sys

from src.knowledge_retriever import KnowledgeBase
from src.ros_execution import ExecutionReviewRequired, review_scheduled, task_time
from src.simulated_time import evaluate_at


def verify(intent, kb, normal):
    now = task_time(intent, "start") + timedelta(seconds=1)
    unit = intent["conditions"]["runtime_validation"]["task_state"]["equipment_unit_id"]
    outcomes = []
    for speed in (1.4, 0.3):
        with evaluate_at(now):
            kb.state_info.set_status(unit, {**normal, "water_current_velocity": speed})
        try:
            result = review_scheduled(intent, kb, now)
        except ExecutionReviewRequired as blocked:
            if intent["task"]["details"].get("operation") == "withdraw":
                assert "拔出" in str(blocked) and blocked.details["retry_allowed"] is False
                outcomes.append("blocked:withdraw")
                continue
            review = blocked.details["review"]
            assert speed > 1.2 and any(v["constraint_id"] == "C017" and v["severity"] == "hard"
                                       for v in review["violations"])
            outcomes.append("blocked:C017")
        else:
            assert speed == 0.3 and not result["risk_token"] and not result["review"]["violations"]
            outcomes.append("clear")
    if intent["task"]["details"].get("operation") == "withdraw":
        assert outcomes == ["blocked:withdraw", "blocked:withdraw"]
    else:
        assert outcomes == ["blocked:C017", "clear"]
    return outcomes


if __name__ == "__main__":
    from src.result_paths import get_task_dir
    intent = json.loads((get_task_dir()/f"task_intent_{sys.argv[1]}.json").read_text())
    kb = KnowledgeBase()
    kb.state_info.state_file = Path.cwd()/"review-state.yaml"
    print(json.dumps(verify(intent, kb, json.loads(Path("normal.json").read_text()))))
