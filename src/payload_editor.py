"""Interpret and validate one turn of equipment-dependent tool edits.

The planner may suggest fields, but an explicit list instruction is evaluated
against the last committed list. Nothing here mutates the live draft.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .slot_store import normalize_payload_match_key as key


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


_TOOL = r"(?:携带工具(?:清单)?|携带清单|工具(?:清单|列表)?|选配工具|额外工具|载荷)"
_CLEAR = re.compile(rf"(?:清空|取消全部|移除全部|全部取消|清除|去掉所有)(?:所有|全部|全部的)?{_TOOL}|"
                    rf"(?:所有|全部)?{_TOOL}(?:先|暂时)?(?:全都|全部|都)?(?:清空|取消|不要了|去掉)")
_SET = re.compile(rf"{_TOOL}(?:全部|只)?(?:改为|改成|设为|设置为|重设为|换成|调整为|只保留|只带|仅保留)(.+)")
_REPLACE = re.compile(rf"(?:{_TOOL})?(?:把|将)?(.+?)(?:替换成|替换为|改成|改为|换成|换为)(.+)")
_REMOVE = re.compile(rf"(?:把|将)?(.+?)(?:从{_TOOL}(?:中|里)?)?(?:去掉|删除|移除|卸下|拿掉)")
_ADD = re.compile(rf"(?:在(?:已有|当前|原有)?{_TOOL}(?:里|中)?|{_TOOL}(?:里|中)?)?"
                  rf"(?:再|同时|也|另外|还要|还|继续|额外|只需)*"
                  rf"(?:(?:选择|选用|选)|配备|携带工具为|携带工具是|携带工具[：:]|携带|带上|加装|添加|追加|增加|加上|补充|带|加|"
                  rf"(?:carry|bring|add)\s+(?:the\s+)?)(.+)", re.I)
_PREFIX = re.compile(r"^(?:麻烦|请|帮我|给我|我想|我需要|先|现在|同时|另外|再|还要|然后|并且|并|请你|我想要|\s)*")
_KEEP = re.compile(r"保持不变|还是留着|不要改|先别|不要|请勿|别把|暂时不要|不需要加|不用加|别清空|暂不|不携带|不加|不带|不删除|不清空|别加|"
                   r"如果|假如|假设|是否|能否|可以吗|吗$|还是|或者|[?？]|\b(?:if|without|don't|do not)\b", re.I)
_GENERIC = re.compile(r"工具|清单|载荷|声[呐纳]|探头|标尺|摄像|机械臂|传感器|测量仪|多波束|侧扫|相机|"
                      r"\b(?:sonar|payload|camera)\b", re.I)
_SPLIT = re.compile(r"\s*(?:、|以及|还有|和|与|及|\+|＋|\band\b)\s*", re.I)


def _names(text):
    return tuple(re.sub(r"^(?:一个|一台|一套|一支|个|一件|上一个)", "", t.strip()).strip()
                 for t in _SPLIT.split(text))


def parse_request(text, catalog):
    """Keep names attached to their own verbs. Never make a question an edit."""
    names = {key(label) for v in catalog.values() for label in (v.get("name"), *(v.get("aliases") or [])) if label}

    def tool(s):
        return bool(_GENERIC.search(s) or key(s) in names)

    edits = []
    read = ""
    standalone = True
    for raw in re.split(r"[，,；;。！!\n]|\.(?=\s|$)|(?:同时|并且|并)(?=添加|加装|携带|增加|去掉|移除|删除)", text):
        part = _PREFIX.sub("", raw).strip().rstrip("吧。.")
        if not part:
            continue
        if re.search(r"还是留着|算了别改|先别改了", part):
            return Request(read="keep")
        if edits and key(part) in names:
            last = edits[-1]
            if last.action != "clear":
                edits[-1] = Edit(last.action, (*last.items, part), last.targets)
                continue
        if tool(part):
            if re.search(r"推荐|建议带", part):
                read = "recommend"
                continue
            if re.search(r"(?:稍后|以后|待定|再选|还没决定|先不选|过会)", part):
                read = "hold"
                continue
            if re.search(r"携带了哪些|当前有哪些工具|查.*(?:清单|工具)|现在.+工具|工具清单是什么|带了什么工具", part):
                read = "query"
                continue
            if _KEEP.search(part):
                read = "keep"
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
                edits.append(Edit("add", _names(m[1])))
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


def evaluate(edits, original, field, catalog):
    """Resolve deletion targets against old names, additions against the new device."""
    resolve = _resolver(field, catalog)
    result = list(original)
    for edit in edits:
        if edit.action == "clear":
            result = []
            continue
        if edit.action in ("replace", "remove"):
            selected = _resolver({"allowed_values": result}, catalog)
            targets = edit.targets if edit.action == "replace" else edit.items
            for label in targets:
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
            item = resolve(label)
            if item not in result:
                result.append(item)
    # Also validate unchanged items. Changing the parent must never silently
    # drop one of the old entries, even if the user did not mention tools.
    return list(dict.fromkeys(resolve(item) for item in result))


def describe(items):
    return "、".join(items) if items else "无"


def receipt(old, new):
    added = [item for item in new if item not in old]
    removed = [item for item in old if item not in new]
    kept = [item for item in new if item in old]
    changes = [label + "：" + describe(items) for label, items in
               (("新增", added), ("移除", removed), ("保留", kept)) if items]
    if not old and new:
        return "当前携带工具：" + describe(new) + "。"
    if not added and not removed:
        changes = ["工具清单未变化"]
    return "；".join(changes) + "。当前携带工具：" + describe(new) + "。"


def guard_model_edits(extraction, request, text, *, tools_only, switching_device):
    """Preserve structurally validated patches for unrelated fields only."""
    explicit = bool(request.edits or request.read)
    # A pure tool command cannot authorize a new depth, time or robot.
    if request.standalone and explicit and tools_only:
        extraction["slot_candidates"] = []
    elif explicit or switching_device:
        extraction["slot_candidates"] = [
            c for c in extraction["slot_candidates"]
            if c.get("canonical_key") != "payload"
            and not (tools_only and c.get("canonical_key", "").startswith("equipment_"))
        ]
    changes = []
    for mutation in extraction.get("list_mutations", []):
        if isinstance(mutation, dict) and mutation.get("field") == "payload":
            if explicit or switching_device:
                continue
            if mutation.get("operation") == "clear" and not re.search(
                r"清空|清除|取消全部|全(?:部|都)不要|不要任何|不需要任何|\bclear\b", text, re.I,
            ):
                continue
        changes.append(mutation)
    extraction["list_mutations"] = changes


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
