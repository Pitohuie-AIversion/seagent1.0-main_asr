"""Read scopes are independent of the conversation phase and of write authority."""
from dataclasses import dataclass
from enum import Enum
import re

from .business_queries import rating_subject, task_key_for_query


class Scope(str, Enum):
    CATALOG = "catalog"
    REALTIME = "realtime"
    TASK_CONTEXT = "task_context"
    TASK_ADVICE = "task_advice"


@dataclass(frozen=True)
class Query:
    scope: Scope
    relation: str
    subject: str = ""
    task_key: str | None = None
    other: str = ""
    depth: float | None = None
    status_question: str = ""


_TASK_REFERENCE = re.compile(
    r"(?:当前|这次|本次|这项|该|这个|我的|正在进行的)(?:的)?(?:任务|草稿|设备|机器人|作业|工单)"
    r"|已选|选中的|任务中|任务里|目前选|本任务|当前选择|当前可选|current (?:task|draft|robot)", re.I)
_ADVICE = re.compile(r"适合|适用|胜任|推荐|准入|允许|可选|选型|能否执行|能执行|能做.*(?:巡检|埋设)|可(?:以)?用于|能否用|适不适合|能不能做|可以做.*(?:巡检|埋设)|"
                     r"能不能用|能用吗|符合.*要求|建议|recommend|suitable|eligible", re.I)
_LIVE = re.compile(r"在线|离线|实时|当前(?:水深|深度|状态)|现在(?:水深|深度|状态)|忙碌|空闲|电量|故障|"
                   r"状态(?:如何|怎么样|怎样|正常|是什么)|online|battery", re.I)


def scope_for(text, intent, relation=None, source=None):
    if intent == "TASK_STATUS" or relation in {"filled_fields", "missing_fields"}:
        return Scope.TASK_CONTEXT
    if intent == "DEVICE_STATUS" or source == "realtime_state" or relation == "status" or _LIVE.search(text):
        return Scope.REALTIME
    if _ADVICE.search(text) or relation == "recommend":
        return Scope.TASK_ADVICE
    if _TASK_REFERENCE.search(text):
        return Scope.TASK_CONTEXT
    return Scope.CATALOG


def retrieval_context(kb, intent, text, context):
    """Copy only the evidence needed by this read. Never mutate a caller's task dict."""
    scope = scope_for(text, intent, context.get("relation"), context.get("source_policy"))
    if scope != Scope.CATALOG:
        return dict(context, task_type_key=task_key_for_query(kb, text, context.get("task_type_key")))
    allowed = ("subject_type", "subject_text", "relation", "source_policy")
    result = {k: context[k] for k in allowed if k in context}
    # An explicit device outweighs a stale selector supplied by the planner.
    if result.get("subject_type") in {"device", "device_class", "device_family"}:
        if kb._find_query_entity_targets(text)[1]:
            result.pop("subject_text", None)
    return result


def task_history(history):
    """Never pass catalogue answers, numbers or device lists as field evidence."""
    return [{"role": row["role"], "content": row.get("task_content", row["content"])}
            for row in history if not row.get("knowledge_read") and "role" in row and "content" in row]


def last_subject(history):
    if history and history[-1].get("role") == "assistant":
        return history[-1].get("knowledge_subject", "")
    return ""


_PREFIX = re.compile(r"^(?:你好|您好|请问|请|麻烦|帮我|我想知道|我想了解|给我|顺便|再|另外|然后|你知道|你了解|"
                     r"查一下|查询|告诉我|能否|能不能|可以|能|想问一下|[，,])+")
_PRONOUN = re.compile(r"它们|它|该设备|这(?:台|个|款)(?:设备|机器人|机器)")
_LIST = re.compile(r"(?:系统|项目|知识库|你们)?(?:中|里)?(?:当前|目前)?(?:支持|有|列出|展示|查看)?"
                   r"(?:哪些|什么|所有|全部)(?:的)?(?:机器人|设备)(?:型号|系列|清单|列表)?")
_ABOUT = re.compile(r"(?:介绍|说说|说一说|讲讲|讲一讲|讲解|解释|描述|科普|了解|看看|说|讲)(?:一下|下)?")
_PROPERTIES = (
    ("payload", r"(?:能|可以|支持|可|默认|已经|已|自带|出厂|固有|有|都)*(?:搭载|携带|配备|加装|带|安装|装)?"
                r"(?:了|的|有|哪些|什么|可选|固有|默认|扩展|自带)*(?:载荷|工具|传感器)(?:有|是|都|包括)?(?:什么|哪些|有哪些|清单|配置)?"),
    ("power", r"(?:额定)?(?:功率|马力)(?:是|有|为)?(?:多少|多大)?|多少(?:马力|匹)"),
    ("weight", r"(?:空气中)?(?:重量|自重)(?:是|有|为)?(?:多少|多大)?|有?多重"),
    ("size", r"(?:外形)?尺寸(?:是|有|为)?(?:多少|多大|什么)?"),
    ("units", r"(?:有哪些|有多少|有几台|所有)?(?:单机|机号|编号)(?:是|有)?(?:哪些|多少|什么)?"),
    ("describe", r"(?:是(?:个)?啥(?:东西|机器人|设备)?|是干嘛的|(?:能|可以)(?:干|做)啥(?:活儿?)?|"
                 r"(?:给我)?(?:介绍|说|讲)(?:一下|下)(?:吧|呗)?|是(?:个|一款|一台|一种)?什么(?:样的)?(?:东西|机器人|设备|型号|系列|类型)?|"
                 r"属于(?:什么|哪种|哪一类|哪个|哪类)(?:系列|类型|类别|设备|机器人)|"
                 r"(?:有|都|具备|支持|能做|能干|可以做|能执行|可以执行|是做|是干)*(?:什么|哪些)(?:用途|功能|能力|任务|作业|用|的)?|"
                 r"(?:详细|基本|具体)?(?:介绍|参数|资料|信息|简介|型号|所属系列|功能|用途|能力|作业能力|特点)(?:是什么|有哪些|如何|怎么样)?|怎么样)"),
)
_PROPERTIES = tuple((key, re.compile(pattern)) for key, pattern in _PROPERTIES)
_REFERENCE = re.compile(r"(?:当前任务(?:选中|使用)?的?|当前|已选的?)(?:机器人|设备)")
_COMPARE = re.compile(r"(?:对比|比较)(?:一下)?(.+?)(?:和|与|跟)(.+)|(.+?)(?:和|与|跟)(.+?)(?:的)?(?:有什么区别|有什么不同|有何区别|区别|对比)")
_AREA = re.compile(r"(.+?)(?:的)?(?:在哪里|在哪儿|在哪|位于哪里|坐标(?:是什么|是多少)?|经纬度(?:是多少)?|"
                   r"水深(?:为|是|有)?(?:多少米?|多深)|是什么|介绍|基本信息)")


def compact(text):
    return re.sub(r"\s+", "", text).strip("。！？?!，,；;.")


def _exact(kb, name):
    alias, targets = kb._find_query_entity_targets(name)
    return alias if targets and compact(alias).casefold() == name.casefold() else ""


def _subject(kb, name, last, selected):
    if _PRONOUN.fullmatch(name):
        return last
    if _REFERENCE.fullmatch(name):
        return selected
    return _exact(kb, name)


def explicit_query(kb, text, *, last="", selected="", task_key=None):
    """Recognize complete read clauses independently of a possibly faulty model plan."""
    original = compact(text)
    body = _PREFIX.sub("", original).removesuffix("呢").removesuffix("啊")
    if not body or re.search(r"[，,。；;？！?!]|(?:不要|取消|改为|修改|新建|创建|改成|先别|发布|如果|假设)", body):
        return None
    if _LIST.fullmatch(body):
        return Query(Scope.CATALOG, "list")
    if re.fullmatch(r"(?:当前任务|本次任务|这次任务|管缆巡检|管缆埋设)(?:中|的)?(?:可选|可用|支持|可以用|能用|有)"
                    r"哪些(?:可选|可用|合适的)?(?:设备|机器人)(?:型号)?", body):
        return Query(Scope.TASK_ADVICE, "eligible", task_key=task_key_for_query(kb, body, task_key))
    pair = _COMPARE.fullmatch(body)
    if pair:
        a, b = [_exact(kb, term) for term in pair.groups() if term]
        if a and b:
            return Query(Scope.CATALOG, "compare", a, other=b)
    intro = _ABOUT.match(body)
    if intro:
        body = body[intro.end():].removesuffix("吗").removesuffix("吧")
    elif original.startswith(("你知道", "你了解")) and body.endswith("吗"):
        subject = _exact(kb, body[:-1])
        if subject:
            return Query(Scope.CATALOG, "describe", subject)
    if not intro and not re.search(r"啥|嘛|多少|多大|多重|多深|什么|哪些|几台|哪[个类种里儿]|在哪|怎么|如何|"
                               r"上限|水深|深度|重量|功率|马力|尺寸|自重|机号|编号|载荷|工具|传感器|"
                               r"介绍|参数|资料|信息|简介|型号|系列|功能|用途|能力|特点|坐标|经纬度|"
                               r"在线|离线|空闲|忙碌|电量|故障|状态|工作|作业|运行|任务|巡检|埋设|吗|么", body):
        return None
    # Match the whole entity, never the prefix of an unknown variant or unit.
    name = rating_subject(body, allow_task_reference=True)
    if name:
        if _REFERENCE.fullmatch(name):
            return Query(Scope.TASK_CONTEXT, "rating", selected)
        subject = _subject(kb, name, last, selected)
        if subject or _PRONOUN.fullmatch(name):
            return Query(Scope.CATALOG, "rating", subject)
        if name.endswith("号机"):
            return Query(Scope.CATALOG, "unknown")
    area = _AREA.fullmatch(body)
    if area or intro:
        area_name = area[1] if area else body
        alias, targets = kb._find_environment_entity_targets(area_name)
        if targets and compact(alias).casefold() == area_name.casefold():
            return Query(Scope.CATALOG, "area", alias)
    reference = _REFERENCE.match(body)
    pronoun = _PRONOUN.match(body)
    if reference or pronoun:
        token = (reference or pronoun)[0]
        subject = selected if reference else last
    else:
        alias, targets = kb._find_query_entity_targets(body)
        if not targets or not body.casefold().startswith(compact(alias).casefold()):
            return None
        token = compact(alias)
        subject = alias
    tail = body[len(token):].removeprefix("的")
    scope = Scope.TASK_CONTEXT if reference else Scope.CATALOG
    if not tail and intro:
        return Query(scope, "describe", subject)
    if re.match(r"^[零〇一二三四五六七八九十百两\d]+号机", tail):
        return Query(Scope.CATALOG, "unknown")
    depth = re.fullmatch(r"(?:能否|可以|能|能不能)?在(\d+(?:\.\d+)?)米(?:的)?(?:水深|深度)?(?:下)?(?:工作|作业|运行)(?:吗|么)?", tail)
    if depth:
        return Query(scope, "depth_check", subject, depth=float(depth[1]))
    if _LIVE.search(tail) and re.fullmatch(r"(?:现在|当前|目前|实时|是否|还|的|是|有)*(?:在线|离线|空闲|忙碌|电量|故障|状态|深度|水深)"
                                          r"(?:吗|么|如何|怎么样|是多少|是多少米|正常吗|怎样|是什么|还有多少|剩多少|还剩多少)?", tail):
        return Query(Scope.REALTIME, "status", subject, status_question=text)
    if _ADVICE.search(tail) and re.fullmatch(
            r"(?:能|可以|是否|适合|适不适合|适用|用|于|能否|不能|执行|做|胜任|参与|本次|当前|这次|这个|该|我的|的|任务|作业|"
            r"管缆巡检|管缆埋设|采油树控制面板插入|采油树控制面板拔出|巡检|吗|么)+", tail):
        return Query(Scope.TASK_ADVICE, "suitability", subject, task_key_for_query(kb, text, task_key))
    for relation, pattern in _PROPERTIES:
        if pattern.fullmatch(tail):
            return Query(scope, relation, subject)
    return None
