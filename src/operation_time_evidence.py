"""Keep workflow urgency out of operation time candidates."""

import re
from datetime import datetime

from .relative_time_parser import parse_relative_datetime

_WORKFLOW_ACTION = (
    r"(?:下达|下发|派发|发布|提交|安排|"
    r"(?:新建|创建|建立|建|开|生成|准备)[^，,。；;！？!?\n]{0,18}(?:草稿|工单|任务))"
)
_WORKFLOW_IMMEDIACY = re.compile(
    r"(?:现在|当前|此刻|此时|马上|立刻|立即)"
    r"(?=\s*(?:(?:就|先|帮我|为我|替我|给我|请|立即|马上|立刻)\s*)*" + _WORKFLOW_ACTION + r")"
)
_DRAFT_CREATION_DATE = re.compile(
    r"(?:今天|明天|后天)"
    r"(?=\s*(?:(?:就|先|帮我|为我|替我|给我|请)\s*)*"
    r"(?:新建|创建|建立|建|开|生成|准备)[^，,。；;！？!?\n]{0,18}草稿)"
)
_CLAUSE_BREAK = re.compile(r"[，,。；;！？!?\n]")
_OPERATION_EDGE = {
    "start_time": re.compile(r"开工|施工开始|开始时间|开始(?:作业|执行|巡检)|(?:巡检|作业|执行)[^，,。]{0,16}开始"),
    "end_time": re.compile(r"收工|完工|结束时间|(?:巡检|作业|施工)结束|结束(?:作业|巡检|施工)"),
}
_WORKFLOW_ONLY = re.compile(_WORKFLOW_ACTION)
_INSTANT_WORD = re.compile(r"现在|当前|此刻|此时|马上|立刻|立即")
_ISO_TIME = re.compile(
    r"(?<!\d)\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?"
    r"(?:Z|[+-]\d{2}:\d{2})?(?!\d)"
)
OPERATION_TIME_EVIDENCE = "operation_time_evidence"


def _parse_source(source: str, reference: datetime) -> str | None:
    absolute = _ISO_TIME.findall(source)
    if len(absolute) == 1:
        try:
            return datetime.fromisoformat(absolute[0]).isoformat(timespec="seconds")
        except ValueError:
            return None
    if absolute:
        return None
    return parse_relative_datetime(source, reference)


def _point_evidence(
    raw: str, key: str, clauses: list[str], reference: datetime,
) -> tuple[str, str] | None:
    # Prefer the clause for this boundary so a bare hour can inherit its date.
    other_key = "end_time" if key == "start_time" else "start_time"
    explicit = [
        (clause, value)
        for clause in clauses
        if _OPERATION_EDGE[key].search(clause) and not _OPERATION_EDGE[other_key].search(clause)
        if (value := _parse_source(clause, reference))
    ]
    if raw:
        for source, value in reversed(explicit):
            if raw in source:
                return source, value
        if not _INSTANT_WORD.search(raw) and any(
            raw in clause and not _OPERATION_EDGE[other_key].search(clause) for clause in clauses
        ):
            if value := _parse_source(raw, reference):
                return raw, value
    # A bad candidate can be replaced by one unambiguous operation time.
    return explicit[0] if len(explicit) == 1 else None


def scope_operation_times(candidates: list, message: str, reference: datetime) -> tuple[list, str]:
    """Remove scheduling evidence belonging to draft creation or dispatch."""
    masked = _DRAFT_CREATION_DATE.sub("", _WORKFLOW_IMMEDIACY.sub("", message))
    if masked == message:
        return candidates, message

    clauses = [
        clause.strip()
        for clause in _CLAUSE_BREAK.split(masked)
        if clause.strip() and (
            not _WORKFLOW_ONLY.search(clause)
            or any(edge.search(clause) for edge in _OPERATION_EDGE.values())
        )
    ]
    scoped = []
    for candidate in candidates:
        raw_key = candidate.get("canonical_key") if isinstance(candidate, dict) else None
        key = raw_key.strip() if isinstance(raw_key, str) else ""
        if key not in _OPERATION_EDGE:
            scoped.append(candidate)
            continue
        raw = candidate.get("raw_value")
        evidence = _point_evidence(raw.strip() if isinstance(raw, str) else "", key, clauses, reference)
        if evidence:
            source, value = evidence
            scoped.append({
                **candidate,
                "raw_value": source,
                "normalized_value": value,
                "resolution_method": OPERATION_TIME_EVIDENCE,
            })
    return scoped, "，".join(clauses)
