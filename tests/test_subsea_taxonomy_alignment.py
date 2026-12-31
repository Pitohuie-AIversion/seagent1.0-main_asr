"""End-to-end tests for bottom-to-top subsea payload engineering taxonomy alignment."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from src import payload_editor
from src.dialogue_manager import DialogueManager
from src.knowledge_retriever import KnowledgeBase
from src.output_builder import OutputBuilder
from src.slot_store import Slot
from src.ui_state_builder import build_frontend_ui_state

REPO_ROOT = Path(__file__).resolve().parents[1]
ASSETS_PATH = REPO_ROOT / "config" / "assets.yaml"
FLEET_PATH = REPO_ROOT / "config" / "robot_fleet.yaml"
KB2_PATH = REPO_ROOT / "data" / "robot_knowledge_base.yaml"

L0_ITEMS = {
    "履带模块": ("L0_platform_mobility", "platform_mobility"),
    "履带与滑橇组件": ("L0_platform_mobility", "platform_mobility"),
    "LED水下照明灯": ("L0_platform_utility", "platform_utility"),
    "埋深控制装置": ("L0_platform_utility", "platform_utility"),
}

CONVERGED_ALIASES = {
    "DVL多普勒测速仪": "DVL测速系统",
    "USBL定位系统": "USBL机载声学应答器",
    "USBL定位设备": "USBL机载声学应答器",
    "声学应答器": "LBL长基线声学应答器",
    "深度传感器": "深度计",
    "机械式声呐": "机械扫描声呐",
    "TSS管缆跟踪传感器": "TSS管缆跟踪系统",
    "夹爪": "机械臂末端夹爪 / 夹具",
    "清洗刷": "旋转清洗刷",
    "液压剪切器": "液压剪切 / 水下锯切工具",
    "采样器": "独立采样器",
    "高清水下摄像机": "单目水下成像系统",
    "海缆压埋装置": "压缆器",
}

T_HANDLE_TOOLS = {
    "阀门扭矩工具",
    "ROV液压热插拔接头",
    "旋转清洗刷",
    "液压剪切 / 水下锯切工具",
    "液压电缆剪切器",
    "机械臂相关采样工具",
    "液压飞线插拔工具",
    "电气飞线插拔工具",
}

REQUIRED_CANONICAL_ADDITIONS = {
    "ROV液压热插拔接头",
    "成像声呐",
    "泄漏检测传感器",
    "五功能重型抓持机械臂",
    "USBL机载声学应答器",
    "LBL长基线声学应答器",
    "光学测量模块",
}

TRUE_REPLACEABLE_SLOTS = {
    "primary_vision_bay",
    "starboard_dexterous_arm_mount",
    "single_arm_mount",
    "primary_trencher_bay",
    "flank_sonar_hull_section",
}


def _load_yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _collect_variant_v2_names(kb2: dict) -> set[str]:
    names: set[str] = set()
    for variant in kb2["model_variants"].values():
        ps = variant["payload_spec"]
        for bucket in ("inherent", "addons"):
            for items in (ps.get(bucket) or {}).values():
                if isinstance(items, list):
                    names.update(items)
        for slot in (ps.get("replaceable_slots") or {}).values():
            if isinstance(slot, dict):
                if slot.get("default"):
                    names.add(slot["default"])
                names.update(slot.get("alternatives") or [])
    return names


def _build_field(kb: KnowledgeBase, robot_name: str, task_key: str = "tree_valve_operation") -> dict:
    robot = kb.get_rov(robot_name)
    assert robot is not None
    hierarchy = kb.resolve_payload_hierarchy(robot_name)
    return {
        "key": "payload",
        "allowed_values": robot["supported_payloads"],
        "onboard_payloads": robot["onboard_payloads"],
        "onboard_payload_groups": robot["onboard_payload_groups"],
        "payload_groups": robot["payload_groups"],
        "payload_spec_v2": robot["payload_spec_v2"],
        "payload_metadata": hierarchy["payload_metadata"],
        "task_type_key": task_key,
    }


def test_three_way_yaml_parity_and_l0_isolation():
    assets = _load_yaml(ASSETS_PATH)
    fleet = _load_yaml(FLEET_PATH)
    kb2 = _load_yaml(KB2_PATH)

    cat = assets["payload_catalog"]
    tax_kb2 = kb2["payload_taxonomy"]
    tax_fl = fleet["conformation_tree_v2"]["payload_taxonomy_v2"]

    assert len(cat) == len(tax_kb2) == len(tax_fl) == 60
    assert set(tax_kb2.keys()) == set(tax_fl.keys())

    assets_by_name = {entry["name"]: (cid, entry) for cid, entry in cat.items()}
    assert len(assets_by_name) == 60
    assert set(assets_by_name.keys()) == set(tax_kb2.keys())

    # 56 L1 mission payloads + 4 L0 platform entries
    l1_names = {
        name for name, (_, entry) in assets_by_name.items()
        if entry["engineering_profile"]["is_mission_payload"] is True
    }
    l0_names = {
        name for name, (_, entry) in assets_by_name.items()
        if entry["engineering_profile"]["is_mission_payload"] is False
    }
    assert len(l1_names) == 56
    assert set(L0_ITEMS.keys()) == l0_names
    assert REQUIRED_CANONICAL_ADDITIONS <= l1_names

    # 3-way field parity for every payload entry
    shared_fields = (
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
    )
    all_aliases: dict[str, str] = {}
    for name, (cid, entry) in assets_by_name.items():
        ep = entry["engineering_profile"]
        t2 = tax_kb2[name]
        tf = tax_fl[name]
        assert t2 == tf, f"fleet vs kb2 taxonomy mismatch on {name}"
        assert t2["catalog_id"] == cid
        for field in shared_fields:
            assert ep.get(field) == t2.get(field), f"{name}.{field}: {ep.get(field)!r} != {t2.get(field)!r}"
        for field in ("domain", "sub_category", "parent_subsystem", "deployment_method", "standards_ref"):
            assert ep.get(field), f"{name} missing required taxonomy field {field}"
        assert set(entry.get("aliases") or []) == set(t2.get("aliases") or [])
        for alias in entry.get("aliases") or []:
            assert alias not in assets_by_name, f"alias {alias!r} collides with canonical name"
            assert alias not in all_aliases, f"duplicate alias {alias!r} in {all_aliases[alias]} and {name}"
            all_aliases[alias] = name

    # Folded duplicate names must NOT exist as canonical catalog entries
    for legacy_name, canonical_name in CONVERGED_ALIASES.items():
        assert legacy_name not in assets_by_name
        assert canonical_name in assets_by_name
        assert all_aliases.get(legacy_name) == canonical_name

    # Exact 56 L1 parity with kb2/fleet payload_spec_v2 union & zero L0 leakage
    v2_names = _collect_variant_v2_names(kb2)
    assert v2_names == l1_names
    assert v2_names.isdisjoint(l0_names)
    for task_key, opt in assets["payload_options"].items():
        common = set(opt.get("common") or [])
        assert common.isdisjoint(l0_names), f"L0 leaked into payload_options.{task_key}.common"
    for vid, v in fleet["model_variants"].items():
        sup = {n for items in (v["hard_params"].get("supported_payloads") or {}).values() for n in (items or [])}
        assert sup.isdisjoint(l0_names), f"L0 leaked into {vid}.supported_payloads"

    # L0 entries carry exact hierarchy_level and deployment_method
    for l0_name, (h_level, d_method) in L0_ITEMS.items():
        ep = assets_by_name[l0_name][1]["engineering_profile"]
        assert ep["hierarchy_level"] == h_level
        assert ep["deployment_method"] == d_method
        assert ep["is_mission_payload"] is False

    # All 5 true replaceable slots exist across the fleet
    seen_slots: set[str] = set()
    for v in kb2["model_variants"].values():
        seen_slots.update((v["payload_spec"].get("replaceable_slots") or {}).keys())
    assert TRUE_REPLACEABLE_SLOTS <= seen_slots

    # 600HP hybrid_rov mechanical trencher compatibility
    trencher_ep = cat["mechanical_trenching_module"]["engineering_profile"]
    assert "hybrid_rov" in trencher_ep["prerequisites"]["allowed_locomotion"]


def test_sub_category_parent_subsystem_and_other_sensor_split():
    assets = _load_yaml(ASSETS_PATH)
    by_name = {entry["name"]: entry for entry in assets["payload_catalog"].values()}

    # Wrist instrumentation & emergency SAR recovery pinger
    ft = by_name["六维力 / 力矩传感器"]["engineering_profile"]
    assert ft["domain"] == "manipulation_and_wrist"
    assert ft["sub_category"] == "wrist_instrumentation"
    assert ft["parent_subsystem"] == "mechanical_arm"

    beacon = by_name["水下定位信标"]["engineering_profile"]
    assert beacon["domain"] == "navigation_and_recovery"
    assert beacon["sub_category"] == "emergency_recovery_pinger"
    assert "应答器" not in (by_name["水下定位信标"].get("aliases") or [])

    qc = by_name["机械臂工具快换装置"]["engineering_profile"]
    assert qc["sub_category"] == "wrist_quick_change_interface"
    assert qc["parent_subsystem"] == "mechanical_arm"
    assert qc["deployment_method"] == "auxiliary_port"
    assert qc["mount_mode"] == "addon"

    # Visual skid & unified flying-lead category
    vis_skid = by_name["管缆外观检测设备"]["engineering_profile"]
    assert vis_skid["category"] == "visual_sensor"
    assert vis_skid["sub_category"] == "visual_inspection_skid"
    assert vis_skid["slot_id"] == "undercarriage_skid_bay"

    for fl_name in ("液压飞线插拔工具", "电气飞线插拔工具"):
        ep = by_name[fl_name]["engineering_profile"]
        assert ep["category"] == "operation_tool"
        assert ep["deployment_method"] == "manipulator_t_handle"
        assert ep["mount_mode"] == "addon"

    # Optical 3D metrology clarified as distinct L1 mission payload
    opt = by_name["光学测量模块"]["engineering_profile"]
    assert opt["is_mission_payload"] is True
    assert opt["sub_category"] == "optical_laser_metrology"

    # other_sensor properly sub-categorized across distinct engineering domains
    other_subs = {
        entry["engineering_profile"]["sub_category"]
        for entry in assets["payload_catalog"].values()
        if entry["engineering_profile"]["category"] == "other_sensor"
        and entry["engineering_profile"]["is_mission_payload"]
    }
    assert {
        "ndt_and_pipeline_inspection",
        "geotechnical_and_burial_sensing",
        "oceanographic_monitoring",
        "wrist_instrumentation",
        "emergency_recovery_pinger",
    } <= other_subs


def test_iso13628_t_handle_tools_preserve_gripper_and_true_slots_replace():
    kb = KnowledgeBase()
    catalog = kb.assets["payload_catalog"]

    # Inherent wrist gripper & 250HP port grabber baseline
    h250 = kb.resolve_payload_hierarchy("通用工作级深海机器人 250HP")
    assert h250["payload_metadata"]["机械臂末端夹爪 / 夹具"]["mount_mode"] == "inherent_baseline"
    assert h250["payload_metadata"]["机械臂末端夹爪 / 夹具"]["deployment_method"] == "inherent_fixed"
    assert h250["payload_metadata"]["五功能重型抓持机械臂"]["is_permanent_auxiliary"] is True
    assert h250["payload_metadata"]["云台摄像机"]["is_permanent_auxiliary"] is True

    # All 8 ISO 13628-8 T-handle tools are addon + held_by_gripper, never slot_replacement
    held_names = {x["name"] for x in h250["gripper_held_tools"]}
    for tool in T_HANDLE_TOOLS:
        meta = h250["payload_metadata"][tool]
        assert meta["mount_mode"] == "addon", tool
        assert meta["slot_id"] is None, tool
        assert meta["deployment_method"] == "manipulator_t_handle", tool
        assert meta["requires_arm"] is True and meta["requires_gripper"] is True, tool
        assert meta["held_by_gripper"] is True, tool
        assert tool in held_names, tool

    # ROV液压热插拔接头 supported on armed 250HP, NOT on armless 600HP
    assert "ROV液压热插拔接头" in kb.get_rov("通用工作级深海机器人 250HP")["supported_payloads"]
    assert "ROV液压热插拔接头" not in kb.get_rov("特种工作级深海机器人 600HP")["supported_payloads"]
    rec_600_hs = kb.recommend_payloads_4d(
        "特种工作级深海机器人 600HP",
        task_type_key="tree_valve_operation",
        query_text="需要使用ROV液压热插拔接头",
    )
    assert not (
        {"ROV液压热插拔接头"}
        & {x["name"] for x in rec_600_hs["core_task_recommendations"] + rec_600_hs["condition_enhancements"]}
    )

    # Multi-select T-handle tools preserve inherent wrist gripper (zero replacement)
    field250 = _build_field(kb, "通用工作级深海机器人 250HP")
    req_multi = payload_editor.parse_request("添加阀门扭矩工具、ROV液压热插拔接头和旋转清洗刷", catalog)
    selected = payload_editor.evaluate(req_multi.edits, [], field250, catalog)
    assert set(selected) == {"阀门扭矩工具", "ROV液压热插拔接头", "旋转清洗刷"}

    eff_onboard, replacements = payload_editor.compute_onboard_replacements(
        selected,
        field250["onboard_payload_groups"],
        field250["payload_groups"],
        payload_spec_v2=field250["payload_spec_v2"],
        catalog=catalog,
        payload_metadata=field250["payload_metadata"],
    )
    assert "机械臂末端夹爪 / 夹具" in eff_onboard["End_effector"]
    assert replacements == []
    held_records = payload_editor.compute_gripper_held_tools(
        selected,
        field250["onboard_payload_groups"],
        payload_spec_v2=field250["payload_spec_v2"],
        catalog=catalog,
        payload_metadata=field250["payload_metadata"],
    )
    assert {r["tool"] for r in held_records} == {"阀门扭矩工具", "ROV液压热插拔接头", "旋转清洗刷"}
    assert all(r["gripper"] == "机械臂末端夹爪 / 夹具" and r["deployment_method"] == "manipulator_t_handle" for r in held_records)

    # Explicit gripper -> T-handle swap is rejected with ISO 13628-8 explanation
    req_bad_swap = payload_editor.parse_request("把原装机械臂末端夹爪 / 夹具替换成阀门扭矩工具", catalog)
    with pytest.raises(payload_editor.InvalidEdit) as exc_info:
        payload_editor.evaluate(req_bad_swap.edits, [], field250, catalog)
    assert "ISO 13628-8" in str(exc_info.value) and "持握" in str(exc_info.value)

    # Explicit gripper -> quick-change wrist adapter swap is accepted
    req_qc_swap = payload_editor.parse_request("把原装机械臂末端夹爪 / 夹具替换成机械臂工具快换装置", catalog)
    assert payload_editor.evaluate(req_qc_swap.edits, [], field250, catalog) == ["机械臂工具快换装置"]

    # Novice 01-5 phrasing adds 阀门扭矩工具 to payload without overwriting wrist gripper
    req_015 = payload_editor.parse_request(
        "末端执行器（替换）替换目标选阀门扭矩工具；其他传感器勾选六维力/力矩传感器。",
        catalog,
    )
    sel_015 = payload_editor.evaluate(req_015.edits, [], field250, catalog)
    assert set(sel_015) == {"阀门扭矩工具", "六维力 / 力矩传感器"}
    eff_015, rep_015 = payload_editor.compute_onboard_replacements(
        sel_015,
        field250["onboard_payload_groups"],
        field250["payload_groups"],
        payload_spec_v2=field250["payload_spec_v2"],
        catalog=catalog,
        payload_metadata=field250["payload_metadata"],
    )
    assert "机械臂末端夹爪 / 夹具" in eff_015["End_effector"]
    assert rep_015 == []

    # True slot swap (arm + vision) preserves permanent auxiliaries and coexists with visual addon 激光标尺
    sel_slots = ["电液机械臂", "双目水下成像系统", "激光标尺"]
    eff_slots, rep_slots = payload_editor.compute_onboard_replacements(
        sel_slots,
        field250["onboard_payload_groups"],
        field250["payload_groups"],
        payload_spec_v2=field250["payload_spec_v2"],
        catalog=catalog,
        payload_metadata=field250["payload_metadata"],
    )
    assert "五功能重型抓持机械臂" in eff_slots["Mechanical_arm"]
    assert "电液机械臂" in eff_slots["Mechanical_arm"]
    assert "多功能液压机械臂" not in eff_slots["Mechanical_arm"]
    assert "云台摄像机" in eff_slots["Visual_sensor"]
    assert "双目水下成像系统" in eff_slots["Visual_sensor"]
    assert "单目水下成像系统" not in eff_slots["Visual_sensor"]
    rep_map = {r["group"]: r for r in rep_slots}
    assert rep_map["Mechanical_arm"]["replaced"] == ["多功能液压机械臂"]
    assert rep_map["Visual_sensor"]["replaced"] == ["单目水下成像系统"]

    # Adding 激光标尺 alone must NOT replace 单目水下成像系统
    eff_laser, rep_laser = payload_editor.compute_onboard_replacements(
        ["激光标尺"],
        field250["onboard_payload_groups"],
        field250["payload_groups"],
        payload_spec_v2=field250["payload_spec_v2"],
        catalog=catalog,
        payload_metadata=field250["payload_metadata"],
    )
    assert "单目水下成像系统" in eff_laser["Visual_sensor"]
    assert rep_laser == []


def test_converged_alias_resolution_and_l0_rejection_end_to_end():
    kb = KnowledgeBase()
    catalog = kb.assets["payload_catalog"]
    field250 = _build_field(kb, "通用工作级深海机器人 250HP")

    # All 13 converged legacy aliases resolve cleanly via KnowledgeBase helpers
    for legacy_name, canonical_name in CONVERGED_ALIASES.items():
        ent = kb.get_payload_taxonomy_entry(legacy_name)
        assert ent is not None and ent["name"] == canonical_name, (legacy_name, ent)
        assert kb.is_mission_payload(legacy_name) is True
        assert kb.get_payload_deployment_method(legacy_name) == kb.get_payload_deployment_method(canonical_name)

    # Alias resolution inside payload_editor.parse_request
    req_alias = payload_editor.parse_request("添加清洗刷、液压剪切器和TSS管缆跟踪传感器", catalog)
    assert set(payload_editor.evaluate(req_alias.edits, [], field250, catalog)) == {
        "旋转清洗刷",
        "液压剪切 / 水下锯切工具",
        "TSS管缆跟踪系统",
    }

    # L0 rejection in payload_editor (all 4 L0 items, explicit L0 explanation)
    for l0_name in L0_ITEMS:
        assert kb.is_mission_payload(l0_name) is False
        req_l0 = payload_editor.parse_request(f"加装{l0_name}", catalog)
        with pytest.raises(payload_editor.InvalidEdit) as exc_info:
            payload_editor.evaluate(req_l0.edits, [], field250, catalog)
        assert "L0" in str(exc_info.value) and "不属于可选任务载荷" in str(exc_info.value)

    # L0 exclusion from recommend_payloads_4d selectable lists
    rec_l0 = kb.recommend_payloads_4d(
        "通用工作级深海机器人 250HP",
        task_type_key="pipeline_inspection",
        query_text="需要履带模块、履带与滑橇组件、LED水下照明灯和埋深控制装置",
    )
    selectable = {x["name"] for x in rec_l0["core_task_recommendations"] + rec_l0["condition_enhancements"]}
    assert selectable.isdisjoint(L0_ITEMS.keys())
    ctx_names = {x["name"] for x in rec_l0["platform_mobility_and_utility_context"]}
    assert {"LED水下照明灯", "履带模块"} <= ctx_names
    excl = {x["name"]: x for x in rec_l0["capability_exclusions"]}
    for l0_name in L0_ITEMS:
        assert excl[l0_name]["reason_code"] == "platform_l0_non_mission_payload"


def test_co_mount_deps_companion_tools_and_ui_state_metadata_propagation():
    kb = KnowledgeBase()

    # NDT companion tool recommendation (NORSOK U-102 -> 旋转清洗刷)
    rec_ndt = kb.recommend_payloads_4d(
        "通用工作级深海机器人 250HP",
        task_type_key="pipeline_inspection",
        query_text="使用腐蚀检测探头、厚度检测传感器和电磁检测传感器进行检测",
    )
    by_name = {x["name"]: x for x in rec_ndt["core_task_recommendations"] + rec_ndt["condition_enhancements"]}
    for ndt_tool in ("腐蚀检测探头", "厚度检测传感器", "电磁检测传感器"):
        comps = by_name[ndt_tool]["recommended_companion_tools"]
        assert any(c["name"] == "旋转清洗刷" and "NORSOK U-102" in c["reason"] for c in comps), ndt_tool

    # 600HP hybrid_rov hard-seabed mechanical trencher recommended (not falsely excluded)
    rec_600 = kb.recommend_payloads_4d(
        "特种工作级深海机器人 600HP",
        task_type_key="pipeline_burial",
        query_text="加装机械切割开沟模块做硬质海床埋设",
    )
    core_600 = {x["name"] for x in rec_600["core_task_recommendations"]}
    assert "机械切割开沟模块" in core_600

    # ui_state_builder propagates payload_metadata, payload_gripper_held, and l0_platform_context
    dm = DialogueManager(kb=kb)
    slots = dm.slot_store.clone_slots()
    slots["task_type"] = Slot("task_type", "采油树阀门操作", status="valid")
    slots["task_type_key"] = Slot("task_type_key", "tree_valve_operation", status="valid")
    slots["equipment_family"] = Slot("equipment_family", "通用工作级深海机器人", status="valid")
    slots["equipment_type"] = Slot("equipment_type", "通用工作级深海机器人 250HP", status="valid")
    slots["equipment_unit_id"] = Slot("equipment_unit_id", "WROV-250-001", status="valid")
    slots["payload"] = Slot("payload", ["阀门扭矩工具", "旋转清洗刷", "电液机械臂"], status="valid")
    dm.slot_store.commit_transaction(slots, [], request_id="seed-taxonomy-ui")
    dm._rebuild_cache()
    ui = build_frontend_ui_state(dm)
    p_slot = next(s for s in ui["slots"] if s["key"] == "payload")

    assert p_slot["payload_metadata"]["阀门扭矩工具"]["deployment_method"] == "manipulator_t_handle"
    assert p_slot["payload_metadata"]["阀门扭矩工具"]["held_by_gripper"] is True
    assert p_slot["payload_metadata"]["五功能重型抓持机械臂"]["is_permanent_auxiliary"] is True
    assert {x["tool"] for x in p_slot["payload_gripper_held"]} == {"阀门扭矩工具", "旋转清洗刷"}
    assert all(x["gripper"] == "机械臂末端夹爪 / 夹具" for x in p_slot["payload_gripper_held"])
    assert "机械臂末端夹爪 / 夹具" in p_slot["onboard_payload_groups"]["End_effector"]
    assert "五功能重型抓持机械臂" in p_slot["onboard_payload_groups"]["Mechanical_arm"]
    assert "电液机械臂" in p_slot["onboard_payload_groups"]["Mechanical_arm"]
    assert any(x["name"] == "LED水下照明灯" for x in p_slot["l0_platform_context"])
    assert p_slot["payload_replacements"] == [{
        "group": "Mechanical_arm",
        "replaced": ["多功能液压机械臂"],
        "replacement": "电液机械臂",
    }]

    # OutputBuilder required field exposes metadata & excludes L0
    ob = OutputBuilder(kb)
    field = next(
        f for f in ob.get_required("tree_valve_operation", "normal", dm.task_state)
        if f["key"] == "payload"
    )
    assert set(field["allowed_values"]).isdisjoint(L0_ITEMS.keys())
    assert "payload_metadata" in field
    assert field["payload_metadata"]["ROV液压热插拔接头"]["held_by_gripper"] is True
