"""Answer questions about registered unit numbers from the fleet catalog."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from src.constants import VALUE_LABELS_EN

if TYPE_CHECKING:
    from src.knowledge_retriever import KnowledgeBase
    from src.session.interaction_plan import InteractionPlan


_SERIAL = r"[0-9零〇一二两三四五六七八九十百]+号(?:机)?"
# Old plans can classify an inventory question as device status. Accept only a
# complete inventory predicate here; qualifiers such as “在线” change its meaning.
_INVENTORY = re.compile(
    rf"(?:(?:有|有无){_SERIAL}(?:机器人|设备)?|(?:有|登记了)(?:哪几|多少|几)台(?:机器人|单机|设备)?"
    r"|(?:哪些|其他|别的)(?:机器人|单机|设备)?(?:编号|机号)|(?:编号|机号)(?:还有|都有|有)?哪些)"
    r"(?:[,，]?(?:是吗|对吗|对吧|吗|么|呢))?[？?。！!]*$"
)
_ASK = re.compile(r"[?？]|吗|么|是否|是不是|对不对|对吧|有没有|有无|哪些|哪几|多少|几台|呢")
_STATUS = re.compile(r"可用|能用|空闲|状[态况]|在线|健康|故障|可选|适用|支持船|载荷|任务编号"
                     r"|\b(?:available|online|healthy|operational)\b", re.I)
_FLEET = re.compile(r"机队|全队|(?:所有|全部)(?:机器人|设备|型号)|fleet\b", re.I)
_DEVICE = re.compile(r"机器人|单机|型号|机队|ROV|AUV", re.I)
_IMPLICIT = re.compile(
    r"(?:请问|那|还|只|是不是|是否|目前|现在|当前|我们|所选|选中|选定|本次|这个|这款|这台|该"
    r"|机器人|型号|设备|单机|系列|都|有|的|[，,])*"
)
_SPEC = re.compile(r"(?<!\d)\d+(?:HP|CC|马力|匹)", re.I)


def match_unit_inventory_question(message: str) -> re.Match[str] | None:
    """Match a question ending in a registered-unit count or number predicate."""
    if not _ASK.search(message) or _STATUS.search(message):
        return None
    return _INVENTORY.search(re.sub(r"\s+", "", message))


def _variant_ids(kb: KnowledgeBase, selector: str) -> set[str]:
    """Resolve a catalog alias without task-fit or operational-state filtering."""
    alias, targets = kb._find_query_entity_targets(selector)
    if not alias or re.fullmatch(rf"{_SERIAL}|\d+", alias):
        return set()
    ids = set()
    for target in targets:
        _, variants = kb._robots_for_entity_target(target, None)
        ids.update(variant["variant_id"] for variant in variants)
    return ids


def _registration(row: dict, units: list[dict], english: bool, *, additional: bool = False) -> str:
    name = row["full_name"]
    if english:
        model = VALUE_LABELS_EN.get(name, row["variant_id"])
        ids = ", ".join(unit["unit_id"] for unit in units)
        prefix = "Additional units elsewhere in the fleet: " if additional else ""
        return f"{prefix}{model}: {ids or 'no registered units'}."
    labels = []
    for unit in units:
        serial = str(unit.get("serial_no") or "")
        number = str(int(serial)) if serial.isdecimal() else serial
        labels.append(f"{number} 号机（{unit['unit_id']}）" if number else unit["unit_id"])
    if not labels:
        return f"{name} 目前没有登记单机。"
    if additional:
        return f"整个机队中，{name} 还登记了 {'、'.join(labels)}。"
    quantifier = "只登记了" if len(labels) == 1 else "登记了"
    return f"{name} {quantifier} {'、'.join(labels)}。"


def fleet_unit_inventory_answer(
    message: str, kb: KnowledgeBase, task_state: dict, plan: InteractionPlan | None = None,
    lang: str = "zh",
) -> str | None:
    """Answer a read-only inventory inquiry without inferring a device selection."""
    text = re.sub(r"\s+", "", message or "")
    planned = plan is not None and plan.relation == "unit_inventory"
    predicate = match_unit_inventory_question(message)
    if not planned and not predicate:
        return None
    if _STATUS.search(message) or (plan is not None and plan.operation != "READ"):
        return None

    # Bare serials identify different units across models and cannot set the scope.
    subject = re.sub(_SERIAL, "", text)
    explicit = _variant_ids(kb, subject)
    whole_fleet = bool(_FLEET.search(subject))
    # “我们机器人只有1号是吗” leaves the scope implicit even if the planner
    # expands it to a model, unit ID or the whole fleet in subject_text.
    prefix = text[:predicate.start()] if predicate else ""
    implicit = predicate is not None and bool(_IMPLICIT.fullmatch(prefix))
    hint = (plan.subject_text or "").strip() if planned and not implicit else ""
    if hint and (_IMPLICIT.fullmatch(hint) or re.fullmatch(
        r"(?:the |this |that |our |selected |current )*(?:model|robots?|units?|devices?)", hint, re.I,
    )):
        implicit = True
        hint = ""
    if hint and not (explicit or whole_fleet):
        explicit = _variant_ids(kb, re.sub(_SERIAL, "", hint))
        whole_fleet = bool(_FLEET.search(hint))
    selected = (task_state.get("equipment_type") or task_state.get("equipment_unit_id")
                or task_state.get("equipment_family"))
    robots = kb.get_all_rovs()
    spec = _SPEC.search(subject) or _SPEC.search(hint)
    if spec:
        selector = re.sub(r"马力|匹", "HP", spec.group()).casefold()
        matches = {
            row["variant_id"] for row in robots
            if selector in {s.casefold() for s in _SPEC.findall(row["full_name"])}
        }
        explicit = explicit & matches if explicit else matches
        if not explicit:
            return (f"No registered model matches {spec.group()}." if lang == "en"
                    else f"机队清单里没有找到与“{spec.group()}”相符的型号。")

    if not (explicit or whole_fleet or implicit):
        if (predicate and re.search(r"型号|系列|型|机器人", prefix)) or (hint and hint in message):
            return ("Which registered robot model do you mean?" if lang == "en"
                    else "请确认你指的是哪个登记型号，或提供一台机器人的完整编号。")
        if not planned:
            return None
    if not (planned or explicit or whole_fleet or selected or _DEVICE.search(text)):
        return None

    scope = explicit or (_variant_ids(kb, selected) if selected and not whole_fleet else set())
    scoped = [row for row in robots if not scope or row["variant_id"] in scope]
    english = lang == "en"
    lines = []
    if not scope:
        count = sum(len(row["fleet_units"]) for row in scoped)
        lines.append(f"The fleet has {count} registered units." if english else f"整个机队共登记 {count} 台机器人。")
    lines.extend(_registration(row, row["fleet_units"], english) for row in scoped)

    if scope and not explicit and not whole_fleet and re.search(r"我们|机器人|\bour\b", message, re.I):
        # An implicit model in “我们机器人只有1号是吗” can also mean the whole fleet.
        serials = {u.get("serial_no") for row in scoped for u in row["fleet_units"]}
        for row in robots:
            others = [u for u in row["fleet_units"] if u.get("serial_no") not in serials]
            if others:
                lines.append(_registration(row, others, english, additional=True))
    return "\n".join(lines)
