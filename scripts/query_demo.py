#!/usr/bin/env python3
"""
水下机器人知识库（v2.2）检索、旧协议转译、四层载荷分类、口语路由与单机配载合成参考实现
运行方式：
    python3 scripts/query_demo.py
"""
from pathlib import Path
import yaml

YAML_PATH = Path(__file__).resolve().parent.parent / "data" / "robot_knowledge_base.yaml"


def normalize_text(s: str) -> str:
    s = s.strip().upper().replace(" ", "").replace("-", "")
    for cn, num in [("一号机", "001"), ("1号机", "001"), ("二号机", "002"), ("2号机", "002")]:
        s = s.replace(cn, num)
    return s


class RobotKnowledgeBase:
    def __init__(self, path: Path = YAML_PATH):
        self.raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        self.classes = self.raw["robot_classes"]
        self.families = self.raw["robot_families"]
        self.variants = self.raw["model_variants"]
        self.units = self.raw["fleet_units"]
        self.redirects = self.raw.get("legacy_redirects", {})
        self.payload_taxonomy = self.raw.get("payload_taxonomy", {})

        # 构建归一化口语别名索引（机器人 4 层）
        self.alias_index = {}
        for tier, tmap in [
            ("class", self.classes),
            ("family", self.families),
            ("variant", self.variants),
            ("unit", self.units),
        ]:
            for key, node in tmap.items():
                self.alias_index[normalize_text(key)] = (tier, key)
                self.alias_index[normalize_text(node["full_name"])] = (tier, key)
                for a in node["aliases"]:
                    self.alias_index[normalize_text(a)] = (tier, key)

        # 注入旧版 Key 兼容转译
        for tier_plural, tier_singular in [("families", "family"), ("variants", "variant"), ("units", "unit")]:
            for old_k, new_k in self.redirects.get("key_aliases", {}).get(tier_plural, {}).items():
                self.alias_index[normalize_text(old_k)] = (tier_singular, new_k)

        # 构建载荷规范名与别名索引（涵盖 L1 任务载荷 + L0 平台条目）
        self.payload_alias_index = {}
        for pname, pentry in self.payload_taxonomy.items():
            self.payload_alias_index[normalize_text(pname)] = pname
            for a in pentry.get("aliases") or []:
                self.payload_alias_index[normalize_text(a)] = pname
        for old_p, new_p in (self.redirects.get("payload_name_aliases") or {}).items():
            self.payload_alias_index[normalize_text(old_p)] = new_p

    def resolve_query(self, text: str):
        return self.alias_index.get(normalize_text(text))

    def resolve_payload_name(self, text: str) -> str:
        return self.payload_alias_index.get(normalize_text(text), text)

    def get_payload_taxonomy_entry(self, name: str) -> dict | None:
        canonical = self.resolve_payload_name(name)
        entry = self.payload_taxonomy.get(canonical)
        if entry is None:
            return None
        return {"name": canonical, **entry}

    def is_mission_payload(self, name: str) -> bool:
        entry = self.get_payload_taxonomy_entry(name)
        return bool(entry and entry.get("is_mission_payload", False))

    def get_unit_online_payloads(self, unit_id: str) -> set:
        unit = self.units[unit_id]
        variant = self.variants[unit["variant_id"]]
        ps = variant["payload_spec"]
        online = set()
        for items in ps["inherent"].values():
            online.update(items)
        online.update(unit["mounted_addons"])
        for slot_id, scfg in ps["replaceable_slots"].items():
            active_item = unit["active_slot_overrides"].get(slot_id, scfg["default"])
            if active_item is not None:
                online.add(active_item)
        return online

    def match_task(
        self,
        allowed_robot_classes: list[str],
        required_capabilities: list[str],
        depth_m: float,
        required_payloads: list[str] | None = None,
        min_burial_depth_m: float | None = None,
    ) -> list[dict]:
        required_payloads = required_payloads or []
        # 1. 自动兼容旧版大类查询（如 cable_burial_robot）
        exp_classes = set()
        exp_caps = set(required_capabilities)
        cls_exp_map = self.redirects.get("class_query_expansions", {})
        for c in allowed_robot_classes:
            if c in cls_exp_map:
                exp_classes.update(cls_exp_map[c]["allowed_robot_classes"])
                exp_caps.update(cls_exp_map[c]["required_capabilities"])
            else:
                exp_classes.add(c)

        # 载荷旧名称转译与 L0 非任务载荷拦截
        req_p = []
        rejected_l0 = []
        for p in required_payloads:
            canonical = self.resolve_payload_name(p)
            entry = self.payload_taxonomy.get(canonical)
            if entry is not None and not entry.get("is_mission_payload", True):
                rejected_l0.append(canonical)
                continue
            req_p.append(canonical)

        if rejected_l0:
            return []

        results = []
        for vk, vnode in self.variants.items():
            fnode = self.families[vnode["family_id"]]
            if fnode["class_id"] not in exp_classes:
                continue

            caps = vnode["capabilities_override"] or fnode["capabilities"]
            primary_set = set(caps["primary"])
            all_caps = primary_set | set(caps["compatible"])
            if not exp_caps.issubset(all_caps):
                continue
            tier_rank = 1 if exp_caps.issubset(primary_set) else 2  # 1=主业首选, 2=向下兼容兜底

            # 2. 强类型硬参数三态校验
            hp = vnode["hard_params"]
            max_d = hp["operating_env"]["max_depth_m"]
            if max_d is not None and max_d < depth_m:
                continue

            unverified = []
            if max_d is None:
                unverified.append("max_depth_m")

            if min_burial_depth_m is not None:
                t_spec = hp["trenching_spec"]
                if t_spec is None:
                    continue  # 父块为 null -> 物理上不具备埋缆能力，硬性淘汰
                b_d = t_spec["max_burial_depth_m"]
                if b_d is not None and b_d < min_burial_depth_m:
                    continue
                if b_d is None:
                    unverified.append("max_burial_depth_m")

            # 3. 校验载荷（区分当前即刻在线 vs 甲板加装/工具篮持握 vs 工位拆旧换新）
            ps = vnode["payload_spec"]
            inh_set = {x for items in ps["inherent"].values() for x in items}
            add_set = {x for items in ps["addons"].values() for x in items}
            slots = ps["replaceable_slots"]

            # 展开耦合依赖（例如选了 TSS 自动补入高度计校验；选了飞线工具自动补入阀门扭矩工具）
            expanded_req_p = list(req_p)
            for p in list(expanded_req_p):
                for dep in ps["co_mount_dependencies"].get(p, []):
                    if dep not in expanded_req_p:
                        expanded_req_p.append(dep)

            possible = True
            deck_addons_needed = []
            deck_swaps_needed = {}
            t_handle_tools_held = []
            recommended_companions = []
            used_slots = {}

            for p in expanded_req_p:
                t_meta = self.payload_taxonomy.get(p) or {}
                if p in inh_set:
                    continue
                if p in add_set:
                    deck_addons_needed.append(p)
                    if t_meta.get("deployment_method") == "manipulator_t_handle":
                        t_handle_tools_held.append(p)
                    for comp in t_meta.get("recommended_companion_tools") or []:
                        cname = comp["name"] if isinstance(comp, dict) else comp
                        if cname not in expanded_req_p and (cname in inh_set or cname in add_set) and cname not in recommended_companions:
                            recommended_companions.append(cname)
                    continue
                matched_slot = None
                for slot_id, scfg in slots.items():
                    if p == scfg["default"] or p in scfg["alternatives"]:
                        if slot_id in used_slots and used_slots[slot_id] != p:
                            possible = False  # 同一互斥工位同时要求两件互斥工具！
                        used_slots[slot_id] = p
                        if p != scfg["default"]:
                            deck_swaps_needed[slot_id] = f"拆下【{scfg['default']}】-> 换上【{p}】"
                        matched_slot = slot_id
                        break
                if not matched_slot or not possible:
                    possible = False
                    break

            if not possible:
                continue

            results.append(
                {
                    "variant_id": vk,
                    "full_name": vnode["full_name"],
                    "match_tier": "一档（主业首选）" if tier_rank == 1 else "二档（向下兼容兜底）",
                    "tier_rank": tier_rank,
                    "weight_kg": hp["physical_spec"]["weight_in_air_kg"] or 999999,
                    "deck_addons_needed": deck_addons_needed,
                    "deck_swaps_needed": deck_swaps_needed,
                    "t_handle_tools_held_by_gripper": t_handle_tools_held,
                    "recommended_companion_tools": recommended_companions,
                    "unverified_fields": unverified,
                }
            )

        # 按“主业优先 -> 轻量经济优先”自动排序
        results.sort(key=lambda r: (r["tier_rank"], r["weight_kg"]))
        return results


if __name__ == "__main__":
    kb = RobotKnowledgeBase()

    print("=== 演示 1：自然语言口语与旧版编号反查 ===")
    for phrase in ["金牛座一号机", "AUV-324cc-001", "crawler_heavy_seabed_robot", "天鹰座 150马力"]:
        print(f"  输入 '{phrase}' -> 命中 {kb.resolve_query(phrase)}")

    print("\n=== 演示 2：旧协议兼容查询（传旧大类 cable_burial_robot + 软岩机械切割开沟 2.5m） ===")
    res2 = kb.match_task(
        allowed_robot_classes=["cable_burial_robot"],
        required_capabilities=["cable_burial"],
        depth_m=400,
        required_payloads=["机械切割开沟模块", "TSS管缆跟踪系统"],
        min_burial_depth_m=2.5,
    )
    for r in res2:
        print(f"  推荐：{r['full_name']} | {r['match_tier']} | 加装：{r['deck_addons_needed']} | 换装：{r['deck_swaps_needed']}")

    print("\n=== 演示 3：400m 浅水巡检 vs 2000m 深水巡检自动分级兜底 ===")
    print("  [400m 浅水巡检] ->", [r["full_name"] + "(" + r["match_tier"] + ")" for r in kb.match_task(["observation_rov", "work_class_rov"], ["inspection"], depth_m=400)])
    print("  [2000m 深水巡检] ->", [r["full_name"] + "(" + r["match_tier"] + ")" for r in kb.match_task(["observation_rov", "work_class_rov"], ["inspection"], depth_m=2000)])

    print("\n=== 演示 4：水下焊缝先清洗除垢 + 后电磁裂纹探伤 + 重型液压飞线对接同潜次配载 ===")
    res4 = kb.match_task(
        allowed_robot_classes=["work_class_rov"],
        required_capabilities=["heavy_intervention"],
        depth_m=1500,
        required_payloads=["旋转清洗刷", "电磁检测传感器", "液压飞线插拔工具"],
    )
    for r in res4:
        print(
            f"  推荐：{r['full_name']} | 自动补齐耦合依赖后的甲板加装单：{r['deck_addons_needed']} | "
            f"夹爪持握 T 柄工装：{r['t_handle_tools_held_by_gripper']} | 推荐伴随工装：{r['recommended_companion_tools']}"
        )

    print("\n=== 演示 5：四层海工分类、旧名转译、L0 拦截与 NORSOK U-102 伴随工装 ===")
    for p in ["USBL定位系统", "声学应答器", "六维力/力矩传感器", "水下定位信标", "ROV液压热插拔接头", "履带模块", "LED水下照明灯"]:
        entry = kb.get_payload_taxonomy_entry(p)
        print(
            f"  '{p}' -> 规范名='{entry['name']}' | level={entry['hierarchy_level']} | "
            f"mission={entry['is_mission_payload']} | domain={entry['domain']} | "
            f"sub={entry['sub_category']} | deploy={entry['deployment_method']}"
        )
