"""Ground device selections in user text and in the last visible set of choices."""
from __future__ import annotations

import re

from .visible_selection_provenance import parse_ordinal_reference, visible_ordinal_matches_candidate

DEVICE_FIELDS = frozenset({
    "equipment_class", "equipment_family", "equipment_type", "equipment_model",
    "equipment_unit_id", "equipment_name", "rov_description",
})
_ASSIGN = re.compile(
    r"^(?:(?:现在|请|这次|本次|这趟|那就|先|就|我想|我要|我|把|将|作业|具体|使用的|用的|请帮我|帮我|改为|改用|换成|改成|"
    r"切换到|采用|选用|使用|配备|选择|指定|换为|设为|设置为|定为|用|选|定|机器人|设备|单机|机器|型号|系列|类别|编号|机号|为|是|[:：])\s*)+"
)
_ACCEPT = re.compile(
    r"(?:好的?[，, ]*)?(?:那就|就|确认|同意|请)?(?:采用|用|接受|选|使用)(?:你|您)?(?:刚才|上面|刚刚)?"
    r"(?:推荐|建议)(?:的)?(?:那台|这台|那一个|那个|这个|设备|机器人|方案)?[。！!]*"
    r"|就用刚才那台[。！!]*"
    r"|(?:好的?[，, ]*)?(?:就用这个推荐|确认采用该选择|确认采用|接受推荐|(?:那就)?按你刚才推荐的选)[。！!]*"
)
_MENU = "可供确认的设备编号"
_CHOICE = re.compile(r"(?:那就|请|我|就)?(?:选用|选择|选|用|使用)?(?:倒数)?(?:第|最后)?[一二三四五六七八九十两\d]+(?:台|个|项|号)?(?:机器人|设备)?[吧。！!]*")


_RATING = re.compile(r"([0-9]+)\s*(HP|CC|马力|匹)", re.I)


def _family_term(term, kb):
    """Match a whole family name or a catalog stem with a generic suffix."""
    term = term.removesuffix("系列").strip()
    family = kb._resolve_family_key(term)
    if family:
        return family
    stem = term.removesuffix("机器人").strip()
    if stem and stem != term:
        family = kb._resolve_family_key(stem)
        if family:
            return family
    matches = [key for key, cfg in kb.robot_fleet["robot_families"].items()
               if stem == cfg["full_name"].removesuffix("深海机器人")]
    return matches[0] if len(matches) == 1 else None


def exact_variant(term, kb):
    """Resolve a catalog spelling or one rating adjacent to a complete family."""
    variant = kb._resolve_robot_variant_exact(term)
    if variant:
        return variant
    specs = list(_RATING.finditer(term))
    if len(specs) != 1:
        return None
    spec = specs[0]
    left, right = term[:spec.start()].strip(), term[spec.end():].strip()
    if right == "机器人":
        right = ""
    if left and right:
        return None
    family = None
    if left or right:
        name = left.removesuffix("的") if left else right.removeprefix("的")
        family = _family_term(name.strip(), kb)
        if not family:
            return None
    unit = "HP" if spec[2] in ("马力", "匹") else spec[2].upper()
    rating = spec[1] + unit
    matches = [item for item in kb.get_all_rovs()
               if (not family or family == item["family_id"])
               and item["full_name"].split()[-1].upper() == rating]
    return matches[0] if len(matches) == 1 else None


_CN_UNIT_ORD = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def _parse_unit_serial(raw: str) -> str | None:
    if raw.isdigit():
        return f"{int(raw):03d}"
    if raw in _CN_UNIT_ORD:
        return f"{_CN_UNIT_ORD[raw]:03d}"
    return None


def _resolve_rated_unit(term: str, kb):
    """Resolve expressions like '观察级75HP一号机' or '轻型150HP2号机' to a unique fleet unit."""
    m = re.fullmatch(r"(?P<prefix>.+?)(?P<ord>[一二两三四五六七八九十\d]+)号机", term.strip())
    if not m:
        return None
    serial = _parse_unit_serial(m["ord"])
    if not serial:
        return None
    prefix = m["prefix"].strip(" -_")
    variant = exact_variant(prefix, kb)
    family_id = variant["variant_id"] if variant else None
    if variant:
        matches = [
            u for u in kb.robot_fleet.get("fleet_units", [])
            if u.get("variant_id") == family_id and str(u.get("serial_no", "")).zfill(3) == serial
        ]
        return matches[0] if len(matches) == 1 else None
    fam = _family_term(prefix, kb)
    if fam:
        fam_variants = {
            v["variant_id"] for v in kb.get_all_rovs() if v.get("family_id") == fam
        }
        matches = [
            u for u in kb.robot_fleet.get("fleet_units", [])
            if u.get("variant_id") in fam_variants and str(u.get("serial_no", "")).zfill(3) == serial
        ]
        return matches[0] if len(matches) == 1 else None
    specs = list(_RATING.finditer(prefix))
    if len(specs) == 1:
        spec = specs[0]
        left = prefix[:spec.start()].strip(" -_")
        right = prefix[spec.end():].strip(" -_")
        if not right or right == "机器人":
            class_id = kb.exact_class_alias(left.removesuffix("的").strip())
            if class_id:
                unit_suffix = "HP" if spec[2] in ("马力", "匹") else spec[2].upper()
                rating = spec[1] + unit_suffix
                cls_variants = {
                    v["variant_id"]
                    for v in kb.get_all_rovs()
                    if v.get("robot_class") == class_id
                    and (
                        v.get("full_name", "").split()[-1].upper() == rating
                        or (unit_suffix == "HP" and str(v.get("power_hp") or "") == spec[1])
                    )
                }
                matches = [
                    u for u in kb.robot_fleet.get("fleet_units", [])
                    if u.get("variant_id") in cls_variants and str(u.get("serial_no", "")).zfill(3) == serial
                ]
                return matches[0] if len(matches) == 1 else None
    return None


def named_devices(clauses, kb):
    """Resolve complete catalog terms, never a substring of an ID, question or tool."""
    units, models, families, classes = set(), set(), set(), set()
    if kb is None:
        return units, models, families, classes
    for clause in clauses:
        text = clause.strip(" ，,。；;！!.\n")
        raw_head = _ASSIGN.sub("", re.split(r"并(?:携带|带上|带|搭载)", text, 1)[0]).strip()
        if not raw_head:
            continue
        candidates_to_try = [raw_head]
        action_head = re.split(r"(?:去|来)?(?:巡检|埋设|操作|执行|检查|作业)", raw_head, 1)[0].strip()
        if action_head and action_head != raw_head:
            candidates_to_try.append(action_head)
        for term in candidates_to_try:
            unit = kb._resolve_robot_unit_exact(term) or _resolve_rated_unit(term, kb)
            if unit:
                units.add(unit["unit_id"])
                break
            variant = exact_variant(term, kb)
            if variant:
                models.add(variant["full_name"])
                break
            class_id = kb.exact_class_alias(term)
            if class_id:
                classes.add(class_id)
                break
            family = _family_term(term, kb)
            if family:
                families.add(family)
                break
    return units, models, families, classes


def discard_device_proposals(extraction):
    """Discard untrusted selection values and claimed provenance together."""
    extraction["slot_candidates"] = [
        c for c in extraction.get("slot_candidates", [])
        if c.get("canonical_key") not in DEVICE_FIELDS
    ]
    issues = extraction.get("unresolved", [])
    for reason in extraction.pop("rejected_device", ()):
        if reason in issues:
            issues.remove(reason)


def requests_advice(text):
    return bool(re.search(r"推荐|建议|选型|哪(?:种|款|台|个)|适合|合适|怎么选|如何选|\b(?:recommend\w*|suggest\w*|which)\b",
                          text, re.I) and not re.search(r"(?:不要|不必|无需|别|不用|暂不|先不)(?:再)?(?:推荐|建议)", text))


# Match a complete request. Catalog, telemetry and conditional edits carry
# additional qualifiers and must keep their own handlers.
_CANDIDATE_QUERY = re.compile(
    r"(?:再|然后|顺便|另外)?(?:请|麻烦)?(?:帮我|给我)?(?:列出|列一下|看看|告诉我)?"
    r"(?:这单|当前任务|本单|这项任务|这个任务)?(?:里|中)?"
    r"(?:有哪些|有什么|哪些)?(?P<match>匹配|适配|符合条件|合适)?(?:的|且|并且)?"
    r"(?P<select>可以选择|可以选|可选择|可选|能选|能用|可供选择|可以用)?(?:的)?"
    r"(?:哪些)?(?:(?:哪几台|哪台)(?:机器人|设备|单机)?|机器人编号|设备编号|单机编号|机号|机器人|设备|单机)(?:有哪些|有哪几台)?(?P<postselect>可选|可以选(?:择)?|能选|能用|可以用)?"
)


def asks_for_unit_options(text):
    question = text.strip().rstrip("。？！?!")
    if re.fullmatch(r"(?:which|what) (?:robots|units) (?:are available|can (?:I|we) (?:use|choose|select))"
                    r"(?: for (?:this|the current) (?:order|task|job))?", question, re.I):
        return True
    match = _CANDIDATE_QUERY.fullmatch(question)
    return bool(match and (match["match"] or match["select"] or match["postselect"]))


def standalone_menu_request(part):
    """Recognize a whole request for choices, never a preference or condition."""
    return bool(re.fullmatch(
        r"(?:再|然后|顺便|另外)?(?:请|帮我|请帮我)?"
        r"(?:推荐|建议)(?:一台|一个|一下|个)?(?:合适的|适用的)?(?:设备|机号|机器人|单机)", part,
    ))


def menu(options, *, after_edit=False):
    if not options:
        return "暂无可选设备。未修改设备。"
    if after_edit:
        # Ordinal confirmation is reserved for a standalone, exact menu.
        return f"{_MENU}：{'、'.join(options)}。未修改设备，请明确指定机号。作业条件仍需通过准入校验。"
    lines = [f"{i}. {unit}" for i, unit in enumerate(options, 1)]
    return "\n".join([_MENU + "：", *lines, "未修改设备，请按序号或机号明确选择。"])


def menu_choice(message, previous, options):
    """Resolve only the immediately preceding server-rendered menu, then recheck eligibility."""
    text = message.strip()
    accepts = _ACCEPT.fullmatch(text)
    ordinal = ordinal_choice(text)
    rows = menu_rows(previous, explicit=not (accepts or ordinal))
    direct = next((unit for unit in rows if unit.casefold() == text.casefold()), None)
    if not direct and not accepts and not ordinal:
        return None, None
    if not rows:
        if previous.startswith(_MENU + "："):
            return None, "无法从上一轮选项中唯一确定设备，请明确指定机号。"
        if text.rstrip("。！!") == "就用刚才那台":
            return None, "上一轮没有可确认的设备，请查询候选后重新选择。"
        if ordinal and "台" in text:
            return None, "上一轮没有可用的设备列表，请明确指定机号。"
        return None, None
    selected = direct or (rows[0] if accepts and len(rows) == 1 else None)
    if ordinal:
        terms = {unit: {unit} for unit in rows}
        selected = next((unit for unit in rows
                         if visible_ordinal_matches_candidate(previous, ordinal, unit, terms)), None)
    if selected:
        if selected in options:
            return selected, None
        return None, "原选项已不在当前任务的候选中，请重新查询机号并重新选择。"
    return None, "无法从上一轮选项中唯一确定设备，请明确指定机号。"


def menu_rows(previous, *, explicit=False):
    if explicit:
        # A menu appended to an edit receipt only authorizes a literal ID.
        tail = previous.rsplit("\n\n", 1)[-1]
        if tail.startswith(_MENU + "："):
            values = tail.removeprefix(_MENU + "：").partition("。")[0].split("、")
            if tail == menu(values, after_edit=True):
                return values
    if not previous.startswith(_MENU + "："):
        return []
    rows = re.findall(r"^\d+\. (\S+)$", previous, re.M)
    return rows if rows and previous == menu(rows) else []


def acceptance(message):
    return bool(_ACCEPT.fullmatch(message.strip()))


def accepts_recommendation(message, previous):
    accepted = acceptance(message) or message.strip().rstrip("。！!") == "确认"
    return accepted and recommended_value(previous) is not None


def ordinal_choice(message):
    text = message.strip()
    return parse_ordinal_reference(text) if _CHOICE.fullmatch(text) else None


def recommended_value(previous):
    """Only an explicit, single recommendation, never another mention on the same page."""
    matches = re.findall(
        r"(?:明确推荐(?:作业设备型号|设备型号|机器人系列|机器人类别)?|推荐选项为)"
        r"(?:【([^】\n]+)】|([^。；，,\n]+))", previous,
    )
    if len(matches) == 1:
        return (matches[0][0] or matches[0][1]).strip()
    return None
