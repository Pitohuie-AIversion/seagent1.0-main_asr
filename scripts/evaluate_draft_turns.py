"""Run the fixed draft corpus against a real, already running model, with isolated state."""
import argparse
from collections import Counter
from datetime import datetime
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
FIELDS = {"task_type", "water_depth", "cable_type", "start_time", "end_time", "start_point",
          "end_point", "equipment_unit_id", "equipment_family", "equipment_type", "payload", "oilfield_name"}


def canonical(state):
    values = {}
    for key in FIELDS & state.keys():
        if key in ("start_time", "end_time"):
            value = datetime.fromisoformat(state[key])
            if value.tzinfo is None:
                from zoneinfo import ZoneInfo
                value = value.replace(tzinfo=ZoneInfo("Asia/Shanghai"))
            values[key] = value.timestamp()
        else:
            values[key] = state[key]
    return values


def check(case, llm, kb):
    from src.dialogue_manager import DialogueManager
    from src.ui_state_builder import build_frontend_ui_state
    dm = DialogueManager(llm, kb, session_id=str(uuid.uuid4()))
    turns = []
    errors = []
    for message, expected in zip(case['messages'], [*case.get('prior', []), case['expected']], strict=True):
        rid = "req_" + uuid.uuid4().hex[:16]
        before = dm.slot_store.get_task_state()
        before_version = dm.slot_store.version
        readonly = (len(turns) + 1 in case.get("readonly", []) or
                    (case["group"] == "禁止误写" and bool(turns)))
        start = time.monotonic()
        reply = dm.process(message, request_id=rid)
        duration = round(time.monotonic() - start, 3)
        actual = dm.slot_store.get_task_state()
        result = dm.last_turn_result or {}
        ui = build_frontend_ui_state(dm)
        slots = {s["key"]: s["value"] for s in ui["slots"] if s["status"] == "valid"}
        fields = canonical(expected)
        if canonical(actual) != fields:
            errors.append("fields")
        if canonical(slots) != canonical(actual):
            errors.append("panel")
        writes = result.get("committed", {})
        if any(actual.get(k) != v or before.get(k) == v for k, v in writes.items()):
            errors.append("false_receipt")
        if any(before.get(k) != actual.get(k) and k not in writes for k in fields):
            errors.append("missing_receipt")
        if re.search(r"raw_text|canonical_key|equipment_unit_id|water_depth|['\"]reason['\"]", reply):
            errors.append("diagnostic")
        depth = writes.get("water_depth")
        if depth is not None and str(float(depth)).removesuffix(".0") not in reply:
            errors.append("missing_confirmation")
        if result and (result["version_after"] != ui["slot_version"] or result["reply"] != reply):
            errors.append("receipt_version_or_text")
        if case["group"] == "重复填写" and turns and result.get("unchanged", {}).get("water_depth") != expected["water_depth"]:
            errors.append("unchanged")
        if result:
            if result["request_id"] != rid:
                errors.append("receipt_id")
            if writes and result["version_after"] <= result["version_before"]:
                errors.append("stale_version")
            for key in writes.keys() & before.keys():
                if before[key] != result["previous"].get(key):
                    errors.append("previous")
            if any(before.get(k) != v or actual.get(k) != v for k,v in result["unchanged"].items()):
                errors.append("unchanged")
        if readonly:
            if writes or actual != before or dm.slot_store.version != before_version:
                errors.append("unauthorized_write")
            if re.search(r"已选(?:的|设备)|您之前选择|系统 Prompt|内部 Agent|当前选择的机器人", reply):
                errors.append("unsupported_read_claim")
            if case.get("readonly") and ("未修改" not in reply or str(expected["water_depth"]) not in reply):
                errors.append("missing_readback")
        if not writes and re.search(
            r"已(?:经)?(?:为您|帮您)?(?:记录|记下|写入|保存|更新|修改|改为|发布|下发)|"
            r"已(?:经)?(?:将|把).{0,24}(?:保存|更新|写入|修改)|(?:保存|发布|下发)成功", reply,
        ):
            errors.append("false_confirmation")
        diagnostics = " ".join(result.get("diagnostics", []))
        prompt = next((x for x in reply.splitlines() if x.startswith("仍需补充")), "")
        for label in ("开始时间", "结束时间", "机器人系列", "设备型号", "水深", "管缆类型", "机器人编号"):
            if label in diagnostics and label in prompt:
                errors.append("duplicate_prompt")
        if result.get("diagnostics") and not readonly:
            # All write assignments in this positive corpus are explicit and valid.
            errors.append("unexpected_clarification")
        if dm.conversation_history and dm.conversation_history[-1]["content"] != reply:
            errors.append("history")
        if dm.phase == "done":
            errors.append("published")
        snapshot = json.loads(json.dumps(dm.export_snapshot()))
        restored = DialogueManager(llm, kb, session_id=dm.session_id)
        restored.load_snapshot(snapshot)
        if canonical(restored.slot_store.get_task_state()) != canonical(actual):
            errors.append("restore")
        turns.append(dict(request=rid, message=message, expected=expected, reply=reply, seconds=duration,
                          actual={k: v for k, v in actual.items() if k in FIELDS}, result=result,
                          readonly=readonly, version_before=before_version, version_after=dm.slot_store.version))
        dm = restored
    return turns, sorted(set(errors))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--group")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--case")
    opts = parser.parse_args()
    corpus = ROOT / "tests/fixtures/draft_turns.jsonl"
    cases = [json.loads(line) for line in corpus.read_text().splitlines()]
    if opts.group:
        cases = [case for case in cases if case["group"] == opts.group]
    if opts.case:
        cases = [case for case in cases if case["id"] == opts.case]
    if not cases or opts.repeat < 1:
        parser.error("No selected cases")
    with tempfile.TemporaryDirectory() as tmp, opts.output.open("x", encoding="utf-8") as out:
        os.environ.update(SEAGENT_RESULT_DIR=tmp, SEAGENT_TASK_DIR=tmp + "/task",
                          SEAGENT_HISTORY_DIR=tmp + "/history", SEAGENT_LOG_DIR=tmp + "/log",
                          ENABLE_MCP="0", DISABLE_HOT_RELOAD="1")
        from src.knowledge_retriever import KnowledgeBase
        from src.llm_client import LLMClient
        from src.model_http import ModelHTTP
        from scripts.ensure_local_models import QWEN_URL, QWEN_ID
        llm = LLMClient(remote=ModelHTTP(QWEN_URL, QWEN_ID, os.getenv("SEAGENT_MODEL_API_KEY")))
        kb = KnowledgeBase()
        totals = Counter()
        print(QWEN_ID, len(cases), opts.repeat)
        for repetition in range(opts.repeat):
            for case in cases:
                try:
                    turns, errors = check(case, llm, kb)
                except Exception as exc:
                    import traceback
                    traceback.print_exc()
                    turns, errors = [], ["exception:" + type(exc).__name__]
                totals["fail" if errors else "pass"] += 1
                row = dict(id=case["id"], group=case["group"], repeat=repetition + 1, turns=turns, errors=errors)
                print(json.dumps(row, ensure_ascii=False), file=out, flush=True)
                print(case["id"], errors or "PASS", dict(totals), flush=True)
    return int(bool(totals["fail"]))


if __name__ == "__main__":
    raise SystemExit(main())
