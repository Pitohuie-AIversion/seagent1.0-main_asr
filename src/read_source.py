"""Choose an evidence source for an unresolved, standalone read; no write capability."""
import json
import logging

from .interaction_plan import TARGETS, REFERENCES
from .model_profile import ModelRole

logger = logging.getLogger(__name__)
SCHEMA = {
    "type": "object",
    "properties": {
        "target": {"type": "string", "enum": [*TARGETS, "other"]},
        "reference": {"type": "string", "enum": list(REFERENCES)},
        "field": {"type": ["string", "null"]},
        "device": {"type": ["string", "null"]},
    },
    "required": ["target", "reference", "field", "device"],
    "additionalProperties": False,
}
INSTRUCTION = """为水下作业系统选择回答这一个只读问题所需的证据。仅输出指定 JSON。
target 含义：tasks 可创建的作业种类；robots 当前工单可选派的具体机号；oilfield_choices 本单可选油气田；
oilfield_catalogue 全部登记油气田；tools 本单可选配工具；cables 管缆种类；field_help 字段的含义或填写说明；
missing_fields 尚缺哪些资料；device_payloads 指定设备的固有或扩展载荷；device_knowledge 指定设备简介。
涉及实际创建、选定或修改值、推迟填写、执行、条件假设、状态、故障、能力对比、设备某个具体参数、
已选或目前携带的清单（区别于可额外选配的工具）、知识原理、混合多个请求，或上述证据均不足时选 other，交给原业务流程。
用户询问系统能承接的工作或服务范围时用 tasks。没有对象、也没有上下文可引用时用 other。
依据最新用户输入定对象。对象明确时 reference=explicit；只有省略对象时才使用 current_prompt 或 current_menu。
设备知识与实际可派机号不同。field 仅在解释单一字段时填写工单键；device 仅填用户实际指向的设备。"""


def resolve(llm, message, context):
    generate = getattr(llm, "generate_json", None)
    if not callable(generate):
        return None
    references = ["explicit"]
    if context.get("menu"):
        references.append("current_menu")
    if context.get("prompt_fields"):
        references.append("current_prompt")
    schema = {**SCHEMA, "properties": {**SCHEMA["properties"],
                                      "reference": {"type": "string", "enum": references}}}
    try:
        result = generate([{"role": "system", "content": INSTRUCTION},
                           {"role": "user", "content": json.dumps({"worksheet": context, "utterance": message},
                                                                ensure_ascii=False)}],
                          temperature=0, max_tokens=125, role=ModelRole.ROUTER, json_schema=schema)
    except Exception as exc:
        logger.warning("Read source unavailable: %s", type(exc).__name__)
        return None
    if (not isinstance(result, dict) or result.get("target") not in TARGETS
            or result.get("reference") not in REFERENCES):
        return None
    if not all(result.get(k) is None or isinstance(result[k], str) for k in ("field", "device")):
        return None
    return result
