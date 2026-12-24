"""Stable chat receipts. Delivery evidence lives in the dispatch journal."""
import json

from .task_time import BEIJING_TZ, task_instant


def archive_headline(start, english):
    try:
        instant = task_instant(start) if isinstance(start, str) else None
        when = instant.astimezone(BEIJING_TZ).strftime("%Y-%m-%d %H:%M:%S") if instant else ""
    except (ValueError, OverflowError):
        when = ""
    if english:
        schedule = f" Planned start: {when} (Beijing time)." if when else ""
        return "Task published. Work order archived." + schedule + " See the worksheet for dispatch status."
    schedule = f"计划开工时间为北京时间 {when}。" if when else ""
    return "✅ 工单已发布归档。" + schedule + "下发状态请查看任务工作单。"


# Previous releases embedded a time-dependent assertion in a static receipt.
# Only project known application-generated receipts, never edit the saved audit.
_LEGACY = {
    "✅ 信息收集完成，当前为【立即执行任务】，工单已发布归档。": False,
    "✅ 信息收集完成，当前为【未来规划任务】，已加入计划池。": False,
    "Task published.": True,
    "Task published for future execution.": True,
}


def receipt_view(content):
    """Return a display-only receipt and localized titles for verified app templates."""
    if not isinstance(content, str):
        return content, None
    title, _, body = content.partition("\n")
    if title not in _LEGACY and not title.startswith(("✅ 工单已发布归档。", "Task published. Work order archived.")):
        return content, None
    try:
        fields = json.loads(body)
    except ValueError:
        return content, None
    if not isinstance(fields, dict) or not fields.get("intent_id"):
        return content, None
    start = fields.get("start_time")
    titles = {"zh": archive_headline(start, False), "en": archive_headline(start, True)}
    if title in _LEGACY:
        title = titles["en" if _LEGACY[title] else "zh"]
    elif title not in titles.values():
        return content, None
    return title + "\n" + body, titles


def display_history(history):
    rows = []
    for row in history or ():
        if isinstance(row, dict) and row.get("role") == "assistant":
            content, titles = receipt_view(row.get("content"))
            if titles:
                row = dict(row, content=content, archive_titles=titles)
        rows.append(row)
    return rows
