"""Worksheet lists refer only to the options shown for one session and revision."""
import re
from uuid import uuid4

from . import catalogue_options, device_authorization, intake_guidance
from .publication_review import draft_version

FIELDS = {"tasks": "task_type", "oilfield_choices": "oilfield_name", "robots": "equipment_unit_id",
          "tools": "payload", "cables": "cable_type"}
KINDS = {field: kind for kind, field in FIELDS.items()}
LABELS = {"tools": ("可选工具", "Optional tools"), "cables": ("可选管缆类型", "Cable types")}
GENERIC = {"有哪些可选", "有哪些可选项", "有哪些可以选", "可以选哪些", "有哪些选项", "都有哪些",
           "what are my options", "which can i choose", "what are the options"}
FOLLOW = {"那机器人呢": "robots", "那机号呢": "robots", "what about robots": "robots",
          "那油田呢": "oilfield_choices", "what about oilfields": "oilfield_choices",
          "那任务呢": "tasks", "那工具呢": "tools", "那管缆类型呢": "cables"}
EXPLICIT = {"有哪些工具可选": "tools", "有哪些可选工具": "tools", "本单有哪些可选工具": "tools",
            "有哪些管缆类型可选": "cables", "管缆类型有哪些": "cables", "有哪些管缆类型": "cables",
            "which tools can i choose": "tools", "what cable types are available": "cables"}


def last_row(dm):
    history = getattr(dm, "conversation_history", None)
    return history[-1] if history and history[-1].get("role") == "assistant" else {}


def binding(dm):
    return {"session": dm.session_id, "draft": dm.task_state.get("internal_id"), "version": draft_version(dm)}


def current(dm, record):
    return isinstance(record, dict) and all(record.get(k) == v for k, v in binding(dm).items())


def visible_menu(dm):
    menu = last_row(dm).get("option_menu")
    if menu and current(dm, menu) and menu.get("kind") in FIELDS and isinstance(menu.get("items"), list) and menu["items"] and all(isinstance(item, str) for item in menu["items"]):
        return menu
    return None


def options(dm, kind):
    english = dm._reply_in_english
    state = dm.task_state if dm.phase not in {"done", "rejected"} else {}
    if kind in ("tasks", "oilfield_choices", "oilfield_catalogue"):
        return catalogue_options.catalogue_list(kind, dm.kb, dm.oilfield_linker, state, english)
    key = state.get("task_type_key")
    if not key:
        return ("Create a task first." if english else "请先创建任务，再查看这张工单的候选。"), []
    if kind == "robots":
        reply = dm._device_menu(key)
        return reply, device_authorization.menu_rows(reply)
    field = next((s for s in dm.builder.get_required(key, dm.mode, state) if s["key"] == FIELDS[kind]), {})
    names = field.get("allowed_values", [])
    if not field or not names:
        return ("No registered options for this field in this order." if english
                else "当前工单的这个字段没有可选目录项。"), []
    return LABELS[kind][bool(english)] + ("." if english else "。"), names


def show(dm, kind, message, request_id, *, prefix=""):
    if (kind != "oilfield_catalogue" and dm.mode == "normal" and dm.phase not in {"done", "rejected"}
            and dm.dialogue_mode != "task_collection"):
        dm._switch_dialogue_mode("task_collection", source="user_input", reason="查看本单候选")
    reply, items = options(dm, kind)
    selectable = (items and kind in FIELDS and dm.phase not in {"done", "rejected"}
                  and not dm._job_choices and (kind == "tasks" or dm.task_state.get("task_type_key")))
    if selectable and kind != "robots":
        # Preserve the catalogue explanation but render its values only once, in display order.
        head = reply.split(": ", 1)[0] if dm._reply_in_english else reply.split("：", 1)[0]
        if kind == "oilfield_choices" and dm.task_state.get("water_depth") is None:
            head += " (depth not yet provided)" if dm._reply_in_english else "（尚未按作业水深筛选）"
        reply = head.rstrip(".。") + "\n" + "\n".join(f"{i}. {name}" for i, name in enumerate(items, 1))
    if prefix:
        reply = prefix + "\n\n" + reply
    if prefix and dm.conversation_history and dm.conversation_history[-1].get("role") == "assistant":
        dm.conversation_history[-1]["content"] = reply
    else:
        dm._record_urgency_reply(message, reply)
        if kind != "robots":
            dm._tag_knowledge_pair()
    if selectable:
        dm.conversation_history[-1]["option_menu"] = dict(binding(dm), kind=kind, items=list(items), id=uuid4().hex)
    return reply


def unknown(dm, message):
    return dm._record_urgency_reply(message, "Which options do you mean: tasks, oilfields, robots or tools?"
                                    if dm._reply_in_english else "你想看哪一类选项：任务、油田、机器人，还是携带工具？")


def choose(dm, menu, message, request_id):
    text = message.strip().rstrip("。！!")
    names = menu["items"]
    choice = next((x for x in names if x.casefold() == text.casefold()), None)
    ordinal = device_authorization.ordinal_choice(text)
    number = ordinal.position if ordinal else None
    if number is None and text.isdecimal() and len(text) <= 4:
        number = int(text)
    if not number and re.fullmatch(r"(?:the )?(first|second|third|fourth)(?: one)?", text, re.I):
        number = ["first", "second", "third", "fourth"].index(text.lower().removeprefix("the ").removesuffix(" one")) + 1
    if not choice and number is None:
        return None
    if choice is None and number and abs(number) <= len(names):
        choice = names[number - 1 if number > 0 else number]
    kind = menu["kind"]
    if not current(dm, menu) or not choice or choice not in options(dm, kind)[1]:
        msg = "Options changed or the number is out of range. Please select again." if dm._reply_in_english else "候选已变化或序号不在列表中，请重新选择。"
        # Generate a fresh menu as a separate read-only turn.
        return msg + "\n" + show(dm, kind, message, request_id)
    command = {"tasks": "创建", "oilfield_choices": "油田改为", "robots": "指定机器人编号 ",
               "tools": "添加", "cables": "管缆类型改为"}[kind] + choice
    return dm._process_task_requests(command, request_id)


def handle(dm, message, request_id):
    text = message.strip().rstrip("。？?!！").lower()
    last = last_row(dm)
    menu = last.get("option_menu")
    prompt = last.get("option_prompt")
    kind = catalogue_options.explicit_options(message) or EXPLICIT.get(text)
    if not kind and (menu or prompt):
        kind = FOLLOW.get(text)
    if text in GENERIC:
        if dm._job_choices:
            return dm._record_urgency_reply(message, "、".join(f"{i}. {j.task}" for i,j in enumerate(dm._job_choices,1)))
        if visible_menu(dm):
            if current(dm, prompt) and KINDS.get(prompt["field"]) != menu["kind"]:
                return unknown(dm, message)
            kind = menu["kind"]
        elif current(dm, prompt):
            key = prompt["field"]
            kind = KINDS.get(key)
            if not kind:
                help_text = intake_guidance.FIELD_HELP.get(key)
                msg = help_text[3 if dm._reply_in_english else 2] if help_text else (
                    "Please enter the value directly." if dm._reply_in_english else "这个字段需要你直接填写。")
                return dm._record_urgency_reply(message, msg)
        if not kind:
            return unknown(dm, message)
    if kind:
        return show(dm, kind, message, request_id)
    if menu and menu.get("kind") == "robots" and not current(dm, menu) and (
            device_authorization.ordinal_choice(message) or device_authorization.acceptance(message)
            or text.upper() in menu["items"]):
        return dm._record_urgency_reply(message, "机号候选已变化，请重新选择。")
    if menu and menu.get("kind") in FIELDS and menu["kind"] != "robots" and not dm._job_choices:
        return choose(dm, menu, message, request_id)
    return None
