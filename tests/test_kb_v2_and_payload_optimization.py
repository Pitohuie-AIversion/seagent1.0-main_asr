"""YAML KB v2.2 parity, 6 engineering corrections, and M1 asset/schema/state contract tests."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
FLEET_PATH = REPO_ROOT / "config" / "robot_fleet.yaml"
KB2_PATH = REPO_ROOT / "data" / "robot_knowledge_base.yaml"
ASSETS_PATH = REPO_ROOT / "config" / "assets.yaml"
CONSTRAINTS_PATH = REPO_ROOT / "config" / "constraints.yaml"
OILFIELD_PATH = REPO_ROOT / "config" / "oilfield.yaml"
SCHEMAS_PATH = REPO_ROOT / "config" / "task_schemas.yaml"
STATE_PATH = REPO_ROOT / "config" / "state.yaml"

V2_CATEGORIES = (
    "mechanical_arm",
    "end_effector",
    "visual_sensor",
    "propulsion_module",
    "acoustic_sensor",
    "navigation_sensor",
    "other_sensor",
    "operation_tool",
)


def _load_yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _flatten_payload_dict(mapping: dict | None) -> set[str]:
    out: set[str] = set()
    for items in (mapping or {}).values():
        if isinstance(items, list):
            out.update(items)
    return out


def _assert_no_bu_shiyong(obj: object, path: str = "") -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            _assert_no_bu_shiyong(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for idx, v in enumerate(obj):
            _assert_no_bu_shiyong(v, f"{path}[{idx}]")
    elif isinstance(obj, str):
        assert "不适用" not in obj, f"Found '不适用' at {path}: {obj!r}"


def test_validate_kb_and_query_demo_scripts_succeed():
    val_proc = subprocess.run(
        [sys.executable, "-B", str(REPO_ROOT / "scripts" / "validate_kb.py")],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert val_proc.returncode == 0, val_proc.stdout + val_proc.stderr
    assert "全部校验通过" in val_proc.stdout

    demo_proc = subprocess.run(
        [sys.executable, "-B", str(REPO_ROOT / "scripts" / "query_demo.py")],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert demo_proc.returncode == 0, demo_proc.stdout + demo_proc.stderr
    for marker in ("演示 1", "演示 2", "演示 3", "演示 4"):
        assert marker in demo_proc.stdout


def test_dual_kb_parity_and_retired_towed_unit():
    fleet = _load_yaml(FLEET_PATH)
    kb2 = _load_yaml(KB2_PATH)

    assert kb2["schema_version"] == "2.2"
    tree = fleet["conformation_tree_v2"]
    assert tree["schema_version"] == "2.2"
    assert set(tree["robot_classes"]) == {"seabed_trencher", "work_class_rov", "observation_rov", "auv"}
    assert set(kb2["robot_classes"]) == {"seabed_trencher", "work_class_rov", "observation_rov", "auv"}

    # work_class_rov unites 600HP, 250HP, and 150HP
    wrov_families = {
        fid
        for fid, cfg in tree["family_conformation_map"].items()
        if cfg["class_id"] == "work_class_rov"
    }
    assert wrov_families == {"special_work_class_robot", "general_work_class_rov", "light_work_class_rov"}
    assert "cable_burial_robot" in tree["legacy_redirects"]["class_query_expansions"]

    # 6 active variants 1:1 parity
    assert len(fleet["model_variants"]) == 6
    assert len(kb2["model_variants"]) == 6
    for vid1, v1 in fleet["model_variants"].items():
        vid2 = v1["v2_variant_id"]
        v2 = kb2["model_variants"][vid2]
        fam2 = kb2["robot_families"][v2["family_id"]]

        assert v1["capabilities_profile"] == fam2["capabilities"]
        assert v1["hard_params_v2"] == v2["hard_params"]
        assert v1["payload_spec_v2"] == v2["payload_spec"]
        assert v1["operating_modes"] == v2["operating_modes"]
        assert isinstance(v1.get("capability_profile"), dict) and v1["capability_profile"]

        onboard = _flatten_payload_dict(v1["hard_params"].get("onboard_payloads"))
        supported = _flatten_payload_dict(v1["hard_params"].get("supported_payloads"))
        assert onboard.isdisjoint(supported), f"{vid1} has overlap: {onboard & supported}"

    # 150HP max_payload_weight_kg == 16 in both KBs
    hp150_v1 = fleet["model_variants"]["light_work_class_rov_150hp"]
    hp150_v2 = kb2["model_variants"]["light_work_class_rov_150hp"]
    assert hp150_v1["hard_params"]["max_payload_weight_kg"] == 16
    assert hp150_v1["payload_spec_v2"]["max_payload_weight_kg"] == 16
    assert hp150_v2["payload_spec"]["max_payload_weight_kg"] == 16

    # 7 active fleet units parity and TOWED-1500-001 kept commented/retired
    assert len(fleet["fleet_units"]) == 7
    assert len(kb2["fleet_units"]) == 7
    for u1 in fleet["fleet_units"]:
        assert u1["unit_id"] != "TOWED-1500-001"
        u2 = kb2["fleet_units"][u1["v2_unit_id"]]
        assert u1["mounted_addons"] == u2["mounted_addons"]
        assert u1["active_slot_overrides"] == u2["active_slot_overrides"]

    assert "TOWED-1500-001" not in kb2["fleet_units"]
    assert "towed_seabed_trencher_1500hp" not in kb2["model_variants"]
    assert "towed_heavy_seabed_robot_1500hp" not in fleet["model_variants"]
    assert "#   - unit_id: \"TOWED-1500-001\"" in FLEET_PATH.read_text(encoding="utf-8")
    assert "# TOWED-1500-001:" in KB2_PATH.read_text(encoding="utf-8")


def test_v22_six_engineering_corrections():
    fleet = _load_yaml(FLEET_PATH)
    kb2 = _load_yaml(KB2_PATH)
    _assert_no_bu_shiyong(kb2, "kb2")
    for vid, v1 in fleet["model_variants"].items():
        _assert_no_bu_shiyong(v1["hard_params_v2"], f"fleet.{vid}.hard_params_v2")

    t_handle_tools = {"阀门扭矩工具", "旋转清洗刷", "液压电缆剪切器", "机械臂相关采样工具", "液压剪切 / 水下锯切工具"}

    for ps in [
        *(v["payload_spec_v2"] for v in fleet["model_variants"].values()),
        *(v["payload_spec"] for v in kb2["model_variants"].values()),
    ]:
        # Correction 6: [] lists (never null) across categories
        for bucket_name in ("inherent", "addons"):
            bucket = ps[bucket_name]
            for cat in V2_CATEGORIES:
                if cat in bucket:
                    assert isinstance(bucket[cat], list) and bucket[cat] is not None

        # Correction 4: categorization of SBP, laser scaling, recovery beacon vs USBL onboard
        assert "浅地层剖面仪" not in bucket_items(ps, "other_sensor")
        assert "激光标尺" not in bucket_items(ps, "other_sensor")
        for bucket_name in ("inherent", "addons"):
            b = ps[bucket_name]
            if "浅地层剖面仪" in _flatten_payload_dict(b):
                assert "浅地层剖面仪" in b.get("acoustic_sensor", [])
            if "激光标尺" in _flatten_payload_dict(b):
                assert "激光标尺" in b.get("visual_sensor", [])
            if "水下定位信标" in _flatten_payload_dict(b):
                assert "水下定位信标" in b.get("other_sensor", [])
            if "USBL机载声学应答器" in _flatten_payload_dict(b):
                assert "USBL机载声学应答器" in b.get("navigation_sensor", [])

    # Correction 1: wrist gripper inherent, T-handle tools in addons
    for v_key in ("general_work_class_rov_250hp", "light_work_class_rov_150hp"):
        ps = kb2["model_variants"][v_key]["payload_spec"]
        assert "机械臂末端夹爪 / 夹具" in ps["inherent"]["end_effector"]
        inh_all = _flatten_payload_dict(ps["inherent"])
        add_all = _flatten_payload_dict(ps["addons"])
        assert inh_all.isdisjoint(t_handle_tools)
        for tool in t_handle_tools & add_all:
            assert tool in ps["addons"]["end_effector"]

    # Correction 2: WROV 250HP dual arm inherent + starboard_dexterous_arm_mount
    wrov_ps = kb2["model_variants"]["general_work_class_rov_250hp"]["payload_spec"]
    assert "五功能重型抓持机械臂" in wrov_ps["inherent"]["mechanical_arm"]
    arm_slot = wrov_ps["replaceable_slots"]["starboard_dexterous_arm_mount"]
    assert arm_slot["default"] == "多功能液压机械臂"
    assert "电液机械臂" in arm_slot["alternatives"]

    # Correction 3: co_mount_dependencies
    assert wrov_ps["co_mount_dependencies"]["TSS管缆跟踪系统"] == ["高度计"]
    assert wrov_ps["co_mount_dependencies"]["液压飞线插拔工具"] == ["阀门扭矩工具"]
    assert wrov_ps["co_mount_dependencies"]["电气飞线插拔工具"] == ["阀门扭矩工具"]

    # Correction 5: 324mm AUV hull_spec & flank_sonar_hull_section
    auv = kb2["model_variants"]["medium_survey_auv_324mm"]
    assert auv["hard_params"]["hull_spec"]["diameter_mm"] == 324.0
    flank = auv["payload_spec"]["replaceable_slots"]["flank_sonar_hull_section"]
    assert flank["default"] == "侧扫声呐系统"
    assert "合成孔径声呐" in flank["alternatives"]


def bucket_items(ps: dict, category: str) -> set[str]:
    return set(ps["inherent"].get(category, [])) | set(ps["addons"].get(category, []))


def test_assets_constraints_oilfield_schemas_and_state_enrichments():
    assets = _load_yaml(ASSETS_PATH)
    catalog = assets["payload_catalog"]
    assert len(catalog) == 60
    assert "dvl_speed_system" not in catalog
    names = [item["name"] for item in catalog.values()]
    assert len(names) == len(set(names)) == 60
    l1_names = [
        item["name"]
        for item in catalog.values()
        if item.get("engineering_profile", {}).get("is_mission_payload") is True
    ]
    l0_names = [
        item["name"]
        for item in catalog.values()
        if item.get("engineering_profile", {}).get("is_mission_payload") is False
    ]
    assert len(l1_names) == 56
    assert set(l0_names) == {"履带模块", "履带与滑橇组件", "LED水下照明灯", "埋深控制装置"}

    for key, item in catalog.items():
        assert isinstance(item.get("weight_in_air_kg"), (int, float)), key
        assert isinstance(item.get("weight_in_water_kg"), (int, float)), key
        assert isinstance(item.get("engineering_profile"), dict) and item["engineering_profile"], key

    assert len(assets["vessels"]) == 4
    for v in assets["vessels"]:
        assert isinstance(v.get("engineering_profile"), dict) and v["engineering_profile"]

    assert len(assets["cable_types"]) == 3
    for c in assets["cable_types"]:
        assert isinstance(c.get("engineering_profile"), dict) and c["engineering_profile"]

    for task_key in ("pipeline_inspection", "pipeline_burial", "tree_valve_operation"):
        opt = assets["payload_options"][task_key]
        assert isinstance(opt.get("capability_recommendation_matrix"), dict)
        assert "水下成像系统" not in opt.get("common", [])
        assert "三维视觉系统" not in opt.get("common", [])

    constraints = _load_yaml(CONSTRAINTS_PATH)["constraints"]
    assert len(constraints) == 29
    ids = {c["id"] for c in constraints}
    assert "C007" not in ids
    for c in constraints:
        assert c.get("engineering_basis"), c["id"]
        if c["id"] == "C024":
            assert "声呐" in c["violation_message"]
            assert "声纳" not in c["violation_message"]

    oilfield = _load_yaml(OILFIELD_PATH)
    assert len(oilfield["oil_fields"]) == 4
    for o in oilfield["oil_fields"]:
        assert isinstance(o.get("engineering_context"), dict) and o["engineering_context"]
    assert len(oilfield["dvl_bottom_lock_failure_areas"]) == 3
    for d in oilfield["dvl_bottom_lock_failure_areas"]:
        assert isinstance(d.get("navigation_mitigation"), dict) and d["navigation_mitigation"]

    schemas = _load_yaml(SCHEMAS_PATH)["task_templates"]
    for tkey in ("pipeline_inspection", "pipeline_burial", "tree_valve_operation"):
        tmpl = schemas[tkey]
        assert isinstance(tmpl.get("engineering_workflow"), dict) and tmpl["engineering_workflow"]
        assert "support_vessel" not in tmpl["output_schema"].get("normal", {})
        assert "support_vessel" not in tmpl["output_schema"].get("emergency", {})

    fleet = _load_yaml(FLEET_PATH)
    state = _load_yaml(STATE_PATH)
    fleet_refs = {u["status_ref"] for u in fleet["fleet_units"]}
    assert set(state["robots"].keys()) == fleet_refs
    assert len(state["robots"]) == 7
    assert state["robots"]["LROV-150-002"]["vision_status"] == "normal"
    for uid, st in state["robots"].items():
        assert isinstance(st["water_current_velocity"], float), uid
        assert isinstance(st["water_turbidity"], float), uid


# ---------------------------------------------------------------------------
# M4b: KnowledgeBase v2.2 tree, 4D payload optimization, 4-part fallback & prompt
# ---------------------------------------------------------------------------


def test_v2_conformation_tree_resolution_and_tiered_ranking():
    from src.knowledge_retriever import KnowledgeBase

    kb = KnowledgeBase()
    tree = kb.get_v2_conformation_tree()
    assert tree["schema_version"] == "2.2"
    assert set(tree["robot_classes"]) == {"seabed_trencher", "work_class_rov", "observation_rov", "auv"}
    assert len(tree["variants"]) == 6
    assert len(tree["units"]) == 7

    # work_class_rov unites 600HP, 250HP, and 150HP
    wrov_v2_ids = {
        v["v2_variant_id"]
        for v in tree["variants"].values()
        if v["class_id"] == "work_class_rov"
    }
    assert wrov_v2_ids == {
        "special_work_class_rov_600hp",
        "general_work_class_rov_250hp",
        "light_work_class_rov_150hp",
    }

    # legacy_redirects resolution: cable_burial_robot & AUV-324cc-001
    cb_node = kb.resolve_conformation_v2("cable_burial_robot")
    assert cb_node is not None and cb_node["tier"] == "class_expansion"
    cb_variants = {v["v2_variant_id"] for v in cb_node["variants"]}
    assert cb_variants == {"crawler_seabed_trencher_1600hp", "special_work_class_rov_600hp"}

    auv_node = kb.resolve_conformation_v2("AUV-324cc-001")
    assert auv_node is not None
    assert auv_node["v1_id"] == "AUV-324cc-001"
    assert auv_node["v2_id"] == "AUV-324-001"
    assert auv_node["unit"]["unit_id"] == "AUV-324cc-001"

    # Tiered ranking: 400m inspection prefers primary lighter 75HP first; 2000m falls back to work_class_rov
    shallow = kb.rank_variants_by_capability_v2(["observation_rov", "work_class_rov"], ["inspection"], depth_m=400)
    assert shallow[0]["v2_variant_id"] == "compact_observation_rov_75hp"
    assert shallow[0]["tier_rank"] == 1 and shallow[0]["match_tier"] == "primary"

    deep = kb.rank_variants_by_capability_v2(["observation_rov", "work_class_rov"], ["inspection"], depth_m=2000)
    deep_ids = [r["v2_variant_id"] for r in deep]
    assert "compact_observation_rov_75hp" not in deep_ids
    assert "light_work_class_rov_150hp" not in deep_ids
    assert deep_ids == ["general_work_class_rov_250hp", "special_work_class_rov_600hp"]
    assert deep[0]["tier_rank"] == 2 and deep[0]["match_tier"] == "compatible"


def test_recommend_payloads_4d_canonical_bridge_weights_deps_and_hydrology():
    from src.knowledge_retriever import KnowledgeBase

    kb = KnowledgeBase()

    # 1. Canonical bridge: legacy names converge to canonical USBL/LBL transponder entries
    meta_usbl_v1 = kb._resolve_payload_meta("USBL定位系统")
    meta_usbl_v2 = kb._resolve_payload_meta("USBL机载声学应答器")
    meta_lbl_v1 = kb._resolve_payload_meta("声学应答器")
    meta_lbl_v2 = kb._resolve_payload_meta("LBL长基线声学应答器")
    assert meta_usbl_v2.get("name") == meta_usbl_v1.get("name") == "USBL机载声学应答器"
    assert meta_lbl_v2.get("name") == meta_lbl_v1.get("name") == "LBL长基线声学应答器"

    rec_usbl = kb.recommend_payloads_4d(
        "通用工作级深海机器人 250HP",
        task_type_key="pipeline_inspection",
        query_text="配载USBL定位系统做管缆巡检",
    )
    assert rec_usbl["found"] is True
    baseline_names = {x["name"] for x in rec_usbl["baseline_online"]}
    assert "USBL机载声学应答器" in baseline_names
    assert "USBL机载声学应答器" not in {x["name"] for x in rec_usbl["core_task_recommendations"]}

    # 2. 150HP 16kg weight budget excludes 26kg TSS & 22kg 多波束声呐系统
    rec_150 = kb.recommend_payloads_4d(
        "轻型工作级深海机器人 150HP",
        task_type_key="pipeline_inspection",
        query_text="需要TSS管缆跟踪系统和多波束声呐系统做掩埋巡检",
    )
    assert rec_150["weight_budget"]["max_payload_weight_kg"] == 16.0
    assert rec_150["weight_budget"]["within_limit"] is True
    excl_by_name = {x["name"]: x for x in rec_150["capability_exclusions"]}
    assert excl_by_name["TSS管缆跟踪系统"]["reason_code"] == "weight_budget_exceeded"
    assert excl_by_name["多波束声呐系统"]["reason_code"] == "weight_budget_exceeded"

    # 3. co_mount_dependencies on 250HP (TSS -> 高度计; 液压/电气飞线插拔工具 -> 阀门扭矩工具)
    rec_250_tss = kb.recommend_payloads_4d(
        "通用工作级深海机器人 250HP",
        task_type_key="pipeline_inspection",
        query_text="用TSS管缆跟踪系统进行掩埋管道跟踪",
    )
    tss_item = next(x for x in rec_250_tss["core_task_recommendations"] if x["name"] == "TSS管缆跟踪系统")
    assert any(d["name"] == "高度计" and d["status"] == "baseline_online" for d in tss_item["co_mount_dependencies"])

    rec_250_fly = kb.recommend_payloads_4d(
        "通用工作级深海机器人 250HP",
        task_type_key="tree_valve_operation",
        query_text="执行液压飞线和电气飞线作业",
    )
    fly_names = {x["name"]: x for x in rec_250_fly["core_task_recommendations"]}
    assert any(d["name"] == "阀门扭矩工具" for d in fly_names["液压飞线插拔工具"]["co_mount_dependencies"])
    assert any(d["name"] == "阀门扭矩工具" for d in fly_names["电气飞线插拔工具"]["co_mount_dependencies"])

    # 4. Hydrology coupling: turbidity >= 4.0 & current_velocity > 0.8 on 600HP hybrid_rov
    rec_turb = kb.recommend_payloads_4d(
        "通用工作级深海机器人 250HP",
        task_type_key="pipeline_inspection",
        turbidity=5.5,
        query_text="高浊度海域管缆巡检如何配载",
    )
    cond_names = {x["name"] for x in rec_turb["condition_enhancements"]}
    assert "浑水水下成像系统" in cond_names
    assert cond_names & {"成像声呐", "多波束声呐系统"}

    rec_curr = kb.recommend_payloads_4d(
        "特种工作级深海机器人 600HP",
        task_type_key="pipeline_burial",
        current_velocity=1.0,
        seabed_type="soft",
        query_text="强流工况海缆埋设",
    )
    assert any(c["id"] == "C016" for c in rec_curr["triggered_constraints"])
    assert rec_curr["hydrology_context"]["current_velocity_mps"] == 1.0

    # 5. execute_typed_query TOOL_QUERY exposes 4-bucket evidence & excludes baseline from extension list
    ev = kb.execute_typed_query("TOOL_QUERY", "通用工作级深海机器人 250HP 执行管缆巡检推荐什么载荷？")
    sel = ev["selected_equipment_info"]
    assert "payload_recommendation_evidence" in sel
    assert sel["payload_recommendation_evidence"]["found"] is True
    onboard_set = set(sel["onboard_payloads"])
    assert onboard_set.isdisjoint(set(sel["recommended_extension_payloads"]))

    # 6. _payload_suggestions backward-compatible 1-arg and robot-aware 2-arg calls
    s1 = kb._payload_suggestions("pipeline_inspection")
    assert "常用携带工具建议" in s1
    s2 = kb._payload_suggestions("pipeline_inspection", kb.get_rov("轻型工作级深海机器人 150HP"))
    assert "四维能力过滤配载摘要" in s2
    assert "本体在线基线(免加装)" in s2 and "能力/余重排除" in s2


def test_live_unit_health_linkage_restricts_optical_payloads(tmp_path):
    import shutil
    from src.knowledge_retriever import KnowledgeBase
    from src.state_info import RobotStateInfo

    state_copy = tmp_path / "state.yaml"
    shutil.copy2(STATE_PATH, state_copy)
    store = RobotStateInfo(state_file=state_copy)
    store.set_status("LROV-150-002", {"vision_status": "abnormal"})

    kb = KnowledgeBase()
    kb.state_info = store
    rec = kb.recommend_payloads_4d(
        "LROV-150-002",
        task_type_key="pipeline_inspection",
        turbidity=5.0,
        query_text="高浊度管缆巡检如何配置载荷",
    )
    uh = rec["unit_health_summary"]
    assert uh is not None
    assert uh["unit_id"] == "LROV-150-002"
    assert uh["abnormal_subsystems"]["vision_status"] == "abnormal"
    assert uh["version"] is not None and uh["updated_at"] is not None
    assert any(c["id"] == "C025" for c in rec["triggered_constraints"])
    excl_optical = [x for x in rec["capability_exclusions"] if x["reason_code"] == "subsystem_unhealthy"]
    assert excl_optical, "Expected optical payloads restricted/excluded when vision_status is abnormal"


def test_dialogue_manager_4part_gating_and_i05_i18_i13_preservation():
    from src.dialogue_manager import DialogueManager, _clean_markdown_markers
    from src.knowledge_retriever import KnowledgeBase
    from src.publication_review import publication_token
    from src.ui_state_builder import build_frontend_ui_state
    from tests.interaction_plan_support import ScriptedLLM, make_plan
    from tests.test_slot_consistency import seed_complete_valid_pipeline_task

    kb = KnowledgeBase()
    dm = DialogueManager(llm=ScriptedLLM(default_plan=make_plan("READ", query_intent="TOOL_QUERY")), kb=kb)

    # 1. Recommendation intent -> triggers deterministic 4-part subsea QA obeying Rule 9 & Rule 6
    q_rec = "轻型工作级深海机器人 150HP 执行管缆巡检如何配置载荷？"
    ev_rec = kb.execute_typed_query("TOOL_QUERY", q_rec)
    reply_rec = dm._build_knowledge_fallback(ev_rec)
    for heading in ("1. 定性结论与配载等级", "2. 本体基线与分级配载方案", "3. 平台能力与海工机理依据", "4. 作业边界与风险预警"):
        assert heading in reply_rec
    assert "能力适配不等于可直接发布/执行" in reply_rec
    assert "**" not in reply_rec and "#" not in reply_rec
    for forbidden in ("首选推荐", "最佳推荐", "优选方案", "备选方案"):
        assert forbidden not in reply_rec

    # 2. Inventory query -> preserves I18 onboard/supported summary (NOT 4-part)
    q_inv = "轻型工作级深海机器人 150HP 自带哪些载荷，支持选装有哪些？"
    ev_inv = kb.execute_typed_query("TOOL_QUERY", q_inv)
    reply_inv = dm._build_knowledge_fallback(ev_inv)
    assert reply_inv.startswith("【轻型工作级深海机器人 150HP】自带：")
    assert "支持加装：" in reply_inv
    assert "1. 定性结论与配载等级" not in reply_inv

    # 3. Definition query -> preserves matched_payloads explanation
    q_def = "双目水下成像系统是什么？"
    ev_def = kb.execute_typed_query("TOOL_QUERY", q_def)
    reply_def = dm._build_knowledge_fallback(ev_def)
    assert "已查询到相关载荷说明：" in reply_def and "双目水下成像系统" in reply_def

    # 4. Unselected robot tool query -> preserves all_supported_tools list
    q_all = "机器人都能带哪些载荷工具？"
    ev_all = kb.execute_typed_query("TOOL_QUERY", q_all)
    reply_all = dm._build_knowledge_fallback(ev_all)
    assert "当前机器人可搭载的工具与负载包括：" in reply_all

    # 5. I05 markdown stripping preserved
    cleaned = _clean_markdown_markers("## 标题\n- **重点**：内容")
    assert "**" not in cleaned and "##" not in cleaned

    # 6. I13 chat-reported hazard pauses publication until explicit clear
    dm_i13 = DialogueManager(llm=ScriptedLLM(default_plan=make_plan("WRITE")), kb=kb)
    seed_complete_valid_pipeline_task(dm_i13, kb)
    dm_i13.phase = "confirming"
    assert publication_token(dm_i13, "s_m4b") is not None
    anom_reply = dm_i13.process("现场报告水流速度为3.5米每秒，机器人推进器异常，请复核准入。", request_id="m4b-i13-anom")
    assert "冲突" in anom_reply and "暂挂" in anom_reply
    assert publication_token(dm_i13, "s_m4b") is None
    assert build_frontend_ui_state(dm_i13)["actions"]["can_publish"] is False
    clear_reply = dm_i13.process("已核实以实时遥测为准", request_id="m4b-i13-clear")
    assert "解除" in clear_reply and dm_i13._field_anomaly_report is None


def test_knowledge_responder_prompt_contract():
    from src.prompts import KNOWLEDGE_RESPONDER_SYSTEM

    rendered = KNOWLEDGE_RESPONDER_SYSTEM.format(kb_evidence_json="{}")
    assert "unit_id" in rendered and "unit_ids" in rendered
    assert "registered_unit_ids" in rendered and "display_name" in rendered
    assert "**" in rendered and "#" in rendered  # Rule 10 explicitly forbids ** and #
    assert "纯文本" in rendered
    assert "四段式海工专业回答标准" in rendered
    assert "证据锚定分级规则" in rendered


# ---------------------------------------------------------------------------
# M4c: Regression guards for bugs fixed in Gate 1 repair round
# ---------------------------------------------------------------------------


def test_per_slot_mutual_exclusion_and_800_char_cap():
    from src.dialogue_manager import DialogueManager
    from src.knowledge_retriever import KnowledgeBase

    kb = KnowledgeBase()
    dm = DialogueManager(kb=kb)

    ev = kb.execute_typed_query("TOOL_QUERY", "通用工作级深海机器人 250HP 执行管缆巡检推荐什么载荷？")
    rec = ev["selected_equipment_info"]["payload_recommendation_evidence"]
    emitted_names = {
        x["name"]
        for x in (*rec["core_task_recommendations"], *rec["condition_enhancements"])
    }
    assert not ({"双目水下成像系统", "浑水水下成像系统"} <= emitted_names)

    reply = dm._build_knowledge_fallback(ev)
    for heading in (
        "1. 定性结论与配载等级",
        "2. 本体基线与分级配载方案",
        "3. 平台能力与海工机理依据",
        "4. 作业边界与风险预警",
    ):
        assert heading in reply
    assert len(reply) <= 800
    assert "**" not in reply and "#" not in reply
    for forbidden in ("首选推荐", "最佳推荐", "优选方案", "备选方案"):
        assert forbidden not in reply


def test_device_capability_4part_fallback_and_depth_exceeded():
    from src.dialogue_manager import DialogueManager
    from src.knowledge_retriever import KnowledgeBase

    kb = KnowledgeBase()
    dm = DialogueManager(kb=kb)

    ev_ok = kb.execute_typed_query("DEVICE_CAPABILITY", "LROV-150-002 做管缆巡检怎么配载？")
    reply_ok = dm._build_knowledge_fallback(ev_ok)
    assert "暂时无法生成完整回答" not in reply_ok
    assert "1. 定性结论与配载等级" in reply_ok
    assert "4. 作业边界与风险预警" in reply_ok
    assert len(reply_ok) <= 800

    ev_deep = kb.execute_typed_query("DEVICE_CAPABILITY", "LROV-150-002 在 900 米做管缆巡检怎么配载？")
    reply_deep = dm._build_knowledge_fallback(ev_deep)
    assert "平台能力越界不适配" in reply_deep
    assert "1. 定性结论与配载等级" in reply_deep
    assert len(reply_deep) <= 800


def test_75hp_tss_reconciliation_bare_1600hp_alias_and_context_depth_forwarding():
    from src.knowledge_retriever import KnowledgeBase

    kb = KnowledgeBase()
    r75 = kb.get_rov("观察级深海机器人 75HP")
    assert r75 is not None
    assert "TSS管缆跟踪系统" in r75["supported_payloads"]

    kb2 = _load_yaml(KB2_PATH)
    r75_v2_addons = _flatten_payload_dict(r75["payload_spec_v2"]["addons"])
    r75_kb2_addons = _flatten_payload_dict(kb2["model_variants"]["compact_observation_rov_75hp"]["payload_spec"]["addons"])
    assert "TSS管缆跟踪系统" not in r75_v2_addons
    assert "TSS管缆跟踪系统" not in r75_kb2_addons

    rec75 = kb.recommend_payloads_4d(
        "观察级深海机器人 75HP",
        task_type_key="pipeline_inspection",
        query_text="使用TSS管缆跟踪系统巡检",
    )
    excl75 = {x["name"]: x for x in rec75["capability_exclusions"]}
    assert "TSS管缆跟踪系统" in excl75
    assert excl75["TSS管缆跟踪系统"]["reason_code"] in ("weight_budget_exceeded", "platform_capability_incompatible")

    assert kb.get_rov("1600HP")["variant_id"] == "crawler_heavy_seabed_robot_1600hp"
    node1600 = kb.resolve_conformation_v2("1600HP")
    assert node1600 is not None and node1600["v2_id"] == "crawler_seabed_trencher_1600hp"

    ctx900 = kb.get_context_for_state(
        {
            "task_type_key": "pipeline_inspection",
            "equipment_type": "轻型工作级深海机器人 150HP",
            "water_depth": 900,
        }
    )
    assert "平台能力越界不适配" in ctx900


def test_live_state_vs_static_operational_limits_consistency(tmp_path):
    import shutil
    from src.dialogue_manager import DialogueManager
    from src.knowledge_retriever import KnowledgeBase
    from src.state_info import RobotStateInfo

    kb = KnowledgeBase()
    dm = DialogueManager(kb=kb)
    r250 = kb.get_rov("通用工作级深海机器人 250HP")
    op_limits = r250["capability_profile"]["operational_limits"]
    assert "WROV-250-001" not in op_limits
    assert "abnormal" not in op_limits.lower()

    rec_healthy = kb.recommend_payloads_4d(
        "WROV-250-001",
        task_type_key="tree_valve_operation",
        unit_state={
            "tether_connection_status": "normal",
            "vision_status": "normal",
            "overall_status": "available",
            "version": 23,
            "updated_at": "2026-12-31T12:00:00+08:00",
        },
        query_text="WROV-250-001 做采油树阀门操作怎么配载？",
    )
    uh = rec_healthy["unit_health_summary"]
    assert uh["unit_id"] == "WROV-250-001"
    assert uh["abnormal_subsystems"] == {}
    assert not any(c["id"] == "C027" for c in rec_healthy["triggered_constraints"])

    # Also verify via isolated state_info + execute_typed_query + 4-part fallback
    state_copy = tmp_path / "state.yaml"
    shutil.copy2(STATE_PATH, state_copy)
    store = RobotStateInfo(state_file=state_copy)
    store.set_status("WROV-250-001", {"tether_connection_status": "normal", "overall_status": "available"})
    kb.state_info = store

    ev = kb.execute_typed_query("DEVICE_CAPABILITY", "WROV-250-001 做采油树阀门操作怎么配载？")
    assert ev["payload_recommendation_evidence"]["unit_health_summary"]["abnormal_subsystems"] == {}
    reply = dm._build_knowledge_fallback(ev)
    assert "子系统正常" in reply
    assert len(reply) <= 800
