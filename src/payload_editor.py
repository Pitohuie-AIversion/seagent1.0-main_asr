"""Interpret and validate one turn of equipment-dependent tool edits.

The planner may suggest fields, but an explicit list instruction is evaluated
against the last committed list. Nothing here mutates the live draft.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .slot_store import normalize_payload_match_key as key
from .visible_selection_provenance import (
    build_candidate_terms, parse_ordinal_reference, visible_ordinal_matches_candidate,
)


@dataclass(frozen=True)
class Edit:
    action: str
    items: tuple[str, ...] = ()
    targets: tuple[str, ...] = ()


@dataclass(frozen=True)
class Request:
    edits: tuple[Edit, ...] = ()
    read: str = ""
    standalone: bool = False


class InvalidEdit(ValueError):
    """An entire edit must be declined without publishing a partial list."""


_TOOL = r"(?:携带工具(?:清单)?|携带清单|工具(?:清单|列表)?|选配工具|额外工具|载荷|负载)"
_CARD = re.compile(rf"确认选择(?:{_TOOL}|payload)[：:](.+)", re.I)
_ALL = re.compile(rf"(?:携带|带上|选择|配置|加装)(?:全部|所有)(?:的)?{_TOOL}")
_CLEAR = re.compile(rf"不需要任何{_TOOL}|(?:清空|取消全部|移除全部|全部取消|清除|去掉所有)(?:所有|全部|全部的)?{_TOOL}|"
                    rf"(?:所有|全部)?{_TOOL}(?:先|暂时)?(?:全都|全部|都)?(?:清空|取消|不要了|去掉)")
_SET = re.compile(rf"{_TOOL}(?:全部|只)?(?:改为|改成|设为|设置为|重设为|换成|调整为|只保留|只带|仅保留)(.+)")
_REPLACE = re.compile(rf"(?:{_TOOL})?(?:把|将)?(.+?)(?:替换成|替换为|改成|改为|换成|换为)(.+)")
_REMOVE = re.compile(rf"(?:把|将)?(.+?)(?:从{_TOOL}(?:中|里)?)?(?:去掉|删除|移除|卸下|拿掉)")
_ADD = re.compile(rf"(?:在(?:已有|当前|原有)?{_TOOL}(?:里|中)?|{_TOOL}(?:里|中)?)?"
                  rf"(?:再|同时|也|另外|还要|还|继续|额外|只需)*"
                  rf"(?:(?:选择|选用|选)|配备|配置|{_TOOL}(?:为|是|[：:])|携带|带上|加装|添加|追加|增加|加上|补充|带|加|"
                  rf"(?:carry|bring|add)\s+(?:the\s+)?)(.+)", re.I)
_PREFIX = re.compile(r"^(?:麻烦|请|帮我|给我|我想|我需要|先|现在|同时|另外|再|还要|然后|并且|并|请你|我想要|\s)*")
_KEEP = re.compile(r"保持不变|还是留着|不要改|先别|不要|请勿|别把|暂时不要|不需要加|不用加|别清空|暂不|不携带|不加|不带|不删除|不清空|别加|"
                   r"如果|假如|假设|是否|能否|可以吗|吗$|还是|或者|[?？]|\b(?:if|without|don't|do not)\b", re.I)
REPLACEABLE_SINGLE_GROUPS = ("Mechanical_arm", "End_effector", "Visual_sensor")


def is_permanent_auxiliary(name: str) -> bool:
    """PTZ/auxiliary cameras remain mounted even when the primary imaging sensor is swapped."""
    return "云台" in name or ("摄像机" in name and "成像系统" not in name)


def compute_onboard_replacements(
    selected_payloads: list[str] | tuple[str, ...] | None,
    onboard_groups: dict | None,
    supported_groups: dict | None,
) -> tuple[dict, list[dict]]:
    """Compute effective onboard groups and explicit single-channel replacements."""
    effective = {
        k: (list(v) if isinstance(v, list) else v)
        for k, v in (onboard_groups or {}).items()
    }
    replacements: list[dict] = []
    if not selected_payloads or not isinstance(supported_groups, dict):
        return effective, replacements
    selected_list = [str(item) for item in selected_payloads if isinstance(item, str) and item.strip()]
    for group in REPLACEABLE_SINGLE_GROUPS:
        sup_items = supported_groups.get(group)
        ob_items = effective.get(group)
        if not isinstance(sup_items, list) or not isinstance(ob_items, list):
            continue
        sup_keys = {key(x): x for x in sup_items if isinstance(x, str)}
        matched = [sup_keys[key(s)] for s in selected_list if key(s) in sup_keys]
        if not matched:
            continue
        replacement = matched[-1]
        primary = [x for x in ob_items if isinstance(x, str) and not is_permanent_auxiliary(x)]
        permanent = [x for x in ob_items if isinstance(x, str) and is_permanent_auxiliary(x)]
        if primary:
            effective[group] = [replacement, *permanent]
            replacements.append({"group": group, "replaced": primary, "replacement": replacement})
    return effective, replacements


def format_onboard_summary(robot: dict, selected_payloads: list[str] | None) -> str:
    """Format an authoritative summary separating onboard payloads, replacements and optional addons."""
    onboard_groups = robot.get("onboard_payload_groups") or {}
    supported_groups = robot.get("payload_groups") or {}
    effective_groups, replacements = compute_onboard_replacements(selected_payloads, onboard_groups, supported_groups)
    eq_name = robot.get("full_name") or "当前设备"
    active_onboard = []
    for items in effective_groups.values():
        if isinstance(items, list):
            for x in items:
                if x not in active_onboard:
                    active_onboard.append(x)
    if not active_onboard:
        active_onboard = list(robot.get("onboard_payloads") or [])
    supported = list(robot.get("supported_payloads") or [])
    rep_notes = [
        f"已用{r['replacement']}替换原装{'、'.join(r['replaced'])}"
        for r in replacements
    ]
    parts = [f"【{eq_name}】"]
    parts.append("当前固有/主搭载载荷：" + ("、".join(active_onboard) if active_onboard else "无") + "。")
    if rep_notes:
        parts.append("替换关系：" + "；".join(rep_notes) + "。")
    parts.append("支持增配或替换的选装载荷：" + ("、".join(supported) if supported else "无") + "。")
    parts.append("当前已选选装/替换载荷：" + describe(selected_payloads or []) + "。")
    return "".join(parts)


_GENERIC = re.compile(r"工具|清单|载荷|声[呐纳]|探头|标尺|摄像|成像|单目|双目|浑水|机械臂|夹爪|夹具|切割|刷|传感器|测量仪|多波束|侧扫|相机|"
                      r"\b(?:sonar|payload|camera)\b", re.I)
_SPLIT = re.compile(r"\s*(?:、|以及|还有|和|与|及|\+|＋|\band\b)\s*", re.I)


def _names(text):
    return tuple(re.sub(r"^(?:一个|一台|一套|一支|个|一件|上一个|原装(?:的)?|自带(?:的)?|固有(?:的)?|默认(?:的)?)+", "", t.strip()).strip()
                 for t in _SPLIT.split(text))


def _selection_clause(part, names, in_list):
    """Separate interface labels and explanations from a user's actual selection."""
    if _KEEP.search(part) or re.search(r"了解|查询|请问|介绍|举例|转述|听说|是否|能否|为什么", part):
        return part, in_list
    group = r"(?:末端执行器|视觉传感器|声学传感器|其他传感器|作业工具)"
    if re.fullmatch(r"(?:携带工具|载荷|工具)(?:方面|配置如下|选择如下)[：:]?", part):
        return "", True
    header = re.match(r"^(?:我来)?(?:选择载荷|配置载荷|携带工具|携带载荷|载荷选择|载荷配置|载荷|工具)"
                      r"(?:配置|选择)?(?:如下|方面)?\s*(?:[:：]|(?:还)?需要(?:增加|添加)?|请(?:追加|添加))\s*", part)
    if header:
        part = part[header.end():]
        if not re.match(group, part) and part:
            part = "携带" + part
        in_list = True
    part = re.sub(rf"^(?:选择|勾选){group}中(?:的)?", "携带", part)
    part = re.sub(rf"^{group}(?:[（(](?:替换|多选)[)）]|中|里|多选)?\s*"
                  r"(?:替换目标|替换为|替换|加选|勾选|选择|选|加上|[:：→])\s*(?:选择|勾选|选)?\s*(?:[:：→]|为)?\s*", "携带", part)
    if in_list:
        part = re.sub(r"^(?:巡检|埋设|本次作业)?需要(?:用到|搭载|携带)", "携带", part)
    if in_list and re.fullmatch(r"(?:请)?(?:加上|添加|选入)(?:这[一二三四五六七八九十\d]+项(?:工具)?)?", part):
        return "", in_list
    if in_list:
        part = re.sub(r"^(?:以及|还有)", "", part)
    purpose = re.search(r"(?:用于|用来|方便|来辅助|作为(?:载荷|工具)$)", part)
    if purpose:
        base = part[:purpose.start()]
        end = key(_names(base)[-1].strip(' ：:"“”「」'))
        tail = key(part[purpose.end():])
        if any(end.endswith(term) for term in names if term) and not any(term in tail for term in names if term):
            part = base
    if in_list and part and all(key(x.strip(' ：:"“”「」')) in names for x in _names(part)):
        part = "携带" + part
    return part, in_list


_CHANGE = rf"(?:这次|本次|刚才的)?{_TOOL}(?:的)?(?:修改|变更|调整)"
_CANCEL_CHANGE = re.compile(rf"(?:取消|放弃|撤销){_CHANGE}|保留原(?:来(?:的)?|有的?)?{_TOOL}")
_ACCEPT_CHANGE = re.compile(rf"(?:确认|确定|接受){_CHANGE}|(?:采用|确认|接受)候选{_TOOL}")


def conflict_action(text):
    """Only a complete instruction can authorize resolving a stored proposal."""
    term = _PREFIX.sub("", text.strip()).rstrip("。！! ")
    if _CANCEL_CHANGE.fullmatch(term):
        return "cancel"
    if _ACCEPT_CHANGE.fullmatch(term):
        return "accept"
    return None


def mentions_unresolved_change(text):
    """A reference or an ambiguous answer cannot select a pending tool list."""
    term = _PREFIX.sub("", text.strip()).rstrip("。！! ")
    return bool(re.fullmatch(r"(?:确认|确定)(?:这个|这次|本次)?修改", term)
                or _CANCEL_CHANGE.search(term) or _ACCEPT_CHANGE.search(term))


def conflict_request(action, slot):
    """Use the stored list, never a proposal supplied by the current extractor."""
    items = slot.value if action == "cancel" else slot.candidate_value
    if not isinstance(items, list) or any(not isinstance(x, str) or not x.strip() for x in items):
        raise InvalidEdit("无法核对携带工具清单，请重新指定工具")
    if action == "accept" and not items:
        raise InvalidEdit("候选清单为空，如需移除所有工具请明确说“清空携带工具”")
    return Request((Edit("set", tuple(items)),), standalone=True)


def parse_request(text, catalog):
    """Keep names attached to their own verbs. Never make a question an edit."""
    names = {key(label) for v in catalog.values() for label in (v.get("name"), *(v.get("aliases") or [])) if label}

    def tool(s):
        # Catalog-only names such as TSS and the cutter may occur together.
        return bool(_GENERIC.search(s) or any(key(item) in names for item in _names(s)))

    # The UI sends the entire selection, including any items it kept.
    card = _CARD.fullmatch(text.strip())
    if card:
        return Request((Edit("set", tuple(card[1].split("、"))),), standalone=True)

    edits = []
    read = ""
    standalone = True
    tool_context = False
    for raw in re.split(r"[，,；;。！!\n]|\.(?=\s|$)|(?:同时|并且|并)(?=添加|加装|携带|带上|带|增加|去掉|移除|删除)", text):
        part = _PREFIX.sub("", raw).strip().rstrip("吧。.")
        part = re.sub(r"^(?:[-*]\s+|\d+[.)、]\s*)", "", part)
        if re.fullmatch(r"[^。；;]*(?:维持默认不替换|均不添加|均不加选)", part):
            continue
        part, tool_context = _selection_clause(part, names, tool_context or bool(edits and edits[-1].action == "add"))
        part = part.replace("「", "").replace("」", "").strip('"')
        if part == "携带":
            continue
        if not part:
            continue
        if re.search(r"还是留着|算了别改|先别改了", part):
            return Request(read="keep")
        if edits and key(part) in names:
            last = edits[-1]
            if last.action != "clear":
                edits[-1] = Edit(last.action, (*last.items, part), last.targets)
                continue
        if (edits and edits[-1].action == "remove" and part.startswith("用")
                and tool(part[1:]) and not _KEEP.search(part)):
            edits[-1] = Edit("replace", _names(part[1:]), edits[-1].items)
            continue
        if tool(part):
            if re.search(r"推荐|建议带", part):
                read = "recommend"
                continue
            if re.search(r"(?:稍后|以后|待定|再选|还没决定|先不选|过会)", part):
                read = "hold"
                continue
            if re.search(r"携带了哪些|当前有哪些工具|查.*(?:清单|工具)|现在.+工具|工具清单是什么|带了什么工具|"
                         r"固有载荷|选装载荷|自带.*(?:载荷|工具)|已(?:经)?搭载.*(?:载荷|工具)|原装.*(?:载荷|工具)|"
                         r"增配.*(?:载荷|工具)|哪些.*(?:载荷|工具)|(?:载荷|工具).*哪些", part):
                read = "query"
                continue
            if _KEEP.search(part):
                read = "keep"
                continue
        if _ALL.fullmatch(part):
            edits.append(Edit("all"))
            continue
        if _CLEAR.fullmatch(part):
            edits.append(Edit("clear"))
            continue
        if m := _SET.fullmatch(part):
            edits.append(Edit("set", _names(m[1])))
            continue
        if (m := _REPLACE.fullmatch(part)) and tool(m[1]):
            edits.append(Edit("replace", _names(m[2]), _names(m[1])))
            continue
        m = _REMOVE.fullmatch(part) or re.fullmatch(r"(?:去掉|移除|删除|卸下|拿掉)(.+)", part)
        if m and tool(m[1]):
            edits.append(Edit("remove", _names(m[1])))
            continue
        if (m := _ADD.fullmatch(part)) and (tool(m[1]) or edits and not re.search(
                r"水深|时间|优先级|船|任务|机器人", m[1])):
            if not re.fullmatch(r"(?:所有|全部)(?:工具|载荷|设备)",m[1]):
                edits.append(Edit("add", tuple(x.strip(' ：:"“”') for x in _names(m[1]))))
                continue
        standalone = False
    return Request(tuple(edits), read, standalone)


def _resolver(field, catalog):
    allowed = field.get("allowed_values") or []
    aliases = {key(v): {v} for v in allowed}
    for alias, value in field.get("alias_mappings", {}).items():
        if value in allowed:
            aliases.setdefault(key(alias), set()).add(value)
    for entry in catalog.values():
        labels = [entry.get("name"), *entry.get("aliases", [])]
        canonical = {v for v in allowed if key(v) in {key(x) for x in labels}}
        if canonical:
            for label in labels:
                aliases.setdefault(key(label), set()).update(canonical)

    def resolve(label):
        token = key(label)
        options = aliases.get(token, set())
        if not options and token in {"多波束", "侧扫", "前视", "声呐", "声纳", "探头", "摄像机", "机械臂"}:
            options = {v for v in allowed if token.replace("声纳", "声呐") in v}
        if len(options) != 1:
            if options:
                raise InvalidEdit(f"“{label}”对应多种工具，请明确选择：" + "、".join(sorted(options)))
            raise InvalidEdit(f"“{label}”未登记或不属于当前任务和设备支持的选配工具")
        return next(iter(options))
    return resolve


def _replaceable_group_for_onboard(label: str, onboard_groups: dict, catalog: dict) -> tuple[str | None, str | None]:
    """Return (group, canonical_name) if label matches a replaceable primary onboard item."""
    token = key(label)
    for group in REPLACEABLE_SINGLE_GROUPS:
        ob_items = onboard_groups.get(group)
        if not isinstance(ob_items, list):
            continue
        primary = [x for x in ob_items if isinstance(x, str) and not is_permanent_auxiliary(x)]
        if not primary:
            continue
        try:
            resolved = _resolver({"allowed_values": primary}, catalog)(label)
            return group, resolved
        except InvalidEdit:
            for item in primary:
                if key(item) == token:
                    return group, item
    return None, None


def _single_group_for_supported(item_name: str, supported_groups: dict) -> str | None:
    token = key(item_name)
    for group in REPLACEABLE_SINGLE_GROUPS:
        items = supported_groups.get(group)
        if isinstance(items, list) and any(key(x) == token for x in items if isinstance(x, str)):
            return group
    return None


def evaluate(edits, original, field, catalog):
    """Resolve deletion targets against old names or replaceable onboard channels, additions against new device."""
    resolve = _resolver(field, catalog)
    result = list(original)
    onboard = {key(item) for item in field.get("onboard_payloads", [])}
    onboard_groups = field.get("onboard_payload_groups") or {}
    supported_groups = field.get("payload_groups") or {}
    for edit in edits:
        onboard_replace_groups: set[str] = set()
        if edit.action == "replace":
            for label in edit.targets:
                grp, _ = _replaceable_group_for_onboard(label, onboard_groups, catalog)
                if grp and label not in original:
                    onboard_replace_groups.add(grp)
                elif key(label) in onboard and label not in original:
                    raise InvalidEdit(f"“{label}”是该设备的固有载荷，不能通过选配清单增减或替换")
            for label in edit.items:
                if key(label) in onboard and label not in original:
                    raise InvalidEdit(f"“{label}”是该设备的固有载荷，不能通过选配清单增减或替换")
        else:
            for label in (*edit.targets, *edit.items):
                if key(label) in onboard and label not in original:
                    raise InvalidEdit(f"“{label}”是该设备的固有载荷，不能通过选配清单增减或替换")
        if edit.action == "all":
            result = list(field.get("allowed_values") or [])
            if not result:
                raise InvalidEdit("请先确认设备和可选工具")
            continue
        if edit.action == "clear":
            result = []
            continue
        if edit.action in ("replace", "remove"):
            selected = _resolver({"allowed_values": result}, catalog)
            targets = edit.targets if edit.action == "replace" else edit.items
            for label in targets:
                if edit.action == "replace":
                    grp, _ = _replaceable_group_for_onboard(label, onboard_groups, catalog)
                    if grp and label not in result:
                        # Remove any previously selected replacement in the same single-select channel.
                        sup_keys = {key(x) for x in (supported_groups.get(grp) or []) if isinstance(x, str)}
                        result = [r for r in result if key(r) not in sup_keys]
                        continue
                try:
                    target = selected(label)
                except InvalidEdit as exc:
                    raise InvalidEdit(f"请核对原清单中的“{label}”，无法唯一确定要修改的工具") from exc
                if target in result:
                    result.remove(target)
            if edit.action == "remove":
                continue
        if edit.action == "set":
            result = []
        for label in edit.items:
            try:
                resolved = [resolve(label)]
            except InvalidEdit:
                # A space may be part of one official name. Try it as a list
                # separator only when every complete piece resolves uniquely.
                pieces = re.split(r"\s+", label.strip())
                if len(pieces) < 2:
                    raise
                resolved = [resolve(piece) for piece in pieces]
            for item in resolved:
                item_grp = _single_group_for_supported(item, supported_groups)
                if onboard_replace_groups and item_grp not in onboard_replace_groups:
                    raise InvalidEdit(f"“{item}”与待替换的原装载荷不属于同一可替换通道")
                if item_grp:
                    sup_keys = {key(x) for x in (supported_groups.get(item_grp) or []) if isinstance(x, str)}
                    result = [r for r in result if key(r) not in sup_keys]
                if item not in result:
                    result.append(item)
    # Also validate unchanged items. Changing the parent must never silently
    # drop one of the old entries, even if the user did not mention tools.
    return list(dict.fromkeys(resolve(item) for item in result))


def describe(items):
    return "、".join(items) if items else "无"


def receipt(old, new, replacements=None):
    added = [item for item in new if item not in old]
    removed = [item for item in old if item not in new]
    kept = [item for item in new if item in old]
    changes = [label + "：" + describe(items) for label, items in
               (("新增", added), ("移除", removed), ("保留", kept)) if items]
    rep_notes = [
        f"已用{rep['replacement']}替换原装{'、'.join(rep['replaced'])}"
        for rep in (replacements or [])
    ]
    prefix = ("；".join(rep_notes) + "。") if rep_notes else ""
    if not old and new:
        return prefix + "当前携带工具：" + describe(new) + "。"
    if not added and not removed:
        changes = ["工具清单未变化"]
    return prefix + "；".join(changes) + "。当前携带工具：" + describe(new) + "。"


_PROMPT = re.compile(
    rf"(?:请选|可供选择|可选|补充|还缺|缺少|请选择|需要选择|choose|select|missing|provide)[^。！？!?\n]*?"
    rf"(?:{_TOOL}|payload|tools)|(?:{_TOOL}|payload|tools)[：:]?\s*(?:可选|请选择|选项|候选|options)", re.I,
)


SELECTOR_PROMPT = "请在下方卡片中重新选择携带工具，确认前清单保持不变。"


def requests_selector(text):
    compact = re.sub(r"\s+", "", text or "")
    if not compact or re.search(r"[?？]|不要|不用|别|暂不|取消|不需要|不修改|不改", compact):
        return False
    if re.fullmatch(
        r"(?:请|帮我|请帮我|需要|我要|我想|我需要)?(?:修改|更换|调整|重新选择|重选|编辑|增减)"
        r"(?:一下)?(?:携带工具|载荷|工具|搭载工具)(?:清单)?[。！!]*", compact,
    ):
        return True
    parts = [p for p in re.split(r"[，,；;。！!]+", compact) if p]
    if 1 <= len(parts) <= 3 and re.search(r"(?:携带工具|载荷|工具|搭载工具)", compact):
        clause_ok = re.compile(
            r"^(?:请|帮我|请帮我|需要|我要|我想|我需要|打开|弹一下|弹出|再)?(?:修改|更换|调整|重新选择|重选|重新选|编辑|增减|选一下|选|选择)"
            r"(?:一下)?(?:携带工具|载荷|工具|搭载工具|卡片|选项|选择卡)?(?:清单|列表)?$"
        )
        return all(clause_ok.fullmatch(p) for p in parts)
    return False


def is_selection_prompt(previous):
    return bool(_PROMPT.search(previous or "") or "这次准备携带哪些工具" in (previous or ""))


def selection_reply(text, previous, field, catalog):
    """A short answer must identify an option in the immediately preceding tool prompt."""
    if not field or not previous:
        return Request()
    answer = text.strip().rstrip("。！!.").strip()
    if _KEEP.search(answer):
        return Request()
    reference = parse_ordinal_reference(answer)
    if reference:
        if not re.fullmatch(r"(?:请|那就|就)?(?:选(?:择)?|用|要|定)?\s*" + re.escape(reference.raw_text) + r"吧?", answer):
            return Request()
        terms = build_candidate_terms(field)
        matches = [name for name in field.get("allowed_values", [])
                   if visible_ordinal_matches_candidate(previous, reference, name, terms)]
        if len(matches) == 1:
            return Request((Edit("add", tuple(matches)),), standalone=True)
        return Request()
    if answer in {"全选", "全部", "所有", "全部带上", "全都要"}:
        # A short “all” applies only to a complete, unambiguous visible list.
        # “携带全部工具” is a separate explicit instruction about the whole catalog.
        prompt = _PROMPT.search(previous)
        if not prompt:
            return Request()
        shown = previous[prompt.end():].lstrip("：: ").split("。", 1)[0].strip()
        labels = []
        for line in shown.splitlines():
            number = re.fullmatch(r"([0-9]+)[.、)）]\s*(.+)", line.strip())
            if not number or int(number[1]) != len(labels) + 1:
                if len(shown.splitlines()) != 1:
                    return Request()
                labels = _names(shown)
                break
            labels.append(number[2])
        if not labels:
            return Request()
    else:
        labels = tuple(name for part in re.split(r"[，,]", answer) for name in _names(part))
    try:
        items = evaluate((Edit("add", tuple(labels)),), [], field, catalog)
    except InvalidEdit:
        return Request()
    return Request((Edit("add", tuple(items)),), standalone=True)


def guard_model_edits(extraction, request, *, tools_only):
    """Only source-derived edits may change payload, including the first selection."""
    if request.standalone and (request.edits or request.read) and tools_only:
        extraction["slot_candidates"] = []
    else:
        extraction["slot_candidates"] = [
            c for c in extraction["slot_candidates"]
            if str(c.get("canonical_key")).strip() != "payload"
            and not (tools_only and (request.edits or request.read)
                     and c.get("canonical_key", "").startswith("equipment_"))
        ]
    extraction["list_mutations"] = [
        change for change in extraction.get("list_mutations", [])
        if not isinstance(change, dict) or str(change.get("field")).strip() != "payload"
    ]


def hypothetical_edits(message, catalog):
    """Recognize a self-contained what-if without turning it into a command."""
    match = re.fullmatch(
        r"(?:如果|假如|假设)\s*([^，,。；;？?！!\n]+?)\s*"
        r"[，,]?\s*(?:会怎么样|会怎样|可行吗|可以吗|行不行)[？?。]?", message.strip(),
    )
    if not match:
        return ()
    request = parse_request(match[1], catalog)
    return request.edits if request.standalone and not request.read else ()


def preview(edits, original, field, catalog):
    actual = "当前携带工具：" + describe(original) + "。清单未修改。"
    try:
        proposed = evaluate(edits, original, field, catalog)
    except InvalidEdit as exc:
        return f"{exc}。{actual}"
    return "按当前设备的选配目录，修改后清单预览：" + describe(proposed) + "。" + actual
