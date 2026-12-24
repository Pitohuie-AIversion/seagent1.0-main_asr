"""Exact, read-only lookups across the project tool and cable registries."""
import re


def _key(value):
    return re.sub(r"\s+", "", value).casefold()


def asset_records(kb, term, *, tools_only=False):
    """Do not infer a device choice from a similar name or a partial match."""
    if not term:
        return {}
    key = _key(term)
    exact, aliases = {}, {}
    assets = getattr(kb, "assets", None) or {}
    groups = [(assets.get("payload_catalog", {}).values(), "name")]
    if not tools_only:
        groups.append((assets.get("cable_types", []), "label"))
    for entries, field in groups:
        for item in entries:
            if not isinstance(item, dict) or not item.get(field):
                continue
            name = item[field]
            if _key(name) == key:
                exact[name] = item
            elif any(_key(alias) == key for alias in item.get("aliases") or []):
                aliases[name] = item
    return exact or aliases


def asset_facts(kb, term):
    records = asset_records(kb, term)
    if not records:
        return "目录中未找到对应的工具或管缆资料。"
    if len(records) > 1:
        return f"“{term}”对应多个目录条目，请明确要查询的是" + "还是".join(records) + "。"
    (name, record), = records.items()
    if "purpose" in record:
        return f"「{name}」用于{record['purpose']}。"
    facts = f"【{name}】" + (record.get("description") or "目录未提供说明。")
    if record.get("capabilities"):
        facts += "主要能力：" + "、".join(record["capabilities"]) + "。"
    return facts


def carriage_facts(robots, tool, *, reverse=False):
    """A fleet configuration is evidence of capability, never of task admission."""
    matches = []
    for robot in robots:
        title = robot["full_name"]
        if unit := robot.get("selected_unit"):
            title += f"（{unit['unit_id']}）"
        if tool in robot.get("onboard_payloads", []):
            matches.append(f"{title}将{tool}列为固有载荷。")
        elif tool in robot.get("supported_payloads", []):
            matches.append(f"{title}可选配{tool}。")
        elif not reverse:
            matches.append(f"{title}的固有和选配载荷中均未列出{tool}。")
    if not matches:
        return f"设备目录未列出搭载{tool}的型号。"
    return "\n".join(matches)
