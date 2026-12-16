"""Published dialogue control. Only verified outcomes may describe execution."""
from .mission_language import wants_english_reply

ACTIONS = {
    "pause": ("暂停", "pause"), "stop": ("停止", "stop"),
    "cancel": ("取消", "cancel"), "abort": ("终止", "abort"),
}
_DIRECT = {phrase: action for action, (zh, en) in ACTIONS.items()
           for phrase in (zh + "当前任务", en + " this task")}
OUTCOMES = {"pending_updated", "not_sent", "blocked", "unknown", "transmitted", "confirmed", "not_applied"}


def classify(item, *_):
    if not item:
        return None
    outcome = item["outcome"]
    state = {"pending_updated": "ok", "confirmed": "ok", "blocked": "blocked",
             "not_sent": "error"}.get(outcome, "attention")
    return state, outcome


def direct_action(message):
    return _DIRECT.get(message.strip().rstrip("。.!！").lower())


def receipt(request_id, intent_id, action, result):
    """Do not expose adapter errors, credentials or model-generated status text."""
    outcome = result.get("outcome")
    if result.get("action") != action or outcome not in OUTCOMES:
        outcome = "unknown"
    item = dict(request_id=request_id, intent_id=intent_id, action=action, outcome=outcome)
    if outcome in {"transmitted", "confirmed", "unknown"} and type(result.get("cmd_task_id")) is int:
        item["cmd_task_id"] = result["cmd_task_id"]
    if outcome == "not_sent":
        item["retry_allowed"] = True
    return item


def control_reply(item, message, language):
    zh, en = ACTIONS[item["action"]]
    if wants_english_reply(message, language):
        pending = "paused" if item["action"] == "pause" else "withdrawn"
        return {
            "pending_updated": f"The pending order has been {pending}. It was never dispatched.",
            "not_sent": f"The {en} command was not sent. Check the connection before retrying.",
            "blocked": f"The {en} request was blocked. Check the order and permissions.",
            "unknown": f"The {en} outcome is unknown. Verify the order before sending another command.",
            "transmitted": f"The {en} command was sent. Execution has not been confirmed.",
            "confirmed": f"Execution of the {en} command was confirmed.",
            "not_applied": f"The {en} command was verified as not applied.",
        }[item["outcome"]]
    pending = "已暂停" if item["action"] == "pause" else "已撤销"
    return {
        "pending_updated": f"待发工单{pending}，任务尚未下发。未向设备发送控制指令。",
        "not_sent": f"{zh}指令未发送，请检查连接后再重试。",
        "blocked": f"本次{zh}请求未执行，请核对工单状态、指令和操作权限。",
        "unknown": f"{zh}结果待核对，请先查看工单控制记录，勿重复发送。",
        "transmitted": f"{zh}指令已发送，尚未确认执行结果。",
        "confirmed": f"已确认{zh}指令执行生效。",
        "not_applied": f"经核对，{zh}指令未生效。",
    }[item["outcome"]]
