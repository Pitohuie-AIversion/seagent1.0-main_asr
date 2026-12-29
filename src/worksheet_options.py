"""Worksheet lists refer only to the options shown for one session and revision."""
import logging
import re
from uuid import uuid4

from . import catalogue_options, device_authorization, intake_guidance
from .draft_turn import scope_draft_turn, turn_segments
from .key_field_evidence import wellhead_id
from .publication_review import draft_version
from .task_request_guard import unspecified_project

FIELDS = {"tasks": "task_type", "oilfield_choices": "oilfield_name", "robots": "equipment_unit_id",
          "tools": "payload", "cables": "cable_type", "families": "equipment_family", "models": "equipment_type"}
KINDS = {field: kind for kind, field in FIELDS.items()}
# A wellhead options query is valid even though the field has no enumerable menu.
KINDS["wellhead_id"] = "wellheads"
LABELS = {"tools": ("可选工具", "Optional tools"), "cables": ("可选管缆类型", "Cable types")}
GENERIC = {"有哪些可选", "有哪些可选项", "有哪些可以选", "可以选哪些", "有哪些选项", "都有哪些",
           "what are my options", "which can i choose", "what are the options"}
FOLLOW = {"那机器人呢": "robots", "那机号呢": "robots", "what about robots": "robots",
          "那油田呢": "oilfield_choices", "what about oilfields": "oilfield_choices",
          "那任务呢": "tasks", "那工具呢": "tools", "那管缆类型呢": "cables"}
logger = logging.getLogger(__name__)
SOURCES = {"tasks": "task_templates", "oilfield_choices": "oil_fields", "oilfield_catalogue": "oil_fields",
           "robots": "eligible_fleet", "families": "eligible_fleet", "models": "eligible_fleet",
           "tools": "task_payload_schema", "cables": "task_cable_schema", "wellheads": "wellhead_id"}
DEPTH_EDIT = re.compile(r"(?:先|请)?(?:把|将)?(?:作业)?水深(?:改为|改成|设为|调整为|设置为)\s*"
                        r"(?P<depth>\d+(?:\.\d+)?)\s*(?:米|m)", re.I)
EN_DEPTH_EDIT = re.compile(r"(?:please )?(?:change|set) (?:the )?(?:work )?depth to "
                           r"(?P<depth>\d+(?:\.\d+)?)\s*(?:m|metres?|meters?)", re.I)
HYPOTHESIS = re.compile(r"(?:如果|假如|假设)(?:作业)?水深(?:为|是)?\s*(\d+(?:\.\d+)?)\s*(?:米|m)"
                        r"|if (?:the )?depth (?:is|were) (\d+(?:\.\d+)?)\s*(?:m|metres?|meters?)", re.I)


def trace(dm, request_id, kind, count, suggested="not_called", conflict="none"):
    logger.info("worksheet_options request_id=%s suggested=%s kind=%s source=%s count=%d version=%d conflict=%s",
                request_id, suggested, kind, SOURCES.get(kind, "none"), count, draft_version(dm), conflict)


def mixed(dm, message, request_id):
    parts = list(turn_segments(message).values())
    if len(parts) < 2:
        return None
    tail = parts[-1].strip(" ，,。；;？！?!")
    tail = re.sub(r"^(?:然后|再|顺便|并且|并|then\s+)", "", tail, flags=re.I)
    tail = re.sub(r"^列(?=可选)", "列出", tail)
    kind = catalogue_options.explicit_options(tail)
    if not kind:
        return None
    lead = "".join(parts[:-1]).strip(" ，,。；;")
    assignment = DEPTH_EDIT.fullmatch(lead) or EN_DEPTH_EDIT.fullmatch(lead)
    hypothesis = HYPOTHESIS.fullmatch(lead)
    english = dm._reply_in_english
    if hypothesis and kind == "oilfield_choices":
        depth = float(hypothesis[1] or hypothesis[2])
        reply, names = catalogue_options.catalogue_list(kind, dm.kb, dm.oilfield_linker, {"water_depth": depth}, english)
        trace(dm, request_id, kind, len(names), conflict="hypothetical")
        reply = ("Hypothetical check only. " if english else "仅按假设水深试算，工单未修改。") + reply
        return dm._record_urgency_reply(message, reply)
    if assignment and dm.task_state.get("task_type_key") and dm.phase not in {"done", "rejected"}:
        # Only a complete, independent assignment can reach the normal draft transaction.
        expected = float(assignment["depth"])
        receipt = dm._process_task_requests("水深改为" + assignment["depth"] + "米", request_id)
        if dm.task_state.get("water_depth") != expected:
            return receipt
        return show(dm, kind, message, request_id, prefix=receipt)
    if scope_draft_turn(lead).excluded or re.search(r"不要|先不|暂不|别改|do not|don't", lead, re.I):
        reply = show(dm, kind, message, request_id)
        note = "Using the current worksheet. " if english else "以下按当前工单查询，本轮未改字段。"
        return note + reply
    return None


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


def prompt_choices(dm, field):
    """Only a finite, enumerated worksheet field can offer a one-click answer."""
    kind = KINDS.get(field)
    if kind not in {"tasks", "cables", "families", "models", "robots"}:
        return None
    if dm.phase != "collecting" or dm._job_choices:
        return None
    _, items = options(dm, kind)
    if items:
        return dict(binding(dm), kind=kind, items=list(items), id=uuid4().hex)


def attach_prompt(dm, reply, prompt, field, fields):
    row = last_row(dm)
    row["option_prompt"] = dict(binding(dm), field=field, fields=fields)
    choices = prompt_choices(dm, field) if len(fields) == 1 else None
    if not choices:
        return reply
    row["prompt_choices"] = choices
    if choices["kind"] != "robots":
        return reply
    units = choices["items"]
    if len(units) == 1:
        question = (f"Only one robot matches this order: {units[0]}. Select or enter its ID to confirm."
                    if dm._reply_in_english else f"这张工单只有一台匹配的机器人：{units[0]}。请点选或回复机号确认。")
    else:
        question = (f"{len(units)} robots match this order. Select or enter a unit ID."
                    if dm._reply_in_english else f"有 {len(units)} 台机器人匹配这张工单，请点选或回复你要使用的机号。")
    before, _, after = reply.rpartition(prompt)
    return before + question + after


def click_menu(dm):
    if dm.phase in {"done", "rejected"} or getattr(dm, "archive_review_id", None):
        return None
    menu = visible_menu(dm)
    if menu:
        return menu
    menu = last_row(dm).get("prompt_choices")
    if current(dm, menu) and menu.get("kind") in FIELDS and menu.get("items"):
        return menu
    return None


def needs_wellhead(dm):
    key = dm.task_state.get("task_type_key")
    return (dm.phase == "collecting" and key and not dm.task_state.get("wellhead_id")
            and any(f["key"] == "wellhead_id" for f in dm.builder.get_required(key, dm.mode, dm.task_state)))


def options(dm, kind):
    english = dm._reply_in_english
    state = dm.task_state if dm.phase not in {"done", "rejected"} else {}
    if kind == "wellheads":
        site = state.get("oilfield_name")
        if english:
            scope = f" for {site}" if site else ""
            reply = f"I don't have a wellhead list{scope} to confirm which ones are available."
        else:
            scope = f"{site}的" if site else "按油气田登记的"
            reply = f"系统里还没有{scope}井口清单，我无法确认哪些井口可以作业。"
        if needs_wellhead(dm):
            reply += (" Please enter the wellhead ID from the field work order." if english else
                      "请按现场作业单填写目标井口编号。")
        return reply, []
    if kind in ("tasks", "oilfield_choices", "oilfield_catalogue"):
        return catalogue_options.catalogue_list(kind, dm.kb, dm.oilfield_linker, state, english)
    key = state.get("task_type_key")
    if not key:
        return ("Create a task first." if english else "请先创建任务，再查看这张工单的候选。"), []
    if kind == "robots":
        reply = dm._device_menu(key)
        return reply, device_authorization.menu_rows(reply)
    if kind in {"families", "models"}:
        try:
            variants = dm.kb.worksheet_variants(key, state)
            items = list(dict.fromkeys((family if kind == "families" else variant)["full_name"]
                                       for _, family, variant in variants))
        except (ValueError, OSError):
            return ("Equipment directory unavailable." if english else "暂时无法核对设备目录，请稍后再试。"), []
        title = {"families": ("当前工单可选的作业机器人系列", "Available robot families"),
                 "models": ("当前工单可选的设备型号", "Available robot models")}[kind][bool(english)]
        return (title if items else title + (" (none)" if english else "：没有满足条件的候选。")), items
    field = next((s for s in dm.builder.get_required(key, dm.mode, state) if s["key"] == FIELDS[kind]), {})
    names = field.get("allowed_values", [])
    if not field or not names:
        return ("No registered options for this field in this order." if english
                else "当前工单的这个字段没有可选目录项。"), []
    return LABELS[kind][bool(english)] + ("." if english else "。"), names


def show(dm, kind, message, request_id, *, prefix="", task_choices=None, introduction=None):
    if (kind != "oilfield_catalogue" and dm.mode == "normal" and dm.phase not in {"done", "rejected"}
            and dm.dialogue_mode != "task_collection"):
        dm._switch_dialogue_mode("task_collection", source="user_input", reason="查看本单候选")
    reply, items = options(dm, kind)
    if task_choices is not None:
        items = [item for item in items if item in task_choices]
    trace(dm, request_id, kind, len(items))
    selectable = (items and kind in FIELDS and dm.phase not in {"done", "rejected"}
                  and not dm._job_choices and (kind == "tasks" or dm.task_state.get("task_type_key")))
    if selectable and kind != "robots":
        # Preserve the catalogue explanation but render its values only once, in display order.
        head = reply.split(": ", 1)[0] if dm._reply_in_english else reply.split("：", 1)[0]
        if kind == "oilfield_choices" and dm.task_state.get("water_depth") is None:
            head += " (depth not yet provided)" if dm._reply_in_english else "（尚未按作业水深筛选）"
        head = head.rstrip(".。")
        if introduction:
            head = introduction
        elif not dm._reply_in_english and kind == "tasks" and not dm.task_state.get("task_type_key"):
            head = "我可以帮你建下面这些工单。你想做哪一项？告诉我名称或序号就行。"
        elif not dm._reply_in_english and kind == "cables":
            head = "这次作业用的是哪种管缆？可以直接说名称，也可以选序号。"
        reply = head + "\n" + "\n".join(f"{i}. {name}" for i, name in enumerate(items, 1))
    if prefix:
        reply = prefix + "\n\n" + reply
    if prefix and dm.conversation_history and dm.conversation_history[-1].get("role") == "assistant":
        dm.conversation_history[-1]["content"] = reply
    else:
        dm._record_urgency_reply(message, reply)
        if kind != "robots":
            dm._tag_knowledge_pair()
    if kind == "wellheads" and needs_wellhead(dm):
        last_row(dm)["option_prompt"] = dict(binding(dm), field="wellhead_id", fields=["wellhead_id"])
    if selectable:
        dm.conversation_history[-1]["option_menu"] = dict(binding(dm), kind=kind, items=list(items), id=uuid4().hex)
    return reply


def ask_task_choice(dm, message, request_id, items=None):
    prompt = ("采油树操作分为插入和拔出。你准备做哪一项？" if items
              else "你打算做管缆巡检、管缆埋设，还是采油树控制面板操作？选定后我再建单。")
    reply = show(dm, "tasks", message, request_id, task_choices=items, introduction=prompt)
    menu = last_row(dm).get("option_menu")
    if menu:
        menu["needs_task_choice"] = True
    return reply


_SWITCH_INTRO = re.compile(
    r"(?:等一下[，,。]\s*)?(?:我想|我要|请|帮我|我打算)?\s*"
    r"(?:(?:换(?:一个|个)?|切换|更换)(?:当前|这项|这个)?任务(?:类型)?|"
    r"(?:创建|新建)(?:别的|其他|另一项|另一个)任务)"
)


def task_switch_menu(dm, message, request_id):
    """Bind an explicit request to switch the current draft to its own task menu."""
    if not dm.task_state.get("task_type_key"):
        return None
    text = message.strip().rstrip("。！!？?")
    if not _SWITCH_INTRO.fullmatch(text):
        lead, separator, query = text.rpartition("。")
        if not separator:
            lead, separator, query = text.rpartition("，")
        if not (_SWITCH_INTRO.fullmatch(lead.strip()) and catalogue_options.explicit_options(query) == "tasks"):
            return None
    if dm.phase in {"done", "rejected"} or getattr(dm, "archive_review_id", None):
        return dm._record_urgency_reply(message, "当前工单不可更换任务类型。要安排另一项任务，请在新会话建单。")
    if dm._job_choices:
        return None
    name = dm.task_state.get("task_type") or dm.task_state["task_type_key"]
    reply = show(dm, "tasks", message, request_id,
                 introduction=f"当前是「{name}」草稿。选定下面的任务后，我会更换类型并重新核对参数；现在仍保留当前草稿。")
    last_row(dm)["option_menu"]["switch_task"] = True
    return reply


def unknown(dm, message, request_id):
    trace(dm, request_id, "unknown", 0, conflict="ambiguous_object")
    return dm._record_urgency_reply(message, "Which options do you mean: tasks, oilfields, robots or tools?"
                                    if dm._reply_in_english else "你想看哪一类选项：任务、油田、机器人，还是携带工具？")


def choose(dm, menu, message, request_id):
    text = message.strip().rstrip("。！!")
    names = menu["items"]
    selected_text = re.sub(r"^(?:那就|我就|我|就)?(?:选择|选用|选|用)\s*", "", text)
    choice = next((x for x in names if x.casefold() == selected_text.casefold()), None)
    ordinal_text = re.sub(r"种(?=[吧。！!]*$)", "项", text) if menu["kind"] in {"tasks", "cables"} else text
    ordinal = device_authorization.ordinal_choice(ordinal_text)
    number = ordinal.position if ordinal else None
    if number is None and text.isdecimal() and len(text) <= 4:
        number = int(text)
    if not number and re.fullmatch(r"(?:the )?(first|second|third|fourth)(?: one)?", text, re.I):
        number = ["first", "second", "third", "fourth"].index(text.lower().removeprefix("the ").removesuffix(" one")) + 1
    if not choice and number is None and menu.get("needs_task_choice") and current(dm, menu):
        label = re.sub(r"^(?:我)?(?:选择|选|做)", "", text).removesuffix("操作")
        matches = [name for name in names if label == name or (label in {"巡检", "埋设", "采油树", "插入", "拔出"} and label in name)]
        if len(matches) == 1:
            choice = matches[0]
        elif matches:
            return ask_task_choice(dm, message, request_id, matches)
        elif not re.search(r"[？?]|为什么|如何|哪些", message) and not re.match(r"(?:我要|我想|请)?(?:创建|新建)", text):
            return ask_task_choice(dm, message, request_id)
    if not choice and number is None:
        if menu["kind"] == "tools" and current(dm, menu):
            # Explain an actual catalogue item left out of this worksheet's menu.
            for item in dm.kb.assets.get("payload_catalog", {}).values():
                if selected_text in (item.get("name"), *item.get("aliases", [])):
                    if item.get("name") not in names:
                        reply = show(dm, "tools", message, request_id)
                        note = (f"{selected_text} is unavailable as an optional tool for this order."
                                if dm._reply_in_english else f"{selected_text}不属于本单可加选的工具，原清单已保留。")
                        last_row(dm)["content"] = note + "\n" + reply
                        return last_row(dm)["content"]
                    break
        return None
    if choice is None and number and abs(number) <= len(names):
        choice = names[number - 1 if number > 0 else number]
    kind = menu["kind"]
    eligible = options(dm, kind)[1]
    if not current(dm, menu) or not choice or choice not in eligible:
        trace(dm, request_id, kind, len(eligible), conflict="expired_or_out_of_range")
        msg = "Options changed or the number is out of range. Please select again." if dm._reply_in_english else "候选已变化或序号不在列表中，请重新选择。"
        # Generate a fresh menu as a separate read-only turn.
        return msg + "\n" + show(dm, kind, message, request_id)
    if kind == "tasks" and menu.get("switch_task"):
        if dm.phase in {"done", "rejected"} or getattr(dm, "archive_review_id", None):
            return dm._record_urgency_reply(message, "当前工单不可更换任务类型，请在新会话建单。")
        if choice == dm.task_state.get("task_type"):
            return dm._record_urgency_reply(
                message, f"当前已经是「{choice}」草稿。" + dm._next_intake_question(dm._missing_user_fields(dm.task_state["task_type_key"])),
            )
        return dm._process_internal("改成" + choice, request_id, switch_to=choice)
    command = {"tasks": "创建", "oilfield_choices": "油田改为", "robots": "指定机器人编号 ",
               "tools": "添加", "cables": "管缆类型改为", "families": "选择系列", "models": "选择型号"}[kind] + choice
    return dm._process_task_requests(command, request_id)


def defer_last_prompt(dm, message, prompt):
    english = dm._reply_in_english
    if dm.phase not in {"done", "rejected"} and current(dm, prompt):
        task = dm.task_state.get("task_type_key")
        missing = dm._missing_user_fields(task) if task else []
        field = next((f for f in missing if f["key"] == prompt.get("field")), None)
        if field:
            key = field["key"]
            dm.deferred_guidance.add(key)
            term = intake_guidance.FIELD_HELP.get(key)
            label = term[1] if term else field.get("label", key)
            note = ("We can come back to that later. " if english else f"好的，{label}可以稍后填写。")
            return dm._record_urgency_reply(message, note + dm._next_intake_question(missing))
    note = ("Which detail would you like to leave for later?" if english else "可以稍后再定。你想先留空哪一项？")
    return dm._record_urgency_reply(message, note)


def handle(dm, message, request_id):
    combined = mixed(dm, message, request_id)
    if combined is not None:
        return combined
    text = message.strip().rstrip("。？?!！").lower()
    last = last_row(dm)
    clarification = last.get("route_point_choice")
    if current(dm, clarification) and dm.phase not in {"done", "rejected"}:
        endpoint = re.fullmatch(r"(?:这(?:个)?是|是|作为(?:路线的)?|设为|记为)?(起点|终点)[。！!]*", message.strip())
        if endpoint:
            from .coord_parser import parse_coord_value
            point = parse_coord_value(clarification.get("point"))
            if point:
                command = f"{endpoint[1]}({point['lat']},{point['lon']})"
                return dm._process_task_requests(command, request_id)
    menu = last.get("option_menu")
    prompt = last.get("option_prompt")
    if dm.phase == "collecting" and current(dm, prompt) and prompt.get("field") == "wellhead_id":
        identifier = wellhead_id(message.strip())
        if identifier:
            return dm._process_task_requests("井口编号 " + identifier, request_id)
    point_prompt = last.get("route_correction") if dm.phase == "blocked_hard" else prompt
    if current(dm, point_prompt) and point_prompt.get("field") in {"start_point", "end_point"}:
        from .coord_parser import inspect_route
        # Bind a bare coordinate only to the endpoint identified by the preceding turn.
        point = inspect_route(message.strip().rstrip("。！!"), {}).unassigned_point
        if point:
            label = "起点" if point_prompt["field"] == "start_point" else "终点"
            return dm._process_task_requests(f"{label}({point['lat']},{point['lon']})", request_id)
    if (not dm.task_state.get("task_type_key") and dm.phase == "collecting" and not dm._job_choices
            and unspecified_project(message, dm.kb.get_all_task_type_values())):
        return ask_task_choice(dm, message, request_id)
    if re.fullmatch(r"(?:我|这个|这项)?(?:还没(?:有)?|暂时没(?:有)?|暂未)(?:确定|定下来|定好|想好|决定)|"
                    r"暂时不确定|尚未确定|not sure yet|not decided yet", text):
        return defer_last_prompt(dm, message, prompt)
    kind = FOLLOW.get(text) if menu or prompt else None
    if text in GENERIC:
        if dm._job_choices:
            return dm._record_urgency_reply(message, "、".join(f"{i}. {j.task}" for i,j in enumerate(dm._job_choices,1)))
        if visible_menu(dm):
            if current(dm, prompt) and KINDS.get(prompt["field"]) != menu["kind"]:
                return unknown(dm, message, request_id)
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
            return unknown(dm, message, request_id)
    if kind:
        return show(dm, kind, message, request_id)
    retired = last.get("retired_option_kind")
    if (retired in FIELDS and not menu and not dm._job_choices and device_authorization.ordinal_choice(message)
            and not re.search(r"(?:^|\n|：)\s*1[.、]", last.get("content", ""))):
        trace(dm, request_id, retired, 0, conflict="superseded_menu")
        reply = show(dm, retired, message, request_id)
        notice = ("That list belongs to an earlier revision. Please select again."
                  if dm._reply_in_english else "刚才的列表对应修改前的工单，请按当前候选重新选择。")
        return notice + "\n" + reply
    if menu and menu.get("kind") == "robots" and not current(dm, menu) and (
            device_authorization.ordinal_choice(message) or device_authorization.acceptance(message)
            or text.upper() in menu["items"]):
        return dm._record_urgency_reply(message, "机号候选已变化，请重新选择。")
    if menu and menu.get("kind") in FIELDS and menu["kind"] != "robots" and not dm._job_choices:
        return choose(dm, menu, message, request_id)
    return None
