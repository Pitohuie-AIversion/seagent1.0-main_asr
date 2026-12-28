"""Explicit worksheet option lists, resolved from the same catalogues used for admission."""
import logging
import re

from .device_authorization import asks_for_unit_options

logger = logging.getLogger(__name__)

_TASK = r"(?:水下|海底)?(?:作业任务|任务|工单|作业)(?:类型|种类|模板)?"
_SITE = r"(?:油气田|油田|气田|作业油田)(?:名称)?"
_WHICH = r"(?:有哪些|哪些|有哪几[个种类项处座]|哪几[个种类项处座]|有什么|什么)"
_ACTION = r"(?:可以|能够|可供|能|可)?(?:创建|新建|建立|建|选择|选用|选|开展|执行)"
_PREFIX = re.compile(r"^(?:你好[，,]?)?(?:请问|我想知道|麻烦你|麻烦|请帮我|帮我|请)?")
_SCOPE = re.compile(r"^(?:本单|本次任务|本工单|当前任务|这个任务|这张工单|这张单|这单|"
                    r"(?:系统|项目|目录|知识库)(?:中|里)?)(?:的)?")
_LIST = r"(?:列出|列一下|展示|显示|查看|列举|告诉我|给我看看|给我列出)"
# A filter on the worksheet's saved depth selects from the same site menu.
# Hypotheticals and new numeric limits belong to the ordinary projected read/write path.
_SITE_DEPTH_LIST = re.compile(
    rf"(?:本次|这次|这趟|本单|这单)?(?:作业)?{_WHICH}{_SITE}(?:能|可以)?(?:符合|匹配|适合|满足)"
    r"(?:当前|刚才|本单|此次|这次|该|这个)(?:填写|提供|记录)?的?(?:作业)?水深(?:要求)?(?:呢|吗)?"
)
_TASK_INTRO = re.compile(r"^(?:我想|我要|我准备|我打算|我需要)(?:创建|新建|建)(?:一个|一张|个)?(?:任务|工单)[，,。；;]")
_CATALOG = re.compile(r"系统|项目|目录|知识库|收录|所有|全部|完整|all |catalog", re.I)


def _menu_pattern(noun):
    # The whole clause must ask for a list. A named entity, a property, an edit
    # or a hypothetical belongs to the normal knowledge/transaction path.
    return re.compile(
        rf"(?:(?:我)?(?:目前|现在|当前|一共)?(?:都|还)?(?:支持|收录了?|提供|适合|{_ACTION})?{_WHICH}"
        rf"(?:可选的?|可创建的|可用的|支持的)?{noun}(?:{_ACTION}|可用|可选)?"
        rf"|(?:可选择的|可创建的|可选的|可用的)?{noun}(?:都)?(?:{_ACTION})?(?:{_WHICH}|可选项|列表|清单)(?:个|种|项)?(?:可选|能选)?"
        rf"|{_LIST}(?:(?:当前|本单|系统|目录)(?:中|里|内)?的?)?(?:所有|全部)?(?:可用|可选|可创建|支持|匹配|收录)?的?{noun}(?:清单|列表|选项)?)"
        r"(?:呢|吗|吧)?"
    )


_PATTERNS = [(key, _menu_pattern(noun)) for key, noun in (("tasks", _TASK), ("oilfields", _SITE))]
_EN = re.compile(
    r"(?:please )?(?:(?:which|what) (?:types of )?(?:underwater )?(?P<which>tasks?|work orders?|oil ?fields?) "
    r"(?:can (?:i|we) (?:create|choose|select|use)|are (?:available|supported|listed))"
    r"|(?:list|show)(?: me)? (?:all |available |supported )?(?P<list>task types|tasks|work orders|oil ?fields))"
    r"(?: for (?:this|the current) (?:task|order)| in the catalog(?:ue)?)?", re.I)


_SCHEMA_LISTS = {kind: _menu_pattern(noun) for kind, noun in
                 (("tools", "工具"), ("cables", "管缆类型"))}


_WELLHEADS = _menu_pattern(r"井口(?:编号)?(?:(?:可以|可|能)作业)?")
_WELLHEADS_EN = re.compile(r"(?:which|what) wellheads? (?:are available|can (?:I|we) (?:choose|use|work on))|"
                           r"(?:list|show)(?: me)? (?:the )?(?:available )?wellheads?", re.I)


def asks_for_wellheads(message):
    text = message.strip().rstrip("。！？?!.")
    compact = _SCOPE.sub("", _PREFIX.sub("", re.sub(r"\s+", "", text)))
    compact = re.sub(r"^(?:当前|这个|本)(?:油气田|油田|气田)(?:的)?", "", compact)
    return bool(_WELLHEADS.fullmatch(compact) or _WELLHEADS_EN.fullmatch(text))


_ROBOTS = _menu_pattern(r"(?:作业)?(?:机器人|设备)")


def worksheet_robot_list(message):
    """An unqualified equipment list can refer to the active order's selection step."""
    text = _PREFIX.sub("", re.sub(r"\s+", "", message.strip().rstrip("。！？?!")))
    return not _CATALOG.search(text) and bool(_ROBOTS.fullmatch(_SCOPE.sub("", text)))


def schema_options(message):
    compact = _PREFIX.sub("", re.sub(r"\s+", "", message.strip().rstrip("。！？?!")))
    text = _SCOPE.sub("", compact)
    return next((kind for kind, pattern in _SCHEMA_LISTS.items() if pattern.fullmatch(text)), None)


def explicit_options(message):
    text = message.strip().rstrip("。！？?!．.").strip()
    if asks_for_wellheads(text):
        return "wellheads"
    en = _EN.fullmatch(text)
    if en:
        noun = en["which"] or en["list"]
        return "tasks" if "oil" not in noun.lower() else _site_scope(text)
    compact = _PREFIX.sub("", re.sub(r"\s+", "", text))
    if re.fullmatch(r"(?:(?:当前任务和设备支持的|当前任务的|这单的|本单的|本次的))?(?:可携带|可选配|可选|选配|可加装)(?:的)?(?:工具|载荷)(?:都有|有)?哪些(?:呢|吗)?", compact):
        return "tools"
    hierarchy = re.fullmatch(
        r"(?:(?:支持|适合|匹配|符合)?(?:当前任务|本次作业|这张工单|本单|这个任务|这次任务)的?)?"
        r"(?:(?:有)?哪些)?(?:可选的?|可用的?)?(?:作业)?(?:机器人|设备)(系列|型号)"
        r"(?:都)?(?:有哪些|有哪几种|可以选哪些|可选|可用|能选)?(?:呢|吗)?", compact)
    if hierarchy and re.search(r"哪些|哪几种|可选|可用|能选", compact):
        return "families" if hierarchy[1] == "系列" else "models"
    if _SITE_DEPTH_LIST.fullmatch(compact):
        return "oilfield_choices"
    for key, pattern in _PATTERNS:
        query = _TASK_INTRO.sub("", compact) if key == "tasks" else compact
        if pattern.fullmatch(_SCOPE.sub("", query)):
            return key if key == "tasks" else _site_scope(query)
    return None


def _site_scope(text):
    if re.search(r"本单|这单|本次任务|本工单|这张(?:单|工单)|当前任务|这个任务|for (?:this|the current) (?:task|order)", text, re.I):
        return "oilfield_choices"
    return "oilfield_catalogue" if _CATALOG.search(text) else "oilfield_choices"


def catalogue_list(kind, kb, linker, state, english=False):
    source = "task templates" if kind == "tasks" else "oilfield directory"
    separator = ", " if english else "、"
    try:
        if kind == "tasks":
            names = kb.get_all_task_type_values()
            if not all(isinstance(name, str) and name.strip() for name in names):
                raise ValueError("Invalid task type")
            if not names:
                return ("No task types are configured." if english else "当前没有已配置的可创建任务类型。"), []
            return ("You can create: " if english else "可以创建的任务有：") + separator.join(names) + (
                ". Which task would you like to create?" if english else "。你想创建哪一项？"), names

        depth = state.get("water_depth") if kind == "oilfield_choices" else None
        names = []
        sites = kb.environment["oil_fields"]
        if not isinstance(sites, list):
            raise ValueError("Invalid oilfield directory")
        if not sites:
            return ("The oilfield directory is empty." if english else "油气田目录目前没有登记条目。"), []
        for site in sites:
            name = site["name"]
            if not isinstance(name, str) or not name.strip() or not site["id"]:
                raise ValueError("Invalid site entry")
            if depth is None:
                names.append(name)
            else:
                check = linker.evaluate_context(entity_id=site["id"], water_depth=depth)
                if check.depth_status == "within_reference":
                    names.append(name)
                elif check.depth_status != "exceeded_reference":
                    raise ValueError("Invalid depth comparison")
    except (KeyError, TypeError, ValueError, OSError):
        logger.warning("Could not read %s for option list", source, exc_info=True)
        return ("The directory is unavailable. Please try again." if english
                else "暂时无法核实目录，请稍后重试。"), []

    items = separator.join(names)
    if depth is not None:
        if not names:
            return (f"No registered site meets the depth limit for {depth:g} m." if english
                    else f"按这张工单的水深 {depth:g} 米核对，没有登记油气田满足水深上限。"), []
        return (f"Sites meeting the directory depth limit for {depth:g} m: {items}." if english
                else f"按这张工单的水深 {depth:g} 米核对，满足目录水深上限的有：{items}。"), names
    result = ("Registered sites: " if english else "目录已登记的油气田有：") + items + ("." if english else "。")
    if kind == "oilfield_choices":
        result += (" Provide the work depth to narrow the list." if english else "提供作业水深后，可以进一步筛选。")
    return result, names


def conflicting_tool_subject(message, context):
    """A model's tool label alone cannot ground a list of tasks or sites."""
    subject = context.get("subject_text") or ""
    if re.search(r"工具|载荷|负载|搭载|加装|携带|tools?|payloads?", message, re.I):
        return False
    if asks_for_unit_options(message):
        return True
    # A task list is incompatible with payload evidence regardless of the
    # planner's subject category (including general_concept).
    if (re.search(r"任务|工单", message) and re.search(r"任务|工单", subject)
            and re.search(r"能建|可建|创建|新建", message)):
        return bool(re.search(r"什么|哪|有啥|清单|列出", message))
    if context.get("subject_type") not in {"task", "system_rule", "environment", "general_concept"}:
        return False
    return bool(re.search(r"任务类型|可创建的任务|油田|气田|task types?|oil ?fields?", subject, re.I)
                and re.search(r"哪些|列出|清单|有啥|可选|which|list", message, re.I))
