"""
src/handlers/grounding/receipt_builder.py - 权威客观回执构建、候选投影与回复组装器
"""

from __future__ import annotations

import re
from typing import Any

from src.constants import FIELD_LABELS
from src.extraction import coord_parser
from .field_grounder import FACT_FIELD_ALIASES, ground_blocked_publish_instructions


def filter_robot_selection_unresolved(
    unresolved_items: list,
    accepted_updates: dict | None,
) -> list:
    """清理机器人选择迁移后的 unresolved 噪声。

    equipment_class 已经是内部派生元数据，不再是 schema 采集字段；同一个
    raw phrase 如果已被 family/type/unit 成功写入，下游层级对同 raw 的失败
    fan-out 也不应继续展示给用户。
    """
    if not unresolved_items:
        return []

    accepted_raws: set[str] = set()
    for key, info in (accepted_updates or {}).items():
        if key not in {
            "equipment_family",
            "equipment_type",
            "equipment_unit_id",
            "equipment_name",
        }:
            continue
        raw = info.get("raw_value") if isinstance(info, dict) else (info.get("raw") if isinstance(info, dict) else None)
        value = info.get("value") if isinstance(info, dict) else info
        for val in (raw, value):
            if val is not None and str(val).strip():
                accepted_raws.add(str(val).strip().lower())

    filtered: list = []
    for item in unresolved_items:
        text = str(item)
        if "equipment_class" in text:
            continue
        key = getattr(item, "field", None) or (item.get("field") if isinstance(item, dict) else None)
        if key == "equipment_class":
            continue
        match = re.search(
            r"(equipment_family|equipment_type|equipment_unit_id|equipment_name) 表达“([^”]+)”",
            text,
        )
        if match and match.group(2).strip().lower() in accepted_raws:
            continue
        raw = getattr(item, "raw", None) or (item.get("raw") if isinstance(item, dict) else None)
        raw_str = str(raw or "").strip().lower()
        if raw_str and raw_str in accepted_raws and key in {
            "equipment_family",
            "equipment_type",
            "equipment_unit_id",
        }:
            continue
        if item not in filtered:
            filtered.append(item)
    return filtered


def project_legacy_equipment_class_candidate(
    candidate: dict,
    task_type_key: str | None = None,
    task_state: dict | None = None,
    kb: Any = None,
) -> dict | None:
    """将旧 equipment_class 候选安全投影为 family 候选，保留原始决策元数据。"""
    if not isinstance(candidate, dict):
        return candidate
    raw_value = candidate.get("raw_value", candidate.get("normalized_value"))
    normalized_value = candidate.get("normalized_value", raw_value)

    if kb is None and hasattr(task_type_key, "get_robot_classes"):
        kb, task_type_key = task_type_key, None

    class_id = None
    if kb and hasattr(kb, "_resolve_class_key"):
        class_id = kb._resolve_class_key(str(normalized_value or ""))
        if not class_id and raw_value is not None:
            class_id = kb._resolve_class_key(str(raw_value))
    elif kb and hasattr(kb, "get_robot_classes"):
        raw_class = candidate.get("value") or candidate.get("candidate") or normalized_value
        classes = kb.get_robot_classes() if kb else {}
        class_info = classes.get(str(raw_class), {}) if raw_class else {}
        families = class_info.get("families", [])
        if len(families) == 1:
            family_key = families[0]
            family_config = (
                kb.get_robot_families().get(family_key, {})
                if hasattr(kb, "get_robot_families")
                else {}
            )
            projected = dict(candidate)
            projected["canonical_key"] = "equipment_family"
            projected["target_field"] = "equipment_family"
            projected["candidate"] = family_key
            projected["value"] = family_key
            projected["normalized_value"] = (
                family_config.get("name")
                or family_config.get("full_name")
                or family_key
            )
            projected["display_name"] = family_config.get("name") or family_key
            projected["canonical_class"] = raw_class
            projected["resolution_method"] = "legacy_class_to_single_family"
            return projected
        return None

    if not class_id or not task_type_key or not kb:
        return None

    try:
        domain = kb.get_feasible_robot_selection_domain(
            task_type_key,
            task_state,
        )
    except Exception:
        return None

    class_node = next(
        (
            item
            for item in domain.get("classes", [])
            if item.get("class_id") == class_id
        ),
        None,
    )
    families = class_node.get("families", []) if class_node else []
    if len(families) != 1:
        return None
    family = families[0]
    projected = dict(candidate)
    projected["canonical_key"] = "equipment_family"
    projected["normalized_value"] = family.get("full_name") or family.get("family_id")
    projected.setdefault("raw_value", raw_value)
    projected["resolution_method"] = "legacy_class_to_single_family"
    return projected


def _indent_list_continuations(body: str) -> str:
    """Indent continuation bullets/lines inside a numbered item so CommonMark keeps one <ol>."""
    lines = body.splitlines()
    if len(lines) <= 1:
        return body
    out = [lines[0]]
    for sub in lines[1:]:
        stripped = sub.lstrip()
        if not stripped:
            continue
        if len(sub) - len(stripped) < 4:
            out.append(f"    {stripped}")
        else:
            out.append(sub)
    return "\n".join(out)


def repair_missing_field_block(
    reply: str,
    missing_fields: list[dict] | None,
    visible: dict,
    task_state: dict,
    lang: str = "zh",
) -> str:
    """Repair broken collection lists using actual missing slots, keeping useful questions."""
    if missing_fields is None:
        return reply
    norm_lang = "en" if str(lang or "zh").lower().startswith("en") else "zh"
    from src.constants import FIELD_LABELS_EN, get_field_label
    missing = {item["key"]: item for item in missing_fields
               if isinstance(item, dict) and item.get("key") and item.get("type") not in ("auto", "fixed")}
    aliases = {alias: key for key, names in FACT_FIELD_ALIASES.items() for alias in names}
    aliases.update({label: key for key, label in FIELD_LABELS.items()})
    aliases.update({label: key for key, label in FIELD_LABELS_EN.items()})
    aliases.update({str(item.get("label") or key): key for key, item in missing.items()})
    aliases.update({"载荷": "payload", "水深": "water_depth", "Water Depth": "water_depth"})
    labels = "|".join(re.escape(alias) for alias in sorted(aliases, key=len, reverse=True))
    heading = re.compile(
        r"(?:(?:还需|仍需|需要).{0,15}(?:以下|下列)\s*(\d+)\s*个.{0,8}(?:参数|字段|信息)"
        r"|(?:need(?:ed)?(?:\s+you)?\s+to\s+confirm|still\s+required|require(?:s|d)?|provide)\s+(?:the\s+following\s+)?(\d+)\s+(?:key\s+|required\s+)?(?:parameters?|fields?|items?))"
        r"(?::|：|\b)",
        re.IGNORECASE,
    )
    numbered = re.compile(r"^\s*(\d+)[.)、]\s*(.+)$")
    field = re.compile(rf"^(?:{labels})(?=\s*[：:（(\n]|$)", re.IGNORECASE)
    lines = reply.splitlines()
    result = []
    i = 0
    while i < len(lines):
        title = heading.search(re.sub(r"[*_`]", "", lines[i]))
        if not title:
            result.append(lines[i])
            i += 1
            continue
        expected_count = int(title[1] or title[2])
        j, entries = i + 1, []
        while j < len(lines):
            if not lines[j].strip():
                j += 1
                continue
            plain_line = re.sub(r"[*_`]", "", lines[j])
            item = numbered.match(plain_line)
            name = field.match(item[2]) if item else None
            if item and name:
                raw_item = numbered.match(lines[j])
                body = raw_item[2] if raw_item else f"**{item[2]}**"
                matched_key = aliases.get(name[0])
                if not matched_key:
                    matched_key = next((k for a, k in aliases.items() if a.lower() == name[0].lower()), None)
                entries.append((int(item[1]), matched_key, body))
                j += 1
                continue
            boundary = re.match(
                r"\s*(?:#{1,6}\s|[|]|✅|⚠️|当前已保存|仍需补充|任务尚未发布|"
                r"请(?:补充|提供|确认)(?:以上|上述)|请回复|请逐项|请核对|您可以|随后|接下来|"
                r"Recorded:|Currently saved:|Still required:|The task has not been published|"
                r"Please provide the above)",
                plain_line,
                re.IGNORECASE,
            )
            if entries and not boundary and not heading.search(plain_line):
                number, key, body = entries[-1]
                entries[-1] = (number, key, body + "\n" + lines[j])
                j += 1
                continue
            break
        keys = [key for _, key, _ in entries if key]
        saved = {**task_state, **visible}
        invalid = (
            [number for number, _, _ in entries] != list(range(1, expected_count + 1))
            or len(keys) != len(set(keys))
            or any(key not in missing and saved.get(key) not in (None, [], "") for key in keys)
            or not missing
        )
        if not invalid:
            result.extend(lines[i:j])
            i = j
            continue
        if missing:
            selected = list(missing.items())[:3]
            if norm_lang == "en":
                result.append(f"Next, please confirm the following {len(selected)} parameter(s):")
                originals = {key: _indent_list_continuations(body) for _, key, body in entries if key in missing}
                for number, (key, item) in enumerate(selected, 1):
                    label = get_field_label(key, "en")
                    body = originals.get(key, f"**{label}**: Please provide {label}.")
                    result.append(f"{number}. {body}")
            else:
                result.append(f"接下来，还需要您补充以下 {len(selected)} 个参数：")
                originals = {key: _indent_list_continuations(body) for _, key, body in entries if key in missing}
                for number, (key, item) in enumerate(selected, 1):
                    label = item.get("label") or FIELD_LABELS.get(key, key)
                    body = originals.get(key, f"**{label}**：请提供{label}。")
                    result.append(f"{number}. {body}")
        i = j
    return "\n".join(result)


def build_authoritative_receipt(
    *,
    accepted_updates: dict,
    unresolved_inputs: list,
    missing_fields: list[dict] | None = None,
    display_updates: dict | None = None,
    task_state: dict | None = None,
    constraint_context: dict | None = None,
    actual_model_reply: str = "",
    lang: str = "zh",
) -> tuple[str, list[str], dict, list, bool, bool, list[str], list]:
    """构建权威客观回执文本及元数据。"""
    norm_lang = "en" if str(lang or "zh").lower().startswith("en") else "zh"
    from src.constants import get_field_label, translate_value_label
    context = constraint_context or {}
    violations = context.get("violations") or []
    severities = {
        v.get("severity") if isinstance(v, dict) else getattr(v, "severity", None)
        for v in violations
    }
    has_hard = "hard" in severities or str(context.get("type", "")).startswith("hard")
    has_soft = "soft" in severities or str(context.get("type", "")).startswith("soft")
    visible = {key: value for key, value in accepted_updates.items() if key in FIELD_LABELS}
    resolved_labels = {FIELD_LABELS[key] for key in visible} | {get_field_label(key, "en") for key in visible}
    unresolved = []
    for item in unresolved_inputs:
        text = str(item).strip()
        if not text:
            continue
        if any(label in text for label in resolved_labels) and (
            "无法解析" in text or "Invalid datetime format" in text
        ):
            continue
        if has_hard or has_soft:
            text = ground_blocked_publish_instructions(
                text, hard=has_hard, include_guidance=False,
            )
        if text and text not in unresolved:
            unresolved.append(text)

    def _label(k: str) -> str:
        return get_field_label(k, norm_lang)

    def _fmt_val(k: str, val: Any) -> str:
        raw_disp = coord_parser.format_slot_display_value(k, val, lang=norm_lang)
        return translate_value_label(raw_disp, lang=norm_lang) if norm_lang == "en" else raw_disp

    parts = []
    if visible:
        if norm_lang == "en":
            committed = [
                f"{_label(key)}: {'Cleared' if value == [] else _fmt_val(key, (display_updates or {}).get(key, value))}"
                for key, value in visible.items()
            ]
            parts.append("✅ Recorded: " + "; ".join(committed) + ".")
        else:
            committed = [
                f"{FIELD_LABELS[key]}：{'已清空' if value == [] else coord_parser.format_slot_display_value(key, (display_updates or {}).get(key, value))}"
                for key, value in visible.items()
            ]
            parts.append("✅ 已记录：" + "；".join(committed) + "。")
    else:
        parts.append("No task fields were modified this turn." if norm_lang == "en" else "本轮未写入任务状态。")
    if unresolved:
        cleaned_unresolved = [str(u).rstrip("。；;，,\n ") for u in unresolved if u]
        if norm_lang == "en":
            parts.append("⚠️ Unrecorded or pending clarification: " + "; ".join(cleaned_unresolved) + ".")
        else:
            parts.append("⚠️ 未写入或仍需确认：" + "；".join(cleaned_unresolved) + "。")

    retained = []
    retained_keys = ["task_type", "wellhead_id", "equipment_type", "payload", "start_time", "end_time", "support_vessel"]
    retained_keys.extend(key for key, aliases in FACT_FIELD_ALIASES.items()
                         if any(alias in str(actual_model_reply) for alias in aliases))
    if "水深" in str(actual_model_reply) or "depth" in str(actual_model_reply).lower():
        retained_keys.append("water_depth")
    for key in dict.fromkeys(retained_keys):
        value = (task_state or {}).get(key)
        if key in visible or value is None:
            continue
        if norm_lang == "en":
            retained.append(f"{_label(key)}: {_fmt_val(key, value)}")
        else:
            retained.append(f"{FIELD_LABELS[key]}：{coord_parser.format_slot_display_value(key, value)}")
    if retained:
        if norm_lang == "en":
            parts.append("Currently saved: " + "; ".join(retained) + ".")
        else:
            parts.append("当前已保存：" + "；".join(retained) + "。")

    for violation in violations:
        def field(name: str, default: str = "") -> str:
            return violation.get(name, default) if isinstance(violation, dict) else getattr(violation, name, default)
        severity = field("severity")
        has_hard = has_hard or severity == "hard"
        has_soft = has_soft or severity == "soft"
        if norm_lang == "en" and hasattr(violation, "localized_message"):
            message = violation.localized_message("en") or field("message")
        elif norm_lang == "en" and isinstance(violation, dict) and isinstance(violation.get("message_localized"), dict):
            message = violation["message_localized"].get("en") or field("message")
        else:
            message = field("message")
        code = field("constraint_id") or field("code")
        if message and severity == "hard":
            sep = ": " if norm_lang == "en" else "："
            detail = f"⚠️ {code + sep if code else ''}{message}"
            if detail not in parts:
                parts.append(detail)

    labels = [
        (_label(item["key"]) if (norm_lang == "en" and item.get("key")) else str(item.get("label") or item.get("key")))
        for item in (missing_fields or [])
        if isinstance(item, dict) and (item.get("label") or item.get("key"))
    ]
    if labels:
        if norm_lang == "en":
            parts.append("Still required: " + ", ".join(labels[:3]) + ".")
        else:
            parts.append("仍需补充：" + "、".join(labels[:3]) + "。")
    if has_hard or str(context.get("type", "")).startswith("hard"):
        parts.append(
            "The task has not been published yet; please resolve the hard constraint issues above first."
            if norm_lang == "en"
            else "任务尚未发布，请先修正上述硬约束问题。"
        )
    elif has_soft or str(context.get("type", "")).startswith("soft"):
        parts.append(
            'The task has not been published yet and soft warnings remain. Review the side panel to adjust parameters, or reply "Ignore soft warnings" to acknowledge them and continue.'
            if norm_lang == "en"
            else "任务尚未发布，仍有软警告待处理。请查看右侧看板后修改相关参数；如接受这些软警告，可明确回复“忽略软警告”后继续。"
        )
    elif missing_fields is not None and not labels:
        if unresolved:
            parts.append(
                "The task has not been published yet; please address the unrecorded or pending items above first."
                if norm_lang == "en"
                else "任务尚未发布，请先处理上述未写入或待确认的信息。"
            )
        else:
            parts.append(
                "All required fields are collected and the task has not been published yet. Please review the draft before confirming publication."
                if norm_lang == "en"
                else "所有必填字段已收集完成，任务尚未发布。请核对草稿后再确认发布。"
            )

    receipt = "\n".join(parts)
    return receipt, parts, visible, unresolved, has_hard, has_soft, labels, violations


def compose_final_reply(
    scrubbed: str,
    parts: list[str],
    receipt: str,
    *,
    blocked_hard: bool,
    blocked_soft: bool,
    lang: str = "zh",
) -> str:
    """融合自然语言文本与权威客观回执。"""
    norm_lang = "en" if str(lang or "zh").lower().startswith("en") else "zh"
    if blocked_hard and "请先修正上述硬约束问题，再继续校验；当前不能确认发布。" in scrubbed:
        parts = ["任务尚未发布。" if part == "任务尚未发布，请先修正上述硬约束问题。" else part
                 for part in parts]
    elif blocked_soft and "如接受这些软警告，请先明确回复“忽略软警告”，待系统重新校验后再确认发布。" in scrubbed:
        parts = ["任务尚未发布，仍有软警告待处理。请查看右侧看板。" if part.startswith("任务尚未发布，仍有软警告待处理。") else part
                 for part in parts]

    deduped_parts = [part for part in parts if part not in scrubbed]

    final_receipt = "\n".join(deduped_parts)
    if not scrubbed:
        return receipt

    no_write_sentinel = "No task fields were modified this turn." if norm_lang == "en" else "本轮未写入任务状态。"
    if scrubbed in (no_write_sentinel, no_write_sentinel.rstrip("."), "本轮未写入任务状态。", "本轮未写入任务状态"):
        return receipt

    combined = f"{scrubbed}\n{final_receipt}".strip()
    combined = re.sub(r"([。！？])\1+", r"\1", combined)
    return combined
