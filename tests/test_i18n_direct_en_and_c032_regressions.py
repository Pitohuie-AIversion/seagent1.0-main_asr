"""
Regression tests for:
- R1: C032 (future_task_runtime_notice) & constraint card EN/ZH localization in ui_state_builder
- R2: Native English DialogueManager replies (time query, off-topic gate, identity, catalog, receipts)
- R3: Sequential ordered list numbering across bullet sublists in receipt_builder & markdown-renderer.js
- R4: English canonical value normalization, Confirm Payload selection, task-insights.js EN separators, and web route EN messages
"""

from __future__ import annotations

import json
import re
import subprocess
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from src.constants import canonicalize_english_value
from src.dialogue_manager import DialogueManager
from src.extraction.normalizer import FieldNormalizer
from src.handlers.grounding.receipt_builder import (
    build_authoritative_receipt,
    compose_final_reply,
    repair_missing_field_block,
)
from src.knowledge_retriever import KnowledgeBase
from src.session.ui_state_builder import build_frontend_ui_state
from src.slots.slot_store import Slot
from src.temporal.simulated_time import get_simulated_time

ROOT = Path(__file__).resolve().parent.parent
CJK_RE = re.compile(r"[\u4e00-\u9fff]")


@pytest.fixture(scope="module")
def shared_kb():
    return KnowledgeBase()


def test_r1_c032_future_task_runtime_notice_localized_in_en_and_zh(shared_kb, monkeypatch):
    sim = get_simulated_time()
    prev_time = sim.get_current_time()
    try:
        sim.set_current_time(datetime(2026, 11, 27, 17, 15, 16, tzinfo=ZoneInfo("Asia/Shanghai")))
        fake_llm = SimpleNamespace(chat=lambda *a, **kw: "")
        dm = DialogueManager(fake_llm, shared_kb, session_id="test_c032_i18n")
        req_schema = dm.builder.get_schema("pipeline_inspection", dm.mode)
        dm.slot_store.init_task_slots(req_schema)
        slots = dm.slot_store.clone_slots()
        slots["task_type"] = Slot("task_type", value="管缆巡检", value_type="string", status="valid", source="user_input", raw_value="pipeline inspection")
        slots["start_time"] = Slot("start_time", value="2026-11-27T20:00:00", value_type="datetime", status="valid", source="user_input", raw_value="2026-11-27 20:00:00")
        slots["end_time"] = Slot("end_time", value="2026-11-27T23:00:00", value_type="datetime", status="valid", source="user_input", raw_value="2026-11-27 23:00:00")
        dm.slot_store.commit_transaction(slots, [], request_id="req_c032", expected_version=dm.slot_store.version)
        dm.task_state = dm.slot_store.get_task_state()
        dm.task_state["task_type_key"] = "pipeline_inspection"
        dm._last_built_json = dm.slot_store.get_built_json()
        dm._refresh_validation(purpose="preview")

        ui_en = build_frontend_ui_state(dm, lang="en")
        soft_en = ui_en["constraint_state"]["soft_warnings"]
        c032_en = next((w for w in soft_en if w.get("constraint_id") == "C032" or w.get("code") == "C032"), None)
        assert c032_en is not None, f"Expected C032 soft warning, got {soft_en}"
        assert c032_en["check_type"] == "future_task_runtime_notice"
        assert not CJK_RE.search(c032_en["constraint_name"]), c032_en["constraint_name"]
        assert not CJK_RE.search(c032_en["message"]), c032_en["message"]
        assert "2026-11-27" in c032_en["message"]
        assert CJK_RE.search(c032_en["constraint_name_localized"]["zh"])
        assert not CJK_RE.search(c032_en["constraint_name_localized"]["en"])
        assert CJK_RE.search(c032_en["message_localized"]["zh"])
        assert not CJK_RE.search(c032_en["message_localized"]["en"])

        ui_zh = build_frontend_ui_state(dm, lang="zh")
        c032_zh = next(w for w in ui_zh["constraint_state"]["soft_warnings"] if w.get("code") == "C032")
        assert CJK_RE.search(c032_zh["constraint_name"])
        assert CJK_RE.search(c032_zh["message"])
    finally:
        sim.set_current_time(prev_time)


def test_r2_native_english_fast_paths_and_receipts_preserve_zh_mode(shared_kb):
    from tests.interaction_plan_support import make_plan
    fake_llm = SimpleNamespace(
        chat=lambda *a, **kw: "",
        classify_interaction=lambda *a, **kw: make_plan("READ", query_intent="GENERAL_CHAT"),
    )
    dm = DialogueManager(fake_llm, shared_kb, session_id="test_r2_native_en")

    # 1. Standalone time query
    reply_time_en = dm.process("What is the current system time?", lang="en")
    assert not CJK_RE.search(reply_time_en), reply_time_en
    assert "simulated time" in reply_time_en.lower()

    reply_time_zh = dm.process("现在系统时间是多少？", lang="zh")
    assert CJK_RE.search(reply_time_zh)

    # 2. Off-topic rejection gate
    reply_off_en = dm.process("Write a Python script for stock trading", lang="en")
    assert not CJK_RE.search(reply_off_en), reply_off_en
    assert "subsea" in reply_off_en.lower()

    reply_off_zh = dm.process("帮我写一段股票量化交易代码", lang="zh")
    assert CJK_RE.search(reply_off_zh)

    # 3. Authoritative receipt & missing block in EN vs ZH
    missing = [
        {"key": "cable_type", "label": "管缆类型", "allowed_values": ["海底油气管道", "电力电缆", "光纤通信缆"]},
        {"key": "start_point", "label": "起始点经纬度"},
        {"key": "end_point", "label": "结束点经纬度"},
    ]
    saved_state = {
        "task_type": "管缆巡检",
        "start_time": "2026-11-27T20:00:00",
        "end_time": "2026-11-27T23:00:00",
    }
    visible_updates = {"end_time": "2026-11-27T23:00:00"}
    draft_en = (
        "still required the following 3 key parameters:\n"
        "1. **Cable Type**\n"
        "- Subsea oil and gas pipeline\n"
        "1. **Start Coordinates**\n"
        "- Example: 19.8°N, 113.5°E"
    )
    repaired_en = repair_missing_field_block(draft_en, missing, visible_updates, saved_state, lang="en")
    assert "1. **Cable Type**" in repaired_en
    assert "2. **Start Coordinates**" in repaired_en
    assert "3. **End Coordinates**" in repaired_en
    assert not CJK_RE.search(repaired_en), repaired_en

    receipt_en, parts_en, _, _, has_hard, has_soft, _, _ = build_authoritative_receipt(
        accepted_updates=visible_updates,
        unresolved_inputs=[],
        missing_fields=missing,
        task_state=saved_state,
        lang="en",
    )
    final_en = compose_final_reply(
        "The task end time has been set to **2026-11-27 23:00:00**.",
        parts_en,
        receipt_en,
        blocked_hard=has_hard,
        blocked_soft=has_soft,
        lang="en",
    )
    assert "✅ Recorded:" in final_en
    assert "Pipeline Inspection" in final_en
    assert "Still required:" in final_en
    assert not CJK_RE.search(final_en), final_en

    # 4. WriteReplyGrounder future-scheduled deferred notice in EN has zero CJK
    from src.handlers.grounding.write_reply_grounder import WriteReplyGrounder
    grounded_future_en = WriteReplyGrounder.ground_write_reply(
        "Task schedule updated.",
        accepted_updates=visible_updates,
        unresolved_inputs=[],
        missing_fields=missing,
        task_state=saved_state,
        constraint_context={"type": "soft", "runtime_validation_deferred": True, "violations": []},
        lang="en",
    )
    assert "future-scheduled task" in grounded_future_en
    assert not CJK_RE.search(grounded_future_en), grounded_future_en


def test_r3_markdown_renderer_preserves_ordered_list_numbering_with_sublists():
    script = """
    const assert = require('assert');
    const fs = require('fs');
    const path = require('path');
    const vm = require('vm');

    const root = process.cwd();
    const markedSrc = fs.readFileSync(path.join(root, 'frontend/vendor/marked/marked.umd.js'), 'utf8');
    const rendererSrc = fs.readFileSync(path.join(root, 'frontend/js/markdown-renderer.js'), 'utf8');

    const windowObj = {
      DOMPurify: {
        sanitize(html, cfg) {
          assert(cfg.ALLOWED_ATTR.includes('start'), 'ALLOWED_ATTR must include start');
          return html;
        },
      },
    };
    windowObj.window = windowObj;
    const ctx = vm.createContext(windowObj);
    vm.runInContext(markedSrc, ctx);
    vm.runInContext(rendererSrc, ctx);

    const sample = [
      'The following **3 key parameters** are still required:',
      '',
      '1. **Cable Type**',
      '',
      '- Subsea oil and gas pipeline',
      '- Power cable',
      '- Fiber optic communication cable',
      '',
      '1. **Start Point Coordinates**',
      '',
      '- Example: 19.8°N, 113.5°E',
      '',
      '1. **End Point Coordinates**',
      '',
      '- Example: 19.8°N, 113.5°E',
      '',
      'Please provide the above information to proceed.',
    ].join('\\n');

    const html = ctx.SEAgentMarkdown.render(sample, 'bot');
    const olCount = (html.match(/<ol>/g) || []).length;
    assert.strictEqual(olCount, 1, 'Expected a single continuous <ol>, got HTML: ' + html);
    assert(html.includes('<ul>'), 'Expected nested <ul> inside <ol> items');
    assert(html.includes('<strong>Cable Type</strong>'));
    assert(html.includes('<strong>Start Point Coordinates</strong>'));
    assert(html.includes('<strong>End Point Coordinates</strong>'));
    """
    proc = subprocess.run(["node", "-e", script], cwd=str(ROOT), capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"Node markdown test failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"


def test_r4_english_value_normalization_and_task_insights_colon():
    assert canonicalize_english_value("Subsea Oil/Gas Pipeline") == "海底油气管道"
    assert canonicalize_english_value("Subsea oil and gas pipeline") == "海底油气管道"
    assert canonicalize_english_value("HD Underwater Camera") == "高清水下摄像机"

    normalizer = FieldNormalizer()
    res_cable = normalizer.normalize(
        "Subsea Oil/Gas Pipeline",
        ["海底油气管道", "电力电缆", "光纤通信缆"],
        field_type="string",
    )
    assert res_cable == "海底油气管道"

    res_depth = normalizer.normalize("300 meters", None, field_type="number")
    assert res_depth == 300

    # Verify task-insights.js uses ASCII ': ' in English mode and localizes risk detail
    script = """
    const assert = require('assert');
    const fs = require('fs');
    const path = require('path');
    const vm = require('vm');

    const src = fs.readFileSync(path.join(process.cwd(), 'frontend/js/task-insights.js'), 'utf8');
    const elements = {};
    function makeEl(id = '') {
      return {
        id, className: '', textContent: '', hidden: false, open: false, isConnected: true, dataset: {},
        attributes: {},
        children: [],
        append(...nodes) { this.children.push(...nodes); },
        replaceChildren(...nodes) { this.children = [...nodes]; },
        setAttribute(k, v) { this.attributes[k] = v; },
        addEventListener() {},
        querySelector() { return null; },
        classList: { add() {}, remove() {}, toggle() {} },
      };
    }
    ['taskNextStepCard', 'taskNextStepTitle', 'taskNextStepBody', 'taskChangesCard', 'taskChangesList',
     'confirmationSummary', 'confirmationReview', 'turnReceipt', 'turnReceiptSummary', 'turnReceiptBody',
     'constraintsCard'].forEach(id => { elements[id] = makeEl(id); });

    const win = {
      document: {
        getElementById: (id) => elements[id] || null,
        createElement: (tag) => makeEl(tag),
        querySelectorAll: () => [],
      },
    };
    win.window = win;
    const ctx = vm.createContext(win);
    vm.runInContext(src, ctx);

    ctx.SEAgentTaskInsights.beginTurn();
    ctx.SEAgentTaskInsights.updateState({
      session_id: 's1',
      ui_state: {
        phase: 'collecting',
        slots: [{ key: 'water_depth', status: 'valid', value: 200 }],
        constraint_state: {},
      },
    }, 'en', { origin: 'reply' });

    ctx.SEAgentTaskInsights.beginTurn();
    ctx.SEAgentTaskInsights.updateState({
      session_id: 's1',
      ui_state: {
        phase: 'blocked_soft',
        slots: [{ key: 'water_depth', status: 'invalid', value: 200, raw_value: '9999m', candidate_value: 9999 }],
        constraint_state: {
          soft_warnings: [{
            code: 'C032',
            message: '中文软警告',
            message_localized: { zh: '中文软警告', en: 'English localized soft warning' },
          }],
        },
      },
    }, 'en', { origin: 'reply' });

    const detailNode = elements.taskNextStepBody.children[1];
    assert.strictEqual(detailNode.textContent, 'English localized soft warning');
    const afterText = elements.taskChangesList.children[0].children[2].textContent;
    assert(!afterText.includes('：'), 'English describe() must not contain fullwidth colon: ' + afterText);
    assert(afterText.includes('Input: 9999m'), afterText);
    assert(afterText.includes('Previous value: 200'), afterText);
    """
    proc = subprocess.run(["node", "-e", script], cwd=str(ROOT), capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"Node task-insights test failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
