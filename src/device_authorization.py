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
    r"|(?:好的?[，, ]*)?(?:就用这个推荐|确认采用该选择|确认采用|接受推荐|(?:那就)?按你刚才推荐的选)[。！!]*"
)
_MENU = "可供确认的设备编号"
_CHOICE = re.compile(r"(?:那就|请|我|就)?(?:选用|选择|选|用|使用)?(?:倒数)?(?:第|最后)?[一二三四五六七八九十两\d]+(?:台|个|项|号)?(?:机器人|设备)?[吧。！!]*")


_RATING = re.compile(r"([0-9]+)\s*(HP|CC|马力|匹)", re.I)


def _family_term(term, kb):
    """Match a whole family name or a catalog stem with a generic suffix."""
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


def named_devices(clauses, kb):
    """Resolve complete catalog terms, never a substring of an ID, question or tool."""
    units, models, families, classes = set(), set(), set(), set()
    if kb is None:
        return units, models, families, classes
    fleet = kb.robot_fleet
    for clause in clauses:
        text = clause.strip(" ，,。；;！!.\n")
        term = _ASSIGN.sub("", re.split(r"并(?:携带|带上|带|搭载)", text, 1)[0]).strip()
        if not term:
            continue
        unit = kb._resolve_robot_unit_exact(term)
        if unit:
            units.add(unit["unit_id"])
            continue
        variant = exact_variant(term, kb)
        if variant:
            models.add(variant["full_name"])
            continue
        family = _family_term(term, kb)
        if family:
            families.add(family)
            continue
        for key, cfg in fleet["robot_classes"].items():
            if term in (cfg["full_name"], *cfg.get("aliases", ())):
                classes.add(key)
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


def before_menu(text):
    """Only detach an independent request, never a constraint or a preference."""
    match = re.fullmatch(
        r"(.+?)[，,。；;]\s*(?:再|然后|顺便|另外)?(?:请|帮我|请帮我)?"
        r"推荐(?:一台|一个|一下|个)?(?:合适的|适用的)?(?:设备|机号|机器人|单机)[。！!]*", text.strip(),
    )
    # A bare depth can describe the selection criteria without authorizing
    # an edit. Require an independent imperative as well as a valid binding.
    if match and re.search(r"(?:改|设置|设定|设|调整)[成为]", match[1]):
        return match[1]
    return None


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
    if not accepts and not ordinal:
        return None, None
    if not previous.startswith(_MENU + "："):
        if ordinal and "台" in text:
            return None, "上一轮没有可用的设备列表，请明确指定机号。"
        return None, None
    rows = re.findall(r"^\d+\. (\S+)$", previous, re.M)
    if rows and previous == menu(rows):
        if accepts and len(rows) == 1 and rows[0] in options:
            return rows[0], None
        if ordinal:
            terms = {unit: {unit} for unit in rows}
            for unit in rows:
                if unit in options and visible_ordinal_matches_candidate(previous, ordinal, unit, terms):
                    return unit, None
    return None, "无法从上一轮选项中唯一确定设备，请明确指定机号。"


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
