#!/usr/bin/env python3
"""
水下机器人设备知识库（v2.2）一键防呆自检脚本
用法：
    python3 scripts/validate_kb.py
每次修改 data/robot_knowledge_base.yaml 后请务必运行本脚本，看到“全部校验通过”后再提交。
"""
import sys
from pathlib import Path
import yaml

DEFAULT_YAML = Path(__file__).resolve().parent.parent / "data" / "robot_knowledge_base.yaml"

EXPECTED_HP_BLOCKS = {
    "operating_env",
    "physical_spec",
    "mobility_spec",
    "trenching_spec",
    "hull_spec",
    "lifting_spec",
    "endurance_spec",
}

EXPECTED_CATS = {
    "mechanical_arm",
    "end_effector",
    "visual_sensor",
    "acoustic_sensor",
    "navigation_sensor",
    "other_sensor",
    "operation_tool",
}


def fail(msg: str) -> None:
    print(f"\n[校验失败 ❌] {msg}\n", file=sys.stderr)
    sys.exit(1)


def check_no_na_string(obj, path="root"):
    if isinstance(obj, str) and obj.strip() == "不适用":
        fail(f"字段 {path} 中出现了禁止使用的中文字符串 '不适用'！请将不适用的可选扩展父块置为 null。")
    elif isinstance(obj, dict):
        for k, v in obj.items():
            check_no_na_string(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for idx, v in enumerate(obj):
            check_no_na_string(v, f"{path}[{idx}]")


def get_unit_active_payloads(vnode: dict, unode: dict) -> set:
    ps = vnode["payload_spec"]
    active = set()
    for cat in EXPECTED_CATS:
        active.update(ps["inherent"][cat])
    active.update(unode["mounted_addons"])
    for slot_id, scfg in ps["replaceable_slots"].items():
        chosen = unode["active_slot_overrides"].get(slot_id, scfg["default"])
        if chosen is not None:
            active.add(chosen)
    return active


def main():
    yaml_path = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_YAML
    if not yaml_path.exists():
        fail(f"找不到 YAML 文件：{yaml_path}")

    try:
        data = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        fail(f"YAML 缩进或语法错误（请检查是否误用了 Tab 键或列表项 '-' 未对齐）：\n{exc}")

    if data.get("schema_version") != "2.2":
        fail(f"schema_version 应为 '2.2'，当前为：{data.get('schema_version')!r}")

    check_no_na_string(data)

    classes = data.get("robot_classes", {})
    families = data.get("robot_families", {})
    variants = data.get("model_variants", {})
    units = data.get("fleet_units", {})

    for tier_name, tier_obj in [
        ("robot_classes", classes),
        ("robot_families", families),
        ("model_variants", variants),
        ("fleet_units", units),
    ]:
        if not isinstance(tier_obj, dict) or not tier_obj:
            fail(f"顶层 {tier_name} 必须是非空字典（Map）结构！")
        for k, node in tier_obj.items():
            if not isinstance(node.get("full_name"), str) or not node["full_name"].strip():
                fail(f"{tier_name}.{k} 缺少标准中文名 full_name！")
            if not isinstance(node.get("aliases"), list):
                fail(f"{tier_name}.{k}.aliases 必须是列表（空列表请写 []，不要写 null）！")

    # 1. 检查跨层规范主键重名
    seen_keys = {}
    for tier_name, tier_obj in [
        ("robot_classes", classes),
        ("robot_families", families),
        ("model_variants", variants),
        ("fleet_units", units),
    ]:
        for k in tier_obj:
            if k in seen_keys:
                fail(f"规范主键重名冲突：'{k}' 同时出现在 {seen_keys[k]} 和 {tier_name} 中！")
            seen_keys[k] = tier_name

    # 2. 检查 Family 外键与主次能力结构
    for fk, fnode in families.items():
        cid = fnode.get("class_id")
        if cid not in classes:
            fail(f"robot_families.{fk}.class_id='{cid}' 在 robot_classes 中不存在！")
        caps = fnode.get("capabilities", {})
        if set(caps.keys()) != {"primary", "compatible"}:
            fail(f"robot_families.{fk}.capabilities 必须包含 primary 和 compatible 两个列表！")
        if not isinstance(caps["primary"], list) or not caps["primary"]:
            fail(f"robot_families.{fk}.capabilities.primary 至少需要声明 1 项主业能力！")

    # 3. 检查 Variant 参数块、载荷三态互斥与全局单一分类归口
    global_payload_cat = {}
    variant_addons = {}

    for vk, vnode in variants.items():
        fid = vnode.get("family_id")
        if fid not in families:
            fail(f"model_variants.{vk}.family_id='{fid}' 在 robot_families 中不存在！")

        hp = vnode.get("hard_params", {})
        if set(hp.keys()) != EXPECTED_HP_BLOCKS:
            diff = set(hp.keys()) ^ EXPECTED_HP_BLOCKS
            fail(f"model_variants.{vk}.hard_params 子块不完整或拼写有误，差异字段：{diff}")

        ps = vnode.get("payload_spec", {})
        if set(ps.keys()) != {
            "max_payload_weight_kg",
            "inherent",
            "addons",
            "replaceable_slots",
            "co_mount_dependencies",
        }:
            fail(f"model_variants.{vk}.payload_spec 字段缺失或多余！")

        inh, add, slots, deps = ps["inherent"], ps["addons"], ps["replaceable_slots"], ps["co_mount_dependencies"]
        for sub_name, sub_dict in [("inherent", inh), ("addons", add)]:
            if set(sub_dict.keys()) != EXPECTED_CATS:
                fail(f"{vk}.payload_spec.{sub_name} 必须严格包含 7 大全小写载荷分类！")
            for cat, items in sub_dict.items():
                if not isinstance(items, list):
                    fail(f"{vk}.payload_spec.{sub_name}.{cat} 必须是列表（无设备请写 []，禁止写 null）！")

        inh_set, add_set, def_set, alt_set = set(), set(), set(), set()

        def register_item(item, cat, where):
            if item in global_payload_cat and global_payload_cat[item][0] != cat:
                prev_cat, prev_where = global_payload_cat[item]
                fail(
                    f"载荷跨类冲突：'{item}' 在 {prev_where} 中归为 '{prev_cat}'，"
                    f"却在 {where} 中归为 '{cat}'！同一设备全库只能归属唯一功能分类。"
                )
            global_payload_cat[item] = (cat, where)

        for cat in EXPECTED_CATS:
            for x in inh[cat]:
                inh_set.add(x)
                register_item(x, cat, f"{vk}.inherent")
            for x in add[cat]:
                add_set.add(x)
                register_item(x, cat, f"{vk}.addons")

        for slot_id, scfg in slots.items():
            cat = scfg.get("category")
            if cat not in EXPECTED_CATS:
                fail(f"{vk}.replaceable_slots.{slot_id}.category='{cat}' 不是合法的 7 大分类！")
            d_item = scfg.get("default")
            if not isinstance(d_item, str) or not d_item.strip():
                fail(f"{vk}.replaceable_slots.{slot_id}.default 必须是非空默认装备名！")
            def_set.add(d_item)
            register_item(d_item, cat, f"{vk}.{slot_id}.default")
            for a_item in scfg.get("alternatives", []):
                if a_item == d_item:
                    fail(f"{vk}.replaceable_slots.{slot_id} 的 alternatives 中不能重复包含 default 件 '{d_item}'！")
                alt_set.add(a_item)
                register_item(a_item, cat, f"{vk}.{slot_id}.alternatives")

        if inh_set & add_set:
            fail(f"{vk} 中同一设备同时出现在 inherent 和 addons 中：{inh_set & add_set}")
        if (inh_set | add_set) & (def_set | alt_set):
            fail(f"{vk} 中固有/加装设备与替换工位设备重复：{(inh_set | add_set) & (def_set | alt_set)}")

        all_possible = inh_set | add_set | def_set | alt_set
        for dep_src, reqs in deps.items():
            if dep_src not in all_possible:
                fail(f"{vk}.co_mount_dependencies 中的 '{dep_src}' 不在该规格支持的载荷内！")
            for req in reqs:
                if req not in all_possible:
                    fail(f"{vk}.co_mount_dependencies 中 '{dep_src}' 依赖的 '{req}' 在该规格上不存在！")

        variant_addons[vk] = add_set

    # 4. 检查单机层配载合法性与耦合依赖闭合
    for uk, unode in units.items():
        vk = unode.get("variant_id")
        if vk not in variants:
            fail(f"fleet_units.{uk}.variant_id='{vk}' 在 model_variants 中不存在！")
        vnode = variants[vk]
        v_slots = vnode["payload_spec"]["replaceable_slots"]
        v_deps = vnode["payload_spec"]["co_mount_dependencies"]

        for item in unode.get("mounted_addons", []):
            if item not in variant_addons[vk]:
                fail(f"单机 {uk} 实装的加装件 '{item}' 不属于其父规格 {vk} 的 addons 选配池！")

        for slot_id, val in unode.get("active_slot_overrides", {}).items():
            if slot_id not in v_slots:
                fail(f"单机 {uk} 覆盖了父规格不存在的工位 '{slot_id}'！")
            scfg = v_slots[slot_id]
            if val is None and not scfg["removable"]:
                fail(f"单机 {uk} 将不可拆空的工位 '{slot_id}' 设为了 null！")
            elif val is not None and val not in scfg["alternatives"]:
                fail(f"单机 {uk} 工位 '{slot_id}' 的替换值 '{val}' 不在父规格 alternatives 列表中！")

        active_payloads = get_unit_active_payloads(vnode, unode)
        for item in active_payloads:
            for req in v_deps.get(item, []):
                if req not in active_payloads:
                    fail(f"单机 {uk} 当前启用了 '{item}'，但缺少其硬性耦合依赖装备 '{req}'！")

    # 5. 检查四层全局口语别名冲突
    seen_aliases = {}
    for tier_name, tier_obj in [
        ("robot_classes", classes),
        ("robot_families", families),
        ("model_variants", variants),
        ("fleet_units", units),
    ]:
        for k, node in tier_obj.items():
            for alias in node["aliases"]:
                if alias in seen_aliases:
                    fail(f"口语别名冲突：'{alias}' 同时指向了 {seen_aliases[alias]} 和 {(tier_name, k)}！")
                seen_aliases[alias] = (tier_name, k)

    print(
        f"✅ 全部校验通过！共核验 {len(classes)} 个大类、{len(families)} 个机器人族、"
        f"{len(variants)} 个型号规格、{len(units)} 台实体单机、{len(global_payload_cat)} 项唯一归口载荷、"
        f"{len(seen_aliases)} 个全局唯一口语别名。"
    )


if __name__ == "__main__":
    main()
