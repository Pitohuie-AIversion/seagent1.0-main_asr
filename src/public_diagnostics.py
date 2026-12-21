"""Keep planner explanations and model diagnostics out of business messages."""
from __future__ import annotations

import json
import re
import unicodedata


_METADATA = re.compile(
    r"\b(?:has_task|slot_candidates|reason_code|clarification_reason|needs_clarification|"
    r"request_scope|raw_text|raw_value|canonical_key|normalized_value|dialogue_mode|task_type_key|"
    r"query_intent|write_segments|read_segments|expected_slots|pending_action|interaction_plan|"
    r"LLM_ROUTE_FAILURE_CLARIFY|VALIDATION_FALLBACK_CLARIFY|LOW_CONFIDENCE_CLARIFY)\b"
    r"|(?:confidence|置信度|operation|schema_version|source_policy|traceback|exception)[\"' ]*[:=：]"
    r"|Traceback \(most recent call last\)|(?:ValueError|RuntimeError|TimeoutError|KeyError):"
    r"|(?:^|\n)\s*(?:system prompt|模型判定|内部分析|内部诊断|路由结果)\s*[:：]", re.I)
_NUMBER = re.compile(r"[+-]?(?:(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?\s*%?|nan|inf|null|none|true|false)[。.;；]?", re.I)


def internal_text(text):
    """Only inspect model prose / diagnostic entries, never committed values or IDs."""
    normalized = unicodedata.normalize("NFKC", str(text)).strip()
    return bool(_METADATA.search(normalized) or _NUMBER.fullmatch(normalized))


def model_answer(text, english):
    if internal_text(text) or not isinstance(text, str):
        return ("I couldn't verify that answer. Please rephrase your question." if english
                else "未能核实这次回答，请换一种说法再问一次。")
    return text


def separate_notes(items, internal):
    """Keep original notes in the private snapshot, not in the validation pipeline.

    Standalone extraction clients still receive the original diagnostics.
    No model reason, score or free text may act as a validation result.
    """
    if not isinstance(items, list):
        return []
    if internal is None:
        return list(items)
    for item in items:
        text = json.dumps(item, ensure_ascii=False) if isinstance(item, (list, dict)) else str(item).strip()
        if text and text not in internal:
            internal.append(text)
    return []


_TOPICS = (
    (r"水深|深度|\bdepth\b", "水深", "water depth"),
    (r"井口|wellhead", "井口编号", "wellhead ID"),
    (r"管缆类型|电缆类型|cable type", "管缆类型", "cable type"),
    (r"开始时间|start time", "开始时间", "start time"),
    (r"结束时间|end time", "结束时间", "end time"),
    (r"机器人|设备|机号|robot|vehicle", "机器人", "robot"),
    (r"工具|载荷|payload|tools?", "携带工具", "tools"),
)


def clarification(message, *, has_draft, english, failed=False):
    """Select a question from the user's words and actual state, never model prose."""
    if failed:
        return ("I couldn't process this request. Please try again." if english
                else "暂时无法处理这条消息，请稍后重试。")
    if re.search(r"暂停|停一下|暂停执行|\bpause\b", message, re.I):
        return ("Do you want to pause a published task or stop editing the draft?" if english
                else "您想暂停已发布任务，还是暂时停止编辑草稿？")
    for pattern, zh, en in _TOPICS:
        if re.search(pattern, message, re.I):
            if has_draft:
                return (f"Do you want to check or change the {en} in this draft?" if english
                        else f"您想查看当前草稿的{zh}，还是修改{zh}？")
            return (f"Are you asking about {en} or creating a task? To create one, specify the task type."
                    if english else f"您想咨询{zh}，还是创建任务？如需创建，请说明任务类型。")
    if has_draft:
        return ("What would you like to check or change in this draft?" if english
                else "您想查询什么信息，还是修改当前任务草稿中的某一项？")
    return ("Are you asking a question or creating a task? To create one, specify the task type."
            if english else "您想咨询问题，还是创建任务？如需创建，请说明任务类型。")
