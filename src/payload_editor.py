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

_V2_CATEGORY_TO_UI_GROUP = {
    "mechanical_arm": "Mechanical_arm",
    "end_effector": "End_effector",
    "visual_sensor": "Visual_sensor",
    "propulsion_module": "Propulsion_module",
    "acoustic_sensor": "Acoustic_sensor",
    "navigation_sensor": "Navigation_sensor",
    "other_sensor": "Other_sensor",
    "operation_tool": "Operation_tool",
}


def _lookup_catalog_entry(label: str, catalog: dict | None) -> dict | None:
    if not label or not isinstance(catalog, dict):
        return None
    token = key(label)
    if not token:
        return None
    for entry in catalog.values():
        if not isinstance(entry, dict):
            continue
        if key(entry.get("name") or "") == token:
            return entry
    for entry in catalog.values():
        if not isinstance(entry, dict):
            continue
        for alias in entry.get("aliases") or []:
            if key(alias) == token:
                return entry
    return None


def _resolve_item_taxonomy(
    name: str,
    *,
    catalog: dict | None = None,
    payload_metadata: dict | None = None,
) -> dict:
    if isinstance(payload_metadata, dict):
        if name in payload_metadata and isinstance(payload_metadata[name], dict):
            return payload_metadata[name]
        tk = key(name)
        for mk, mv in payload_metadata.items():
            if isinstance(mv, dict) and (key(mk) == tk or key(mv.get("canonical_name") or "") == tk):
                return mv
    entry = _lookup_catalog_entry(name, catalog)
    if isinstance(entry, dict):
        ep = entry.get("engineering_profile") if isinstance(entry.get("engineering_profile"), dict) else {}
        prereq = ep.get("prerequisites") if isinstance(ep.get("prerequisites"), dict) else {}
        hl = str(ep.get("hierarchy_level") or "L1_payload")
        is_mission = bool(ep["is_mission_payload"]) if "is_mission_payload" in ep else (not hl.startswith("L0_"))
        dm = str(ep.get("deployment_method") or "")
        mm = str(ep.get("mount_mode") or ("inherent_baseline" if not is_mission else "addon"))
        return {
            "canonical_name": entry.get("name") or name,
            "hierarchy_level": hl,
            "is_mission_payload": is_mission,
            "category": str(ep.get("category") or ""),
            "domain": str(ep.get("domain") or ""),
            "sub_category": str(ep.get("sub_category") or ""),
            "parent_subsystem": ep.get("parent_subsystem"),
            "deployment_method": dm,
            "mount_mode": mm,
            "slot_id": ep.get("slot_id"),
            "held_by_gripper": bool(dm == "manipulator_t_handle" or prereq.get("requires_gripper")),
            "arm_assisted_contact_mode": bool(prereq.get("arm_assisted_contact_mode")),
            "requires_arm": bool(prereq.get("requires_arm")),
            "requires_gripper": bool(prereq.get("requires_gripper")),
            "is_permanent_auxiliary": bool(not is_mission or dm == "inherent_fixed" or mm == "inherent_baseline"),
        }
    return {}


def _l0_rejection_message(
    label: str,
    catalog: dict | None = None,
    payload_metadata: dict | None = None,
) -> str | None:
    meta = _resolve_item_taxonomy(label, catalog=catalog, payload_metadata=payload_metadata)
    if not meta:
        return None
    hl = str(meta.get("hierarchy_level") or "")
    if meta.get("is_mission_payload") is False or hl.startswith("L0_"):
        canon = meta.get("canonical_name") or label
        dm = str(meta.get("deployment_method") or "")
        if hl == "L0_platform_mobility" or dm == "platform_mobility":
            return f"“{canon}”属于平台行走/底盘构型（L0平台固有运动机构），不属于可选任务载荷，不能通过选配清单增减或替换"
        return f"“{canon}”属于平台基础公用设施（L0平台固有辅助系统），不属于可选任务载荷，不能通过选配清单增减或替换"
    return None


def is_permanent_auxiliary(
    name: str,
    *,
    payload_spec_v2: dict | None = None,
    payload_metadata: dict | None = None,
    catalog: dict | None = None,
) -> bool:
    """Authoritatively distinguish permanent inherent hardware (e.g. PTZ camera, 5F grabber, wrist gripper) from replaceable slot primaries."""
    if isinstance(payload_metadata, dict):
        meta = _resolve_item_taxonomy(name, payload_metadata=payload_metadata)
        if "is_permanent_auxiliary" in meta:
            return bool(meta["is_permanent_auxiliary"])
    if isinstance(payload_spec_v2, dict) and payload_spec_v2:
        tk = key(name)
        for scfg in (payload_spec_v2.get("replaceable_slots") or {}).values():
            if not isinstance(scfg, dict):
                continue
            slot_names = [scfg.get("default"), *(scfg.get("alternatives") or [])]
            if any(isinstance(s, str) and key(s) == tk for s in slot_names):
                return False
        for items in (payload_spec_v2.get("inherent") or {}).values():
            if isinstance(items, list) and any(isinstance(s, str) and key(s) == tk for s in items):
                return True
    if isinstance(catalog, dict) and catalog:
        meta = _resolve_item_taxonomy(name, catalog=catalog)
        if meta:
            if meta.get("mount_mode") == "slot_replacement" or meta.get("deployment_method") == "replaceable_slot":
                return False
            if meta.get("deployment_method") == "inherent_fixed" or meta.get("mount_mode") == "inherent_baseline":
                return True
    return "云台" in name or ("摄像机" in name and "成像系统" not in name) or "抓持机械臂" in name


def _find_onboard_gripper(
    onboard_groups: dict | None,
    payload_spec_v2: dict | None = None,
    catalog: dict | None = None,
    payload_metadata: dict | None = None,
) -> str | None:
    candidates: list[str] = []
    if isinstance(onboard_groups, dict):
        for item in onboard_groups.get("End_effector") or []:
            if isinstance(item, str) and item.strip():
                candidates.append(item)
    if isinstance(payload_spec_v2, dict):
        for item in ((payload_spec_v2.get("inherent") or {}).get("end_effector")) or []:
            if isinstance(item, str) and item.strip() and item not in candidates:
                candidates.append(item)
    for cand in candidates:
        meta = _resolve_item_taxonomy(cand, catalog=catalog, payload_metadata=payload_metadata)
        if meta.get("sub_category") == "inherent_wrist_gripper" or "夹爪" in cand:
            return cand
    return candidates[0] if candidates else None


def compute_gripper_held_tools(
    selected_payloads: list[str] | tuple[str, ...] | None,
    onboard_groups: dict | None,
    *,
    payload_spec_v2: dict | None = None,
    catalog: dict | None = None,
    payload_metadata: dict | None = None,
) -> list[dict]:
    """Identify selected ISO 13628-8 T-handle / gripper-held tools without replacing the inherent wrist gripper."""
    if not selected_payloads:
        return []
    gripper = _find_onboard_gripper(
        onboard_groups,
        payload_spec_v2=payload_spec_v2,
        catalog=catalog,
        payload_metadata=payload_metadata,
    )
    if not gripper:
        return []
    held: list[dict] = []
    for item in selected_payloads:
        if not isinstance(item, str) or not item.strip():
            continue
        meta = _resolve_item_taxonomy(item, catalog=catalog, payload_metadata=payload_metadata)
        dm = str(meta.get("deployment_method") or "")
        if meta.get("held_by_gripper") or dm == "manipulator_t_handle":
            ui_group = _V2_CATEGORY_TO_UI_GROUP.get(str(meta.get("category") or "").lower(), "End_effector")
            held.append({
                "group": ui_group,
                "gripper": gripper,
                "tool": item,
                "deployment_method": dm or "manipulator_t_handle",
            })
    return held


def compute_onboard_replacements(
    selected_payloads: list[str] | tuple[str, ...] | None,
    onboard_groups: dict | None,
    supported_groups: dict | None,
    *,
    payload_spec_v2: dict | None = None,
    catalog: dict | None = None,
    payload_metadata: dict | None = None,
) -> tuple[dict, list[dict]]:
    """Compute effective onboard groups and explicit mutually-exclusive slot replacements driven by YAML SSOT.

    ISO 13628-8 T-handle tools (manipulator_t_handle) and auxiliary addons never replace the inherent wrist gripper
    or primary onboard imaging/arm hardware.
    """
    effective = {
        k: (list(v) if isinstance(v, list) else v)
        for k, v in (onboard_groups or {}).items()
    }
    replacements: list[dict] = []
    if not selected_payloads or not isinstance(supported_groups, dict):
        return effective, replacements
    selected_list = [str(item) for item in selected_payloads if isinstance(item, str) and item.strip()]

    # Path 1: Authoritative per-robot payload_spec_v2.replaceable_slots
    rslots = payload_spec_v2.get("replaceable_slots") if isinstance(payload_spec_v2, dict) else None
    if isinstance(rslots, dict) and rslots:
        for scfg in rslots.values():
            if not isinstance(scfg, dict):
                continue
            group = _V2_CATEGORY_TO_UI_GROUP.get(str(scfg.get("category") or "").lower())
            if not group:
                continue
            ob_items = effective.get(group)
            if not isinstance(ob_items, list) or not ob_items:
                continue
            default_item = scfg.get("default")
            alts = [x for x in (scfg.get("alternatives") or []) if isinstance(x, str) and x.strip()]
            if not default_item or not alts:
                continue
            alt_keys = {key(x): x for x in alts}
            matched = []
            for s in selected_list:
                sk = key(s)
                if sk in alt_keys:
                    matched.append(alt_keys[sk])
                    continue
                s_meta = _resolve_item_taxonomy(s, catalog=catalog, payload_metadata=payload_metadata)
                ck = key(s_meta.get("canonical_name") or "")
                if ck and ck in alt_keys:
                    matched.append(alt_keys[ck])
            if not matched:
                continue
            replacement = matched[-1]
            def_k = key(default_item)
            replaced = [x for x in ob_items if isinstance(x, str) and key(x) == def_k]
            if not replaced:
                continue
            updated: list[str] = []
            inserted = False
            for x in ob_items:
                if isinstance(x, str) and key(x) == def_k:
                    if not inserted:
                        updated.append(replacement)
                        inserted = True
                else:
                    updated.append(x)
            effective[group] = updated
            replacements.append({"group": group, "replaced": replaced, "replacement": replacement})
        return effective, replacements

    # Path 2: Metadata/catalog-driven slot_replacement check (when payload_spec_v2 wasn't supplied)
    has_taxonomy = bool(payload_metadata or catalog)
    candidate_groups = ("Mechanical_arm", "Visual_sensor", "Operation_tool", "Acoustic_sensor", "End_effector") if has_taxonomy else ("Mechanical_arm", "Visual_sensor")
    for group in candidate_groups:
        sup_items = supported_groups.get(group)
        ob_items = effective.get(group)
        if not isinstance(sup_items, list) or not isinstance(ob_items, list):
            continue
        sup_keys = {key(x): x for x in sup_items if isinstance(x, str)}
        matched = []
        for s in selected_list:
            if key(s) not in sup_keys:
                continue
            canon_sup = sup_keys[key(s)]
            if has_taxonomy:
                meta = _resolve_item_taxonomy(canon_sup, catalog=catalog, payload_metadata=payload_metadata)
                if meta:
                    if meta.get("deployment_method") == "manipulator_t_handle" or meta.get("held_by_gripper"):
                        continue
                    if meta.get("mount_mode") != "slot_replacement" and meta.get("deployment_method") != "replaceable_slot":
                        continue
            elif group == "Visual_sensor" and "成像系统" not in canon_sup:
                continue
            matched.append(canon_sup)
        if not matched:
            continue
        replacement = matched[-1]
        primary = [
            x for x in ob_items
            if isinstance(x, str)
            and not is_permanent_auxiliary(
                x,
                payload_spec_v2=payload_spec_v2,
                payload_metadata=payload_metadata,
                catalog=catalog,
            )
        ]
        permanent = [
            x for x in ob_items
            if isinstance(x, str)
            and is_permanent_auxiliary(
                x,
                payload_spec_v2=payload_spec_v2,
                payload_metadata=payload_metadata,
                catalog=catalog,
            )
        ]
        if primary:
            effective[group] = [replacement, *permanent]
            replacements.append({"group": group, "replaced": primary, "replacement": replacement})
    return effective, replacements


def format_onboard_summary(
    robot: dict,
    selected_payloads: list[str] | None,
    *,
    catalog: dict | None = None,
) -> str:
    """Format an authoritative summary separating L0 mobility, L1 inherent baseline, slot replacements, gripper-held tools and addons."""
    onboard_groups = robot.get("onboard_payload_groups") or {}
    supported_groups = robot.get("payload_groups") or {}
    ps2 = robot.get("payload_spec_v2") if isinstance(robot.get("payload_spec_v2"), dict) else None
    pmeta = robot.get("payload_metadata") if isinstance(robot.get("payload_metadata"), dict) else None
    effective_groups, replacements = compute_onboard_replacements(
        selected_payloads,
        onboard_groups,
        supported_groups,
        payload_spec_v2=ps2,
        catalog=catalog,
        payload_metadata=pmeta,
    )
    held_tools = compute_gripper_held_tools(
        selected_payloads,
        onboard_groups,
        payload_spec_v2=ps2,
        catalog=catalog,
        payload_metadata=pmeta,
    )
    eq_name = robot.get("full_name") or "当前设备"
    active_onboard: list[str] = []
    l0_platform_items: list[str] = []
    for items in effective_groups.values():
        if isinstance(items, list):
            for x in items:
                meta = _resolve_item_taxonomy(x, catalog=catalog, payload_metadata=pmeta)
                if meta and (meta.get("is_mission_payload") is False or str(meta.get("hierarchy_level") or "").startswith("L0_")):
                    if x not in l0_platform_items:
                        l0_platform_items.append(x)
                    continue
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
    if l0_platform_items:
        parts.append("平台固有行走/公用机构（L0，非任务选配）：" + "、".join(l0_platform_items) + "。")
    if rep_notes:
        parts.append("替换关系：" + "；".join(rep_notes) + "。")
    if held_tools:
        t_names = "、".join(h["tool"] for h in held_tools)
        parts.append(f"夹爪持握作业工具：{t_names}（由原装{held_tools[0]['gripper']}持握，原装夹爪保留）。")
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
            if (not (_REPLACE.fullmatch(part) or _REMOVE.fullmatch(part) or _SET.fullmatch(part))
                    and re.search(r"携带了哪些|当前有哪些工具|查.*(?:清单|工具)|现在.+工具|工具清单是什么|带了什么工具|"
                                  r"固有载荷|选装载荷|自带.*(?:载荷|工具)|已(?:经)?搭载.*(?:载荷|工具)|原装.*(?:载荷|工具)|"
                                  r"增配.*(?:载荷|工具)|哪些.*(?:载荷|工具)|(?:载荷|工具).*哪些", part)):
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


def _build_slot_index(
    onboard_groups: dict,
    supported_groups: dict,
    payload_spec_v2: dict | None,
    catalog: dict | None,
    payload_metadata: dict | None,
) -> tuple[dict[str, tuple[str, set[str]]], dict[str, str]]:
    """Return (onboard_default_key -> (slot_id, alt_keys), supported_item_key -> slot_id)."""
    default_to_slot: dict[str, tuple[str, set[str]]] = {}
    item_to_slot: dict[str, str] = {}

    rslots = payload_spec_v2.get("replaceable_slots") if isinstance(payload_spec_v2, dict) else None
    if isinstance(rslots, dict) and rslots:
        for sid, scfg in rslots.items():
            if not isinstance(scfg, dict):
                continue
            default_item = scfg.get("default")
            alts = [x for x in (scfg.get("alternatives") or []) if isinstance(x, str) and x.strip()]
            alt_keys = {key(a) for a in alts}
            if default_item:
                default_to_slot[key(default_item)] = (str(sid), alt_keys)
            for a in alts:
                item_to_slot[key(a)] = str(sid)
        return default_to_slot, item_to_slot

    # Fallback: build slots from payload_metadata / catalog slot_id when payload_spec_v2 wasn't provided
    has_taxonomy = bool(payload_metadata or catalog)
    slot_alts: dict[str, set[str]] = {}
    for grp, items in (supported_groups or {}).items():
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, str):
                continue
            meta = _resolve_item_taxonomy(item, catalog=catalog, payload_metadata=payload_metadata)
            if has_taxonomy and meta:
                if meta.get("mount_mode") == "slot_replacement" or meta.get("deployment_method") == "replaceable_slot":
                    sid = str(meta.get("slot_id") or grp)
                    item_to_slot[key(item)] = sid
                    slot_alts.setdefault(sid, set()).add(key(item))
            elif not has_taxonomy and grp in ("Mechanical_arm", "Visual_sensor"):
                if grp == "Visual_sensor" and "成像系统" not in item:
                    continue
                item_to_slot[key(item)] = grp
                slot_alts.setdefault(grp, set()).add(key(item))

    for grp, items in (onboard_groups or {}).items():
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, str):
                continue
            if is_permanent_auxiliary(item, payload_spec_v2=payload_spec_v2, payload_metadata=payload_metadata, catalog=catalog):
                continue
            meta = _resolve_item_taxonomy(item, catalog=catalog, payload_metadata=payload_metadata)
            if has_taxonomy and meta:
                if meta.get("mount_mode") == "slot_replacement" or meta.get("deployment_method") == "replaceable_slot":
                    sid = str(meta.get("slot_id") or grp)
                    if sid in slot_alts:
                        default_to_slot[key(item)] = (sid, slot_alts[sid])
            elif not has_taxonomy and grp in ("Mechanical_arm", "Visual_sensor") and grp in slot_alts:
                default_to_slot[key(item)] = (grp, slot_alts[grp])
    return default_to_slot, item_to_slot


def _match_replaceable_onboard_slot(
    label: str,
    onboard_groups: dict,
    default_to_slot: dict[str, tuple[str, set[str]]],
    catalog: dict | None,
) -> tuple[str | None, set[str]]:
    token = key(label)
    if token in default_to_slot:
        return default_to_slot[token]
    entry = _lookup_catalog_entry(label, catalog)
    if entry and key(entry.get("name") or "") in default_to_slot:
        return default_to_slot[key(entry["name"])]
    onboard_defaults = [
        item
        for items in (onboard_groups or {}).values()
        if isinstance(items, list)
        for item in items
        if isinstance(item, str) and key(item) in default_to_slot
    ]
    if onboard_defaults:
        try:
            resolved = _resolver({"allowed_values": onboard_defaults}, catalog or {})(label)
            if key(resolved) in default_to_slot:
                return default_to_slot[key(resolved)]
        except InvalidEdit:
            pass
    return None, set()


def _is_inherent_wrist_gripper(
    label: str,
    onboard_groups: dict,
    payload_spec_v2: dict | None,
    catalog: dict | None,
    payload_metadata: dict | None,
) -> bool:
    gripper = _find_onboard_gripper(
        onboard_groups,
        payload_spec_v2=payload_spec_v2,
        catalog=catalog,
        payload_metadata=payload_metadata,
    )
    if not gripper:
        return False
    tk = key(label)
    if tk == key(gripper):
        return True
    meta = _resolve_item_taxonomy(label, catalog=catalog, payload_metadata=payload_metadata)
    return bool(meta.get("sub_category") == "inherent_wrist_gripper")


def evaluate(edits, original, field, catalog):
    """Resolve deletion targets against old names or replaceable onboard slots, enforcing L0/T-handle/slot semantics."""
    resolve = _resolver(field, catalog)
    result = list(original)
    onboard_list = list(field.get("onboard_payloads") or [])
    onboard = {key(item) for item in onboard_list}
    for ob_item in onboard_list:
        ob_meta = _resolve_item_taxonomy(ob_item, catalog=catalog, payload_metadata=field.get("payload_metadata"))
        if ob_meta.get("canonical_name"):
            onboard.add(key(ob_meta["canonical_name"]))
    onboard_groups = field.get("onboard_payload_groups") or {}
    supported_groups = field.get("payload_groups") or {}
    ps2 = field.get("payload_spec_v2") if isinstance(field.get("payload_spec_v2"), dict) else None
    pmeta = field.get("payload_metadata") if isinstance(field.get("payload_metadata"), dict) else None
    default_to_slot, item_to_slot = _build_slot_index(
        onboard_groups, supported_groups, ps2, catalog, pmeta
    )

    def _is_in_onboard(label: str) -> bool:
        tk = key(label)
        if tk in onboard:
            return True
        entry = _lookup_catalog_entry(label, catalog)
        return bool(entry and key(entry.get("name") or "") in onboard)

    for edit in edits:
        # 1. Reject L0 platform mobility/utility items immediately with clear engineering reason
        for label in (*edit.targets, *edit.items):
            l0_msg = _l0_rejection_message(label, catalog=catalog, payload_metadata=pmeta)
            if l0_msg:
                raise InvalidEdit(l0_msg)

        onboard_replace_slots: set[str] = set()
        wrist_quick_change_replace = False
        if edit.action == "replace":
            for label in edit.targets:
                slot_id, _ = _match_replaceable_onboard_slot(label, onboard_groups, default_to_slot, catalog)
                if slot_id and label not in original:
                    onboard_replace_slots.add(slot_id)
                elif _is_inherent_wrist_gripper(label, onboard_groups, ps2, catalog, pmeta) and label not in original:
                    # Explicit swap targeting the inherent wrist gripper:
                    # allow wrist quick-change adapter; reject T-handle tools with ISO 13628-8 explanation.
                    item_metas = [
                        _resolve_item_taxonomy(it, catalog=catalog, payload_metadata=pmeta)
                        for it in edit.items
                    ]
                    if item_metas and all(m.get("sub_category") == "wrist_quick_change_interface" for m in item_metas):
                        wrist_quick_change_replace = True
                    else:
                        t_handle_item = next(
                            (m for m in item_metas if m.get("deployment_method") == "manipulator_t_handle" or m.get("held_by_gripper")),
                            None,
                        )
                        if t_handle_item:
                            cname = t_handle_item.get("canonical_name") or edit.items[0]
                            raise InvalidEdit(
                                f"“{cname}”属于 ISO 13628-8 T型手柄工具，由固有“机械臂末端夹爪 / 夹具”持握作业，"
                                f"无需拆除替换原装夹爪；如需携带请直接添加“{cname}”"
                            )
                        raise InvalidEdit(f"“{label}”是该设备的固有载荷，不能通过选配清单增减或替换")
                elif _is_in_onboard(label) and label not in original:
                    raise InvalidEdit(f"“{label}”是该设备的固有载荷，不能通过选配清单增减或替换")
            for label in edit.items:
                if _is_in_onboard(label) and label not in original:
                    raise InvalidEdit(f"“{label}”是该设备的固有载荷，不能通过选配清单增减或替换")
        else:
            for label in (*edit.targets, *edit.items):
                if _is_in_onboard(label) and label not in original:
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
                    slot_id, alt_keys = _match_replaceable_onboard_slot(label, onboard_groups, default_to_slot, catalog)
                    if slot_id and label not in result:
                        result = [r for r in result if key(r) not in alt_keys]
                        continue
                    if wrist_quick_change_replace and _is_inherent_wrist_gripper(label, onboard_groups, ps2, catalog, pmeta) and label not in result:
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
                pieces = re.split(r"\s+", label.strip())
                if len(pieces) < 2:
                    raise
                resolved = [resolve(piece) for piece in pieces]
            for item in resolved:
                item_slot = item_to_slot.get(key(item))
                if onboard_replace_slots and item_slot not in onboard_replace_slots:
                    raise InvalidEdit(f"“{item}”与待替换的原装载荷不属于同一可替换通道")
                if item_slot:
                    same_slot_keys = {k for k, sid in item_to_slot.items() if sid == item_slot}
                    result = [r for r in result if key(r) not in same_slot_keys]
                if item not in result:
                    result.append(item)
    # Also validate unchanged items. Changing the parent must never silently
    # drop one of the old entries, even if the user did not mention tools.
    return list(dict.fromkeys(resolve(item) for item in result))


def describe(items):
    return "、".join(items) if items else "无"


def receipt(old, new, replacements=None, held_by_gripper=None):
    added = [item for item in new if item not in old]
    removed = [item for item in old if item not in new]
    kept = [item for item in new if item in old]
    changes = [label + "：" + describe(items) for label, items in
               (("新增", added), ("移除", removed), ("保留", kept)) if items]
    rep_notes = [
        f"已用{rep['replacement']}替换原装{'、'.join(rep['replaced'])}"
        for rep in (replacements or [])
    ]
    t_handle_held = [
        h for h in (held_by_gripper or [])
        if isinstance(h, dict) and h.get("deployment_method") == "manipulator_t_handle" and h.get("tool") in new
    ]
    if t_handle_held:
        tools_txt = "、".join(h["tool"] for h in t_handle_held)
        gripper_name = t_handle_held[0].get("gripper") or "机械臂末端夹爪 / 夹具"
        rep_notes.append(f"{tools_txt}由原装{gripper_name}持握作业（原装夹爪保留）")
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
