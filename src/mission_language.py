"""English labels and explicit commands for the existing mission workflow."""

import re


EN_FIELD_LABELS = {
    "task_id": "Task ID",
    "task_type": "Task type",
    "start_time": "Start time",
    "end_time": "End time",
    "cable_position": "Cable position",
    "cable_type": "Cable type",
    "start_point": "Start coordinates",
    "end_point": "End coordinates",
    "water_depth": "Water depth (m)",
    "equipment_class": "Robot class",
    "equipment_family": "Robot family",
    "equipment_type": "Robot model",
    "equipment_name": "Equipment name",
    "equipment_unit_id": "Robot unit ID",
    "payload": "Payload",
    "support_vessel": "Support vessel",
    "oilfield_name": "Oilfield",
    "oilfield_coordinates": "Oilfield coordinates",
    "wellhead_id": "Wellhead ID",
}

EN_MISSION_VALUES = {
    "管缆巡检": "Pipeline inspection",
    "管缆埋设": "Pipeline burial",
    "采油树控制面板插入": "Subsea tree control-panel insertion",
    "采油树控制面板拔出": "Subsea tree control-panel removal",
    "海底油气管道": "Subsea oil and gas pipeline",
    "电力电缆": "Power cable",
    "光纤通信缆": "Fiber-optic cable",
    "多波束声呐系统": "Multibeam sonar",
    "海洋石油681": "HYSY681",
}

EN_CONSTRAINT_MESSAGES = {
    "C031": "End time must be after start time.",
    "C032": "Future task. Live environment and telemetry checks are deferred to the execution window.",
    "C033": "The pipeline inspection start and end coordinates coincide or are too close. Enter distinct route endpoints.",
}


def wants_english_reply(message: str, language: str | None = None) -> bool:
    if language in ("en", "zh"):
        return language == "en"
    return bool(re.search(r"[a-zA-Z]{2,}", message) and not re.search(r"[\u3400-\u9fff]", message))


def is_chinese_prose(text: str) -> bool:
    """Identify a reply written in Chinese while allowing isolated catalog names."""
    chinese = len(re.findall(r"[\u3400-\u9fff]", text))
    return chinese >= 10 and chinese > 2 * len(re.findall(r"[A-Za-z]{2,}", text))


def english_command(message: str) -> str:
    """Return a normalized standalone English command, excluding questions."""
    if re.fullmatch(r"\s*[a-zA-Z]+(?:\s+[a-zA-Z]+)*[.!]*\s*", message):
        return " ".join(message.strip().rstrip(".!").lower().split())
    return ""


def english_constraint_message(violation) -> str:
    identifier = violation.constraint_id
    if identifier in EN_CONSTRAINT_MESSAGES:
        return f"[{identifier}] {EN_CONSTRAINT_MESSAGES[identifier]}"
    fields = ", ".join(EN_FIELD_LABELS.get(field, field) for field in violation.related_fields)
    return f"[{identifier}] {violation.severity.capitalize()} constraint" + (f" involving {fields}." if fields else ".")
