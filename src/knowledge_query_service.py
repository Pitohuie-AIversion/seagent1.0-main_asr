"""Read-only catalogue access. Never pass a live manager, store or publisher here."""
import re
from dataclasses import dataclass

from .catalogue_assets import asset_facts, carriage_facts
from .draft_turn import turn_segments
from .knowledge_answer import area_facts, robot_facts
from .query_context import Query, Scope, explicit_query


@dataclass(frozen=True)
class ReadTurn:
    queries: tuple[Query, ...]
    edit: str = ""
    hold: bool = False

    @property
    def subject(self):
        subjects = {_antecedent(q) for q in self.queries}
        return subjects.pop() if len(subjects) == 1 else ""


def _antecedent(query):
    if query.other or query.relation in {"ambiguous_asset", "carriers"}:
        return ""
    return query.subject


# Only split an independent imperative. A condition, quote, negation or an
# unrecognized fragment stays intact for the ordinary segmented planner.
_EDIT = re.compile(
    r"^(?:请|顺便|帮我|把|将|另外|然后|再|当前|草稿|任务|的|作业)*"
    r"(?:水深|深度|开始时间|结束时间|携带工具|载荷|机器人|油田|优先级)"
    r"(?:明确)?(?:设置为|设为|改为|改成|修改为|调整为|换成|定为|为|是)"
)
_CONTROL = re.compile(r"发布|下发|接受风险|忽略警告|确认执行|暂停|取消任务|终止|继续执行")
_UNIT_AVAILABILITY = re.compile(
    r"(?:请问|请帮我|帮我|请)?(?:查一下|查查|查询|看看)?(?P<family>[\w -]+?)(?:系列)?(?:下|中|里)?[，,]?\s*"
    r"(?P<when>(?:今天|明天|后天)(?:上午|下午|晚上|早上)?)?(?:都有|有)?哪些(?:可用|可选|空闲)的?(?:单机|机号)"
    r"(?:[，,]\s*(?:最好|请|能否)?(?:能)?(?:列出|告诉我)(?:单机)?(?:编号|机号)(?P<status>(?:和|及)(?:当前|实时)?状态)?)?[。？?]?"
)


def read_turn(kb, text, **context):
    if not isinstance(text, str):
        return None
    fleet = _UNIT_AVAILABILITY.fullmatch(text.strip())
    if fleet and (family := kb.resolve_robot_family(fleet["family"])):
        name = family["full_name"]
        queries = [Query(Scope.CATALOG, "unit_availability", name)]
        if fleet["status"]:
            queries.extend(Query(Scope.REALTIME, "status", unit, status_question="当前状态如何")
                           for robot in device_records(kb, name) for unit in robot["unit_ids"])
        return ReadTurn(tuple(queries))
    query = explicit_query(kb, text, **context)
    if query:
        return ReadTurn((query,))
    parts = list(turn_segments(text).values())
    if len(parts) < 2:
        return None
    reads, remaining = [], []
    for part in parts:
        query = explicit_query(kb, part, **context)
        if query:
            reads.append(query)
            # A follow-up in this same message refers to the new subject.
            # Lists and comparisons do not have a single antecedent.
            context["last"] = _antecedent(query)
            context["last_relation"] = query.relation
        elif part.strip(" ，,！!。；;") not in ("请问", "你好", "您好", "请", "我想了解", "顺便"):
            remaining.append(part)
    if not reads:
        return None
    if not remaining:
        return ReadTurn(tuple(reads))
    if any(_CONTROL.search(part) for part in remaining):
        return ReadTurn(tuple(reads), hold=True)
    if (len(remaining) == 1 and _EDIT.match(remaining[0].strip())
            and not re.search(r"[“”‘’「」？?]|假如|如果|是否|或者|不要|先别|可以吗", remaining[0])):
        return ReadTurn(tuple(reads), edit=remaining[0].strip().rstrip("，,；;"))
    return None


def device_records(kb, subject):
    """Resolve an exact catalogue name, without applying any draft eligibility filter."""
    alias, targets = kb._find_query_entity_targets(subject)
    if not alias or alias.replace(" ", "").casefold() != subject.replace(" ", "").casefold():
        return []
    if len(targets) != 1:
        return []
    return kb._robots_for_entity_target(targets[0], None)[1]


def status_target(kb, subject):
    records = device_records(kb, subject)
    ids = set()
    for record in records:
        if record.get("selected_unit"):
            ids.add(record["selected_unit"]["unit_id"])
        else:
            ids.update(record["unit_ids"])
    return next(iter(ids)) if len(ids) == 1 else None


def catalogue_answer(kb, query):
    if query.relation in {"asset", "ambiguous_asset"}:
        return asset_facts(kb, query.subject)
    if query.relation == "asset_compare":
        return "\n".join(asset_facts(kb, term) for term in (query.subject, query.other))
    if query.relation == "carriers":
        return carriage_facts(kb.get_all_rovs(), query.subject, reverse=True)
    if query.relation == "list":
        models = [r["full_name"] for r in kb.get_all_rovs()]
        return "设备目录中的机器人型号有：" + "、".join(models) + "。" if models else "设备目录暂时没有型号记录。"
    if query.relation == "eligible":
        if not query.task_key:
            return "请说明要核对的任务类型，当前没有可供对照的任务。"
        models = [r["full_name"] for r in kb.get_task_allowed_robot_variants(query.task_key)]
        if not models:
            return "设备目录中没有具备该任务所需能力的型号。"
        return "按任务能力筛选的型号有：" + "、".join(models) + "。实际准入仍需核对参数、单机和环境状态。"
    if query.relation == "unknown":
        return "设备目录中未匹配到该机号，请核对设备名称或编号。"
    if not query.subject:
        return "请说明要查询的设备名称或机号。"
    if query.relation == "area":
        evidence = kb.execute_typed_query("ENVIRONMENT_QUERY", query.subject)
        fields = [r[key] for r in evidence["results"] for key in ("oil_field", "forbidden_area", "dvl_area")
                  if key in r]
        return area_facts(fields[0]) if len(fields) == 1 else "请明确要查询的油田或海域名称。"
    if query.relation == "compare":
        return "\n".join(catalogue_answer(kb, Query(Scope.CATALOG, "summary", name))
                         for name in (query.subject, query.other))
    robots = device_records(kb, query.subject)
    if not robots:
        return "未能唯一确认设备，请核对名称、型号或机号。"
    if query.relation == "carriage":
        return carriage_facts(robots, query.other)
    if query.relation == "depth_check":
        lines = []
        for robot in robots:
            maximum = robot.get("max_depth_m")
            if maximum is None:
                lines.append(f"{robot['full_name']}没有额定水深记录。")
                continue
            result = "满足" if maximum >= query.depth else "不满足"
            lines.append(f"{robot['full_name']}最大作业水深为 {maximum:g} 米，{result} {query.depth:g} 米的水深要求。")
        return "\n".join(lines + ["任务准入还需核对作业类型、设备和环境条件。"])
    if query.scope == Scope.TASK_ADVICE:
        if not query.task_key:
            return "请说明要核对的任务类型，当前没有可供对照的任务。"
        template = kb.task_schemas["task_templates"][query.task_key]
        label = template.get("display_name") or query.task_key
        compatible = [r["full_name"] for r in robots if kb.robot_matches_task(r, query.task_key)]
        if not compatible:
            return f"【{query.subject}】不满足{label}任务的设备能力要求，不在该任务的可选设备范围内。"
        return f"{'、'.join(compatible)}具备{label}所需的作业能力。实际准入仍需核对任务参数、单机和环境状态。"
    if query.relation == "unit_availability":
        units = "、".join(unit for robot in robots for unit in robot["unit_ids"])
        return (f"{query.subject}登记的机号：{units or '无'}。"
                "指定时段能否使用，还需按工单的任务、水深和起止时间核对。")
    return f"【{query.subject}】" + "\n".join(robot_facts(kb, r, query.relation) for r in robots)


def locked_catalogue_answer(kb, text):
    turn = read_turn(kb, text)
    if (not turn or turn.hold or turn.edit or any(q.scope != Scope.CATALOG for q in turn.queries)):
        return None
    return "\n\n".join(catalogue_answer(kb, query) for query in turn.queries)


def telemetry_issue(kb, state, message, environment):
    """Use sample time, not the time of an unrelated telemetry update."""
    from .simulated_time import get_business_timezone, get_current_datetime
    from .telemetry_observations import OBSERVATIONS, observation_age_limits, parse_timestamp

    limit = observation_age_limits(kb.get_constraints())["environment" if environment else "device"]
    samples = state.get(OBSERVATIONS)
    if OBSERVATIONS in state and not isinstance(samples, dict):
        return "缺少有效观测，无法确认当前状态。"
    if environment:
        keys = [k for k in ("water_current_velocity", "water_turbidity", "visibility_m",
                            "obstacle_density", "mothership_support") if k in state]
        if not keys and not any(k in state for k in ("current_velocity", "turbidity")):
            return "未提供有效环境遥测，无法确认当前环境状态。"
        if "current_velocity" in state and "water_current_velocity" not in state:
            keys.append("water_current_velocity")
        if "turbidity" in state and "water_turbidity" not in state:
            keys.append("water_turbidity")
    elif "在线" in message or "离线" in message:
        keys = ["is_online"]
    elif "忙碌" in message or "空闲" in message:
        keys = ["is_busy"]
    elif "电量" in message:
        keys = ["battery"]
    elif "深度" in message or "水深" in message:
        keys = ["depth"]
    else:
        keys = ["overall_status"]
    now = get_current_datetime()
    if now.tzinfo is None:
        now = now.replace(tzinfo=get_business_timezone())
    for field in keys:
        if isinstance(samples, dict):
            observation = samples.get(field) or {}
            if (not isinstance(observation, dict) or observation.get("quality") != "good"
                    or not observation.get("source")):
                return "缺少有效观测，无法确认当前状态。"
            stamp = observation.get("observed_at")
        else:
            stamp = state.get("update_timestamp") or state.get("updated_at")
        try:
            observed = parse_timestamp(stamp)
            # Older read-only snapshots may only carry the sampling time.
            if isinstance(samples, dict) and "received_at" in observation:
                if not observed <= parse_timestamp(observation["received_at"]) <= now:
                    return "观测时间异常，无法确认当前状态。"
            age = (now - observed).total_seconds()
        except (ValueError, TypeError):
            return "观测时间无效，无法确认当前状态。"
        if age < 0:
            return "观测时间异常，无法确认当前状态。"
        if age > limit:
            return f"观测已过期，采样时间为 {stamp}，无法确认当前状态。"
    return ""
