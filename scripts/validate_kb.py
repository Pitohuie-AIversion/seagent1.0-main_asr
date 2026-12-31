#!/usr/bin/env python3
"""
水下机器人设备知识库（v2.2）三方一致性与海工四层分类防呆自检脚本
用法：
    python3 scripts/validate_kb.py
每次修改 data/robot_knowledge_base.yaml、config/robot_fleet.yaml 或 config/assets.yaml
后请务必运行本脚本，看到“全部校验通过”后再提交。
"""
import sys
from pathlib import Path
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_YAML = REPO_ROOT / "data" / "robot_knowledge_base.yaml"
DEFAULT_ASSETS = REPO_ROOT / "config" / "assets.yaml"
DEFAULT_FLEET = REPO_ROOT / "config" / "robot_fleet.yaml"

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

VALID_HIERARCHY_LEVELS = {
    "L0_platform_mobility",
    "L0_platform_utility",
    "L1_payload",
}

VALID_DOMAINS = {
    "navigation_and_recovery",
    "acoustic_sensor",
    "visual_sensor",
    "manipulation_and_wrist",
    "intervention_and_end_effector",
    "ndt_and_geotechnical",
    "oceanographic_and_sampling",
    "trenching_and_burial_skids",
    "platform_mobility",
    "platform_utility",
}

VALID_DEPLOYMENT_METHODS = {
    "inherent_fixed",
    "replaceable_slot",
    "manipulator_t_handle",
    "skid_addon",
    "auxiliary_port",
    "platform_mobility",
    "platform_utility",
}

VALID_MOUNT_MODES = {
    "inherent_baseline",
    "addon",
    "slot_replacement",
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


def collect_variant_payloads(ps: dict) -> tuple[set[str], dict[str, str]]:
    names: set[str] = set()
    cats: dict[str, str] = {}
    for bucket in ("inherent", "addons"):
        for cat, items in (ps.get(bucket) or {}).items():
            for x in items or []:
                names.add(x)
                cats[x] = cat
    for scfg in (ps.get("replaceable_slots") or {}).values():
        cat = scfg["category"]
        names.add(scfg["default"])
        cats[scfg["default"]] = cat
        for alt in scfg.get("alternatives") or []:
            names.add(alt)
            cats[alt] = cat
    return names, cats


def validate_taxonomy_entry(name: str, entry: dict, source_label: str) -> None:
    req_str_fields = (
        "hierarchy_level",
        "category",
        "domain",
        "sub_category",
        "parent_subsystem",
        "deployment_method",
        "mount_mode",
        "standards_ref",
    )
    for field in req_str_fields:
        val = entry.get(field)
        if not isinstance(val, str) or not val.strip():
            fail(f"{source_label}['{name}'] 缺少非空字段 '{field}'！")

    if not isinstance(entry.get("is_mission_payload"), bool):
        fail(f"{source_label}['{name}'].is_mission_payload 必须是布尔值！")

    hl = entry["hierarchy_level"]
    if hl not in VALID_HIERARCHY_LEVELS:
        fail(f"{source_label}['{name}'].hierarchy_level='{hl}' 不在合法集合 {VALID_HIERARCHY_LEVELS} 内！")

    is_mp = entry["is_mission_payload"]
    if hl == "L1_payload" and not is_mp:
        fail(f"{source_label}['{name}'] 为 L1_payload 但 is_mission_payload=False！")
    if hl.startswith("L0_") and is_mp:
        fail(f"{source_label}['{name}'] 为 {hl} 却错误标记 is_mission_payload=True！")

    if is_mp and entry["category"] not in EXPECTED_CATS:
        fail(f"{source_label}['{name}'] 为任务载荷但 category='{entry['category']}' 不在 7 大标准分类内！")

    if entry["domain"] not in VALID_DOMAINS:
        fail(f"{source_label}['{name}'].domain='{entry['domain']}' 非法！")

    dm = entry["deployment_method"]
    if dm not in VALID_DEPLOYMENT_METHODS:
        fail(f"{source_label}['{name}'].deployment_method='{dm}' 非法！")

    mm = entry["mount_mode"]
    if mm not in VALID_MOUNT_MODES:
        fail(f"{source_label}['{name}'].mount_mode='{mm}' 非法！")

    # ISO 13628-8 / API 17H: T-handle tools MUST be addon (held by inherent wrist gripper), NEVER slot_replacement
    if dm == "manipulator_t_handle":
        if mm == "slot_replacement":
            fail(
                f"ISO 13628-8 违例：{source_label}['{name}'] 为 manipulator_t_handle 持握工装，"
                f"禁止设为 mount_mode='slot_replacement'（应为 addon 且不拆换腕部夹爪）！"
            )
        if entry.get("slot_id") is not None:
            fail(f"{source_label}['{name}'] 为 manipulator_t_handle 却声明了 slot_id={entry.get('slot_id')!r}！")
        if not entry.get("requires_arm") or not entry.get("requires_gripper"):
            fail(f"{source_label}['{name}'] 为 manipulator_t_handle 须同时声明 requires_arm=True 与 requires_gripper=True！")

    if name == "机械臂末端夹爪 / 夹具":
        if mm != "inherent_baseline" or dm != "inherent_fixed" or entry.get("slot_id") is not None:
            fail(f"{source_label}['{name}'] 必须为 inherent_baseline / inherent_fixed / slot_id=null！")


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
    taxonomy = data.get("payload_taxonomy", {})
    redirects = data.get("legacy_redirects", {})

    if not isinstance(taxonomy, dict) or not taxonomy:
        fail("data/robot_knowledge_base.yaml 缺少非空顶层字段 payload_taxonomy！")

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

    # 3. 校验 payload_taxonomy 完整性与别名全局唯一性
    tax_l1_names: set[str] = set()
    tax_l0_names: set[str] = set()
    seen_payload_aliases: dict[str, str] = {}
    all_tax_names = set(taxonomy.keys())

    for pname, entry in taxonomy.items():
        if not isinstance(entry, dict):
            fail(f"payload_taxonomy['{pname}'] 必须是字典！")
        validate_taxonomy_entry(pname, entry, "kb.payload_taxonomy")
        if entry["is_mission_payload"]:
            tax_l1_names.add(pname)
        else:
            tax_l0_names.add(pname)
        aliases = entry.get("aliases")
        if not isinstance(aliases, list):
            fail(f"payload_taxonomy['{pname}'].aliases 必须是列表！")
        for alias in aliases:
            if alias in all_tax_names:
                fail(f"载荷别名冲突：规范名 '{alias}' 不得出现在 '{pname}' 的 aliases 中！")
            if alias in seen_payload_aliases:
                fail(f"载荷别名重复：'{alias}' 同时指向 '{seen_payload_aliases[alias]}' 和 '{pname}'！")
            seen_payload_aliases[alias] = pname

    for old_p, target_p in (redirects.get("payload_name_aliases") or {}).items():
        if target_p not in tax_l1_names:
            fail(f"legacy_redirects.payload_name_aliases['{old_p}'] 指向的 '{target_p}' 不是合法 L1 规范任务载荷！")

    # 4. 检查 Variant 参数块、载荷三态互斥、L0 隔离与全局单一分类归口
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
            if item in tax_l0_names:
                fail(f"L0 隔离违例：非任务载荷 '{item}' 不得出现在 {where} 中！")
            if item not in tax_l1_names:
                fail(f"未登记载荷：'{item}' 出现在 {where} 中，但在 payload_taxonomy 中不存在或不是 L1 任务载荷！")
            if taxonomy[item]["category"] != cat:
                fail(
                    f"分类不一致：'{item}' 在 payload_taxonomy 中归为 '{taxonomy[item]['category']}'，"
                    f"却在 {where} 中归为 '{cat}'！"
                )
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

    if set(global_payload_cat.keys()) != tax_l1_names:
        missing = tax_l1_names - set(global_payload_cat.keys())
        extra = set(global_payload_cat.keys()) - tax_l1_names
        fail(f"payload_taxonomy L1 载荷与 model_variants 并集不一致！缺失={missing}, 多余={extra}")

    # 5. 检查单机层配载合法性与耦合依赖闭合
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

    # 6. 检查四层全局口语别名冲突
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

    # 7. 三方一致性校验（assets.yaml ↔ robot_fleet.yaml ↔ data/robot_knowledge_base.yaml）
    tri_summary = ""
    if yaml_path.resolve() == DEFAULT_YAML.resolve() and DEFAULT_ASSETS.exists() and DEFAULT_FLEET.exists():
        assets = yaml.safe_load(DEFAULT_ASSETS.read_text(encoding="utf-8"))
        fleet = yaml.safe_load(DEFAULT_FLEET.read_text(encoding="utf-8"))

        # 7a. assets.yaml payload_catalog 校验
        catalog = assets.get("payload_catalog") or {}
        assets_by_name: dict[str, dict] = {}
        assets_l1: set[str] = set()
        assets_l0: set[str] = set()
        seen_asset_aliases: dict[str, str] = {}

        for cid, item in catalog.items():
            nm = item.get("name")
            if not isinstance(nm, str) or not nm.strip():
                fail(f"assets.yaml payload_catalog.{cid} 缺少 name！")
            if nm in assets_by_name:
                fail(f"assets.yaml payload_catalog 存在重复规范名 '{nm}'！")
            assets_by_name[nm] = item
            if not isinstance(item.get("weight_in_air_kg"), (int, float)):
                fail(f"assets.yaml payload_catalog.{cid} 缺少数值型 weight_in_air_kg！")
            if not isinstance(item.get("weight_in_water_kg"), (int, float)):
                fail(f"assets.yaml payload_catalog.{cid} 缺少数值型 weight_in_water_kg！")
            ep = item.get("engineering_profile") or {}
            prereq = ep.get("prerequisites") or {}
            flat_ep = dict(ep)
            flat_ep["requires_arm"] = bool(prereq.get("requires_arm", False))
            flat_ep["requires_gripper"] = bool(prereq.get("requires_gripper", False))
            validate_taxonomy_entry(nm, flat_ep, f"assets.payload_catalog.{cid}")
            if ep["is_mission_payload"]:
                assets_l1.add(nm)
            else:
                assets_l0.add(nm)

        for cid, item in catalog.items():
            nm = item["name"]
            for alias in item.get("aliases") or []:
                if alias in assets_by_name:
                    fail(f"assets.yaml 别名冲突：规范名 '{alias}' 不得出现在 {cid}({nm}) 的 aliases 中！")
                if alias in seen_asset_aliases:
                    fail(f"assets.yaml 别名重复：'{alias}' 同时出现在 {seen_asset_aliases[alias]} 和 {cid}！")
                seen_asset_aliases[alias] = cid

        if assets_l1 != tax_l1_names:
            fail(f"三方不一致：assets.yaml L1 载荷与 kb2 payload_taxonomy 不一致！diff={assets_l1 ^ tax_l1_names}")
        if assets_l0 != tax_l0_names:
            fail(f"三方不一致：assets.yaml L0 条目与 kb2 payload_taxonomy 不一致！diff={assets_l0 ^ tax_l0_names}")

        # 核对每个条目在 assets.yaml 与 kb2 payload_taxonomy 的核心海工字段 100% 一致
        for nm, tentry in taxonomy.items():
            a_ep = assets_by_name[nm]["engineering_profile"]
            for f in (
                "hierarchy_level",
                "is_mission_payload",
                "category",
                "domain",
                "sub_category",
                "parent_subsystem",
                "deployment_method",
                "mount_mode",
                "slot_id",
                "standards_ref",
            ):
                if a_ep.get(f) != tentry.get(f):
                    fail(f"字段不一致：'{nm}' 的 '{f}' 在 assets.yaml 为 {a_ep.get(f)!r}，在 kb2 为 {tentry.get(f)!r}！")

        # assets.yaml payload_options.*.common 不得包含 L0 或未登记载荷
        for tkey, opt in (assets.get("payload_options") or {}).items():
            common = opt.get("common") or []
            if len(common) != len(set(common)):
                fail(f"assets.yaml payload_options.{tkey}.common 存在重复项！")
            for nm in common:
                if nm in assets_l0:
                    fail(f"L0 隔离违例：assets.yaml payload_options.{tkey}.common 不得包含 L0 条目 '{nm}'！")
                if nm not in assets_l1:
                    fail(f"assets.yaml payload_options.{tkey}.common 包含未知载荷 '{nm}'！")

        # 7b. robot_fleet.yaml 三方一致性校验
        ct2 = fleet.get("conformation_tree_v2") or {}
        if ct2.get("legacy_redirects") != redirects:
            fail("三方不一致：robot_fleet.yaml conformation_tree_v2.legacy_redirects 与 kb2 不一致！")
        if ct2.get("payload_taxonomy_v2") != taxonomy:
            fail("三方不一致：robot_fleet.yaml conformation_tree_v2.payload_taxonomy_v2 与 kb2 payload_taxonomy 不一致！")

        fleet_v2_names: set[str] = set()
        for fvk, fvn in (fleet.get("model_variants") or {}).items():
            v2_vk = fvn.get("v2_variant_id")
            if v2_vk not in variants:
                fail(f"robot_fleet.yaml model_variants.{fvk}.v2_variant_id='{v2_vk}' 在 kb2 中不存在！")
            if fvn.get("payload_spec_v2") != variants[v2_vk]["payload_spec"]:
                fail(f"三方不一致：robot_fleet.yaml {fvk}.payload_spec_v2 与 kb2 {v2_vk}.payload_spec 不一致！")
            check_no_na_string(fvn.get("hard_params_v2"), f"fleet.{fvk}.hard_params_v2")
            v2_p, _ = collect_variant_payloads(fvn["payload_spec_v2"])
            fleet_v2_names.update(v2_p)

            hp = fvn.get("hard_params") or {}
            onb = {x for items in (hp.get("onboard_payloads") or {}).values() for x in (items or [])}
            sup = {x for items in (hp.get("supported_payloads") or {}).values() for x in (items or [])}
            if onb & sup:
                fail(f"robot_fleet.yaml {fvk} v1 onboard_payloads 与 supported_payloads 存在重叠：{onb & sup}")
            if sup & assets_l0:
                fail(f"L0 隔离违例：robot_fleet.yaml {fvk} v1 supported_payloads 包含 L0 非任务载荷：{sup & assets_l0}")
            for nm in onb | sup:
                if nm not in assets_by_name:
                    fail(f"robot_fleet.yaml {fvk} v1 引用了 assets.yaml 中不存在的条目 '{nm}'！")

        if fleet_v2_names != assets_l1:
            fail(f"三方不一致：robot_fleet.yaml payload_spec_v2 并集与 assets.yaml L1 不一致！diff={fleet_v2_names ^ assets_l1}")

        tri_summary = (
            f"；三方一致性（assets={len(assets_l1)} L1 + {len(assets_l0)} L0 / "
            f"fleet_v2={len(fleet_v2_names)} / kb2={len(global_payload_cat)}，"
            f"{len(seen_payload_aliases)} 个唯一载荷别名）校验通过"
        )

    print(
        f"✅ 全部校验通过！共核验 {len(classes)} 个大类、{len(families)} 个机器人族、"
        f"{len(variants)} 个型号规格、{len(units)} 台实体单机、{len(global_payload_cat)} 项唯一归口任务载荷"
        f"（另登记 {len(tax_l0_names)} 项 L0 平台机动/基础设施条目）、"
        f"{len(seen_aliases)} 个全局唯一机器人别名{tri_summary}。"
    )


if __name__ == "__main__":
    main()
