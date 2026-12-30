"""Comprehensive regression tests covering SEAgent 20 issues (I01-I20) and manual-test anomalies."""

from dataclasses import replace
from datetime import datetime, timedelta
import json
from unittest.mock import MagicMock

import pytest

from src import device_authorization, depth_decision, duration_parser, key_field_evidence, oilfield_linker, payload_editor, time_decision
from src.dialogue_manager import DialogueManager, _clean_markdown_markers
from src.draft_result import read_state_fallback
from src.knowledge_retriever import KnowledgeBase
from src.llm_client import LLMClient
from src.publication_review import publication_token
from src.simulated_time import get_business_timezone, evaluate_turn_at, get_current_datetime, get_telemetry_clock, system_clock_scope
from src.slot_store import Slot
from src.telemetry_observations import OBSERVATIONS, observation_age_limits, observation_problems
from src.ui_state_builder import build_frontend_ui_state
from src.validator import TaskValidator
from tests.interaction_plan_support import ScriptedLLM, extraction_result, make_plan, slot_candidate
from tests.test_slot_consistency import seed_complete_valid_pipeline_task


def _make_dm(kb=None, *, plan=None, reply="ok"):
    llm = ScriptedLLM(default_plan=plan or make_plan("WRITE"), default_reply=reply)
    return DialogueManager(llm=llm, kb=kb or KnowledgeBase()), llm


def test_i01_family_suffix_and_clarified_prompt():
    kb = KnowledgeBase()
    units, models, families, classes = device_authorization.named_devices(["选观察级深海机器人系列"], kb)
    assert families == {"observation_rov"} and not units and not models and not classes
    # 首测 T61: action clause after unit name must still resolve unit so capability mismatch triggers
    units2, _, _, _ = device_authorization.named_devices(["使用金牛座一号机巡检这条管道。"], kb)
    assert units2 == {"CRAWLER-1600-001"}


def test_i02_i04_i10_phase_rollback_and_collecting_confirmation():
    dm, llm = _make_dm()
    seed_complete_valid_pipeline_task(dm, dm.kb)
    dm.phase = "confirming"
    llm.queue_plan(make_plan("WRITE"))
    dm.process("清空携带工具", request_id="clear-tools")
    ui = build_frontend_ui_state(dm)
    assert ui["phase"] == "collecting"
    assert not ui["actions"]["can_publish"] and not ui["actions"]["can_confirm"]
    assert any(s["key"] == "payload" and s.get("updated_at") for s in ui["slots"])

    # I04-R1-T02: publish-confirmation phrasing while collecting must enumerate missing fields
    for phrase in ("确认发布当前任务。", "请确认发布当前任务"):
        reply = dm.process(phrase, request_id=f"confirm-while-collecting-{phrase}")
        assert "携带工具" in reply or "载荷" in reply

    # Bare "确认" after an assistant robot recommendation must still reach recommendation acceptance (not blocked by collecting publish gate)
    dm_rec, llm_rec = _make_dm()
    dm_rec.slot_store.init_task_slots(dm_rec.builder.get_schema("pipeline_inspection", "normal"))
    s_rec = dm_rec.slot_store.clone_slots()
    s_rec["task_type"] = Slot("task_type", "管缆巡检", status="valid")
    s_rec["task_type_key"] = Slot("task_type_key", "pipeline_inspection", status="valid")
    dm_rec.slot_store.commit_transaction(s_rec, [], request_id="seed-rec")
    dm_rec._rebuild_cache(commit_derived=False)
    dm_rec.conversation_history.extend([
        {"role": "user", "content": "观察级深海机器人和AUV哪个更合适？"},
        {"role": "assistant", "content": "根据当前任务能力约束，我明确推荐观察级深海机器人。"},
    ])
    llm_rec.queue_plan(make_plan("WRITE"))
    llm_rec.queue_extraction(extraction_result(slot_candidate("equipment_family", "观察级深海机器人", raw_value="确认")))
    rec_reply = dm_rec.process("确认", request_id="confirm-rec")
    assert dm_rec.task_state.get("equipment_family") == "观察级深海机器人"
    assert "观察级深海机器人" in rec_reply


def test_i03_depth_keep_info_creation_oilfield_c004_auv_and_config_updated_at():
    kb = KnowledgeBase()
    # I03-R1..R3-T05: 其他信息不变 must be recognized
    assert depth_decision.keeps_other_fields("其他信息不变")
    assert depth_decision.instruction("水深改为340米，其他信息不变。") is not None
    from src.parameter_intent import decide_parameters
    from src.coord_parser import RouteEdit
    schema = {f["key"]: f for f in kb.task_schemas["task_templates"]["pipeline_inspection"]["output_schema"]["normal"]}
    pdec = decide_parameters(
        "水深改为340米，其他信息不变。", schema, kb, active=True, whole=True,
        form_task=None, route_edit=RouteEdit(), device_order=False, tool_order=False, context_write=False, protected=False,
    )
    assert pdec.write and not pdec.hold and "water_depth" in pdec.fields

    # I03-R12-T02: creation oilfield extraction
    linker = oilfield_linker.OilfieldEntityLinker(kb.environment, kb.constraints)
    assert linker.extract_creation_oilfield("在陆丰14-8油田创建采油树控制面板插入任务。") == {"oilfield_name": "陆丰14-8油田"}
    assert linker.extract_creation_oilfield("在流花11-1油田新建管缆巡检任务。") == {"oilfield_name": "流花11-1油田"}

    # I03-R13-T02: C004 wording must say AUV for AUV 324CC
    validator = TaskValidator(kb)
    auv = kb.get_rov("水下无人自主航行器 324CC")
    v = validator._check_one(
        next(c for c in kb.constraints if c["id"] == "C004"),
        "depth_vs_rov_limit",
        {"task_type_key": "pipeline_inspection", "equipment_type": auv["full_name"]},
        auv, 1001, None, None, purpose="preview",
    )
    assert v is not None and "AUV" in v.message and "ROV" not in v.message

    # I03-R14: updated_at reflects static config mtime, never live datetime.now()
    ev1 = kb.execute_typed_query("ENVIRONMENT_QUERY", "流花11-1油田")
    ev2 = kb.execute_typed_query("ENVIRONMENT_QUERY", "流花11-1油田")
    assert ev1["updated_at"] == kb.config_updated_at == ev2["updated_at"]

    # I03-R7-T01: dual-oilfield query routed out of TOOL_QUERY and returns both oilfields
    ev_dual = kb.execute_typed_query("TOOL_QUERY", "流花11-1油田和陆丰14-8油田的参考水深分别是多少？")
    assert ev_dual["query_type"] == "ENVIRONMENT_QUERY"
    names = {item["oil_field"]["name"] for item in ev_dual["results"] if item.get("category") == "oil_field_details"}
    assert {"流花11-1油田", "陆丰14-8油田"} <= names


def test_i03_t06_oilfield_catalogue_mismatch_reroutes_in_dm():
    dm, llm = _make_dm(plan=make_plan("READ", query_intent="TOOL_QUERY", subject_type="environment", subject_text="油田"), reply="已收录流花11-1油田、陆丰14-8油田等。")
    reply = dm.process("系统已收录哪些油田？请给出一个南海油田名称和对应的经纬度。", request_id="t06")
    assert "你想查看可创建的任务" not in reply
    assert "流花" in reply or "陆丰" in reply


def test_i05_markdown_cleaning_and_prompt_rule():
    from src.prompts import KNOWLEDGE_RESPONDER_SYSTEM
    assert "**" in KNOWLEDGE_RESPONDER_SYSTEM
    raw = "## 流花11-1油田\n- **参考水深**：300米\n- **海床类型**：软底"
    cleaned = _clean_markdown_markers(raw)
    assert "**" not in cleaned and "## " not in cleaned
    assert "参考水深：300米" in cleaned and "流花11-1油田" in cleaned


def test_i06_capability_scope_and_workflow_not_overwritten():
    kb = KnowledgeBase()
    dm, llm = _make_dm(plan=make_plan("READ", query_intent="TOOL_QUERY"))
    cap = dm.process("除了查资料，你能帮我收集作业参数、检查准入并发布任务吗？请只介绍能力。", request_id="i06-t02")
    assert "知识与状态查询" in cap and "任务创建与准入" in cap and "可搭载的工具" not in cap

    steps = dm.process("我想了解你的业务范围，创建任务和发布分别要经过哪些步骤？", request_id="i06-t03")
    assert "创建任务" in steps and "准入校验" in steps and "确认发布" in steps
    assert steps != "当前没有任务草稿。"

    # read_state_fallback must not clobber workflow explanations with empty draft
    assert read_state_fallback("业务流程需经过参数收集、准入校验，已填写的参数在确认后发布。", {}, False) is None
    assert read_state_fallback("已为您创建任务草稿。", {}, False) == "当前没有任务草稿。"


def test_i08_i10_telemetry_clock_race_and_aging_and_nl_recheck():
    tz = get_business_timezone()
    t0 = datetime.now(tz)
    t_future = t0 + timedelta(milliseconds=250)
    with evaluate_turn_at(t0):
        # Even if turn ref clock is frozen at t0, telemetry clock tracks live clock >= t0
        assert get_telemetry_clock() >= t0
        assert get_current_datetime() == t0

    kb = KnowledgeBase()
    dm, _ = _make_dm(kb)
    seed_complete_valid_pipeline_task(dm, kb)
    dm.phase = "confirming"
    limits = observation_age_limits(kb.constraints)
    old_ts = (datetime.now(tz) - timedelta(seconds=limits["environment"] + 120)).isoformat()
    unit_id = dm.task_state["equipment_unit_id"]
    stale_state = {
        "current_speed": 0.2,
        "is_online": True,
        "is_busy": False,
        OBSERVATIONS: {
            "current_speed": {"source": "sim", "quality": "good", "observed_at": old_ts, "received_at": old_ts},
            "is_online": {"source": "sim", "quality": "good", "observed_at": old_ts, "received_at": old_ts},
            "is_busy": {"source": "sim", "quality": "good", "observed_at": old_ts, "received_at": old_ts},
        },
    }
    class _StubRes:
        overall_status = "valid"
        status = "valid"
        violations = []
        checks = {"C019": "passed", "C032": "passed"}
        purpose = "preview"
        validation_version = 1
        state_snapshot = {"unit_id": unit_id, "state_version": 1, "updated_at": old_ts, "state": stale_state}
    dm.slot_store.validation_result = _StubRes()
    with system_clock_scope(True):
        ui = build_frontend_ui_state(dm)
    assert ui["constraint_state"]["telemetry_freshness"]["usable"] is False
    assert ui["constraint_state"]["telemetry_freshness"]["status"] == "stale"
    assert ui["actions"]["can_publish"] is False and ui["actions"]["can_confirm"] is False


def test_i09_equipment_class_visible_localized_and_equipment_name_present():
    kb = KnowledgeBase()
    dm, _ = _make_dm(kb)
    dm.slot_store.init_task_slots(dm.builder.get_schema("pipeline_inspection", "normal"))
    slots = dm.slot_store.clone_slots()
    slots["task_type_key"] = Slot("task_type_key", "pipeline_inspection", status="valid")
    slots["task_type"] = Slot("task_type", "管缆巡检", status="valid")
    slots["equipment_class"] = Slot("equipment_class", "observation_rov", status="valid")
    slots["equipment_name"] = Slot("equipment_name", "观察级深海机器人75HP-001", status="valid")
    dm.slot_store.commit_transaction(slots, [], request_id="seed-i09")
    dm._rebuild_cache()
    ui_slots = {s["key"]: s for s in build_frontend_ui_state(dm)["slots"]}
    assert "equipment_class" in ui_slots
    assert ui_slots["equipment_class"]["display_value"] == "观察级ROV"
    assert "equipment_name" in ui_slots
    assert ui_slots["equipment_name"]["display_value"] == "观察级深海机器人75HP-001"


def test_i11_and_t18_time_decisions_after_rejected_dual_edit():
    now = datetime(2026, 12, 30, 22, 0, tzinfo=get_business_timezone())
    state = {"start_time": "2026-12-30T23:10:00", "end_time": "2026-12-31T01:10:00"}
    assert time_decision.standalone_edit("只把开始时间提前25分钟，结束时间不变。")
    dec = time_decision.decide("只把开始时间提前25分钟，结束时间不变。", state, now)
    assert dec and dec.operation == "shift_start"
    assert {c["canonical_key"]: c["normalized_value"] for c in dec.candidates} == {"start_time": "2026-12-30T22:45:00"}

    # Reconciling shift_start clears a seconds=0 review when valid end_time exists
    slots = {"start_time": Slot("start_time", "2026-12-30T22:45:00", status="valid"),
             "end_time": Slot("end_time", "2026-12-31T01:10:00", status="valid")}
    orig = {"start_time": Slot("start_time", state["start_time"], status="valid"),
            "end_time": Slot("end_time", state["end_time"], status="valid")}
    updates = {"start_time": "2026-12-30T22:45:00"}
    issues = []
    res = time_decision.reconcile(dec, {"kind": time_decision.REVIEW, "message": "err", "seconds": 0}, slots, orig, updates, issues)
    assert res is None and not issues

    # 首测 T18: anchor start + relative shift end
    dec18 = time_decision.decide("开始时间保持23:15，结束时间往后延25分钟。", state, now)
    assert dec18 and dec18.operation == "set_window" and not dec18.issue
    got18 = {c["canonical_key"]: c["normalized_value"] for c in dec18.candidates}
    assert got18 == {"start_time": "2026-12-30T23:15:00", "end_time": "2026-12-31T01:35:00"}


def test_i12_robot_recommendation_and_depth_filter():
    kb = KnowledgeBase()
    dm, _ = _make_dm(kb, plan=make_plan("READ", query_intent="TOOL_QUERY"))
    r1 = dm.process("推荐一款管缆巡检首选机器人，并说明依据。", request_id="i12-t01")
    assert "可搭载的工具" not in r1 and "管缆巡检" in r1 and "水下无人自主航行器 324CC" in r1
    r2 = dm.process("650米水深下哪款机器人适用，按最大工作水深筛选。", request_id="i12-t02")
    assert "可搭载的工具" not in r2 and "324CC" in r2 and "1000" in r2


def test_i13_field_anomaly_pauses_publish_and_clears_explicitly():
    kb = KnowledgeBase()
    dm, _ = _make_dm(kb)
    seed_complete_valid_pipeline_task(dm, kb)
    dm.phase = "confirming"
    assert publication_token(dm, "s1") is not None
    reply = dm.process("现场报告水流速度为3.5米每秒，机器人推进器异常，请复核准入。", request_id="i13-anom")
    assert "冲突" in reply and "暂挂" in reply and "传感器" in reply
    assert publication_token(dm, "s1") is None
    ui = build_frontend_ui_state(dm)
    assert ui["actions"]["can_publish"] is False and ui["actions"]["can_confirm"] is False
    # Verify clearing restores ability to proceed after confirmation
    clear_reply = dm.process("已核实以实时遥测为准", request_id="i13-clear")
    assert "解除" in clear_reply
    assert dm._field_anomaly_report is None


def test_i14_and_t41_oilfield_default_coords_and_custom_preservation():
    kb = KnowledgeBase()
    linker = oilfield_linker.OilfieldEntityLinker(kb.environment, kb.constraints)
    area = linker.explicit_area("作业地点改到陆丰14-8油田，使用该油田的默认坐标。")
    assert area == {"oilfield_name": "陆丰14-8油田"}
    assert oilfield_linker.requests_default_coordinates("作业地点改到陆丰14-8油田，使用该油田的默认坐标。")

    dm, _ = _make_dm(kb)
    dm.slot_store.init_task_slots(dm.builder.get_schema("tree_valve_operation", "normal"))
    slots = dm.slot_store.clone_slots()
    slots["task_type_key"] = Slot("task_type_key", "tree_valve_operation", status="valid")
    slots["oilfield_name"] = Slot("oilfield_name", "蓝鲸测试区A", status="valid", source="user_input")
    slots["oilfield_coordinates"] = Slot("oilfield_coordinates", {"lat": 20.77, "lon": 115.66}, status="valid", source="user_input")
    dm.slot_store.commit_transaction(slots, [], request_id="seed-custom")
    dm._rebuild_cache()
    new_slots = dm.slot_store.clone_slots()
    linked = dm._link_oilfield_update_in_transaction(
        {"oilfield_name": "陆丰14-8油田"}, new_slots,
        user_message="作业地点改到陆丰14-8油田，使用该油田的默认坐标。",
    )
    assert linked["oilfield_name"] == "陆丰14-8油田"
    assert linked["oilfield_coordinates"] != {"lat": 20.77, "lon": 115.66}
    assert new_slots["oilfield_coordinates"].source == "oilfield_default"

    # Custom name + explicit coords inside lufeng bbox must preserve custom name
    custom_slots = dm.slot_store.clone_slots()
    custom_linked = dm._link_oilfield_update_in_transaction(
        {"oilfield_name": "蓝鲸测试区B", "oilfield_coordinates": {"lat": 21.652, "lon": 116.182}},
        custom_slots, user_message="油田名称蓝鲸测试区B，坐标(21.652, 116.182)",
    )
    assert custom_linked["oilfield_name"] == "蓝鲸测试区B"


def test_i15_task_status_reports_start_point_unit_and_depth():
    kb = KnowledgeBase()
    dm, llm = _make_dm(kb, plan={**make_plan("READ", query_intent="TASK_STATUS", subject_type="task", relation="status"), "read_segments": [1]})
    seed_complete_valid_pipeline_task(dm, kb)
    reply = dm.process("当前任务的起点、机号和水深分别是多少？", request_id="i15-status")
    assert "水深" in reply and ("起点" in reply or "起始点" in reply) and "编号" in reply and "internal_id" not in reply
    assert dm.task_state["equipment_unit_id"] in reply


def test_i16_filter_reply_skips_llm_when_no_sensitive_terms():
    client = LLMClient(None, None)
    client.llm = MagicMock()
    client.generate_text = MagicMock(side_effect=AssertionError("LLM must not be called for clean reply"))
    out = client.filter_reply("好的，已将作业水深设置为 300 米。")
    assert out == "好的，已将作业水深设置为 300 米。"


def test_i17_cable_request_accepts_xinjian():
    assert key_field_evidence.cable_request("新建海底油气管道巡检任务") == ("海底油气管道", "管缆巡检")


def test_i18_onboard_query_and_single_channel_replacement():
    kb = KnowledgeBase()
    dm, llm = _make_dm(kb)
    seed_complete_valid_pipeline_task(dm, kb)
    # Use OBSROV-75-001 which has onboard 单目水下成像系统 and supported 双目水下成像系统
    slots = dm.slot_store.clone_slots()
    slots["equipment_family"] = Slot("equipment_family", "观察级深海机器人", status="valid")
    slots["equipment_type"] = Slot("equipment_type", "观察级深海机器人 75HP", status="valid")
    slots["equipment_unit_id"] = Slot("equipment_unit_id", "OBSROV-75-001", status="valid")
    slots["payload"] = Slot("payload", [], status="valid")
    dm.slot_store.commit_transaction(slots, [], request_id="seed-obs75")
    dm._rebuild_cache()
    dm.phase = "collecting"

    # Query onboard & optional payloads
    llm.queue_plan(make_plan("READ", query_intent="TOOL_QUERY"))
    q_reply = dm.process("当前已搭载哪些固有载荷，哪些是需要增配的选装载荷？", request_id="i18-q")
    assert "单目水下成像系统" in q_reply and "双目水下成像系统" in q_reply and "当前携带工具：无" not in q_reply

    # Replace onboard 单目 with supported 双目
    llm.queue_plan(make_plan("WRITE"))
    r_reply = dm.process("把原装单目水下成像系统替换成双目水下成像系统。", request_id="i18-swap")
    assert "双目水下成像系统" in dm.task_state["payload"]
    assert "替换" in r_reply
    ui = build_frontend_ui_state(dm)
    p_slot = next(s for s in ui["slots"] if s["key"] == "payload")
    assert "双目水下成像系统" in p_slot["onboard_payload_groups"]["Visual_sensor"]
    assert "单目水下成像系统" not in p_slot["onboard_payload_groups"]["Visual_sensor"]
    assert "云台摄像机" in p_slot["onboard_payload_groups"]["Visual_sensor"]
    assert "单目水下成像系统" in p_slot["base_onboard_payload_groups"]["Visual_sensor"]
    assert p_slot["payload_replacements"] == [{
        "group": "Visual_sensor", "replaced": ["单目水下成像系统"], "replacement": "双目水下成像系统",
    }]

    # Non-replaceable onboard sensor must still be rejected
    robot = kb.get_rov("观察级深海机器人 75HP")
    field = {
        "allowed_values": robot["supported_payloads"],
        "onboard_payloads": robot["onboard_payloads"],
        "onboard_payload_groups": robot["onboard_payload_groups"],
        "payload_groups": robot["payload_groups"],
    }
    req_bad = payload_editor.parse_request("把DVL测速系统替换成双目水下成像系统", kb.assets["payload_catalog"])
    with pytest.raises(payload_editor.InvalidEdit):
        payload_editor.evaluate(req_bad.edits, [], field, kb.assets["payload_catalog"])


def test_i19_colloquial_duration_and_rated_unit():
    assert duration_parser.parse_duration_spec("干俩钟头").total_seconds == 7200.0
    now = datetime(2026, 12, 30, 10, 0, tzinfo=get_business_timezone())
    dec = time_decision.decide("明天上午9点开始，干俩钟头", {}, now)
    assert dec and not dec.issue
    got = {c["canonical_key"]: c["normalized_value"] for c in dec.candidates}
    assert got == {"start_time": "2026-12-31T09:00:00", "end_time": "2026-12-31T11:00:00"}

    kb = KnowledgeBase()
    units, _, _, _ = device_authorization.named_devices(["就用观察级75HP一号机。"], kb)
    assert units == {"OBSROV-75-001"}


def test_i20_multi_clause_selector_request():
    assert payload_editor.requests_selector("修改载荷，我想重新选择。")
    assert payload_editor.requests_selector("修改载荷")
    assert not payload_editor.requests_selector("不要修改载荷，我想保留。")
    assert not payload_editor.requests_selector("把侧扫声呐去掉")


def test_i01_e2e_clarification_series_selection_and_t61_mismatch():
    kb = KnowledgeBase()
    dm, llm = _make_dm(kb)
    dm.slot_store.init_task_slots(dm.builder.get_schema("pipeline_inspection", "normal"))
    slots = dm.slot_store.clone_slots()
    slots["task_type"] = Slot("task_type", "管缆巡检", status="valid")
    slots["task_type_key"] = Slot("task_type_key", "pipeline_inspection", status="valid")
    dm.slot_store.commit_transaction(slots, [], request_id="seed-i01")
    dm._rebuild_cache(commit_derived=False)

    # I01-T02: "观察级ROV" clarifies the 2 observation series and notes the 3rd worksheet series
    llm.queue_plan(make_plan("WRITE"))
    r_t02 = dm.process("观察级ROV", request_id="i01-t02")
    assert "轻型工作级深海机器人" in r_t02 and "观察级深海机器人" in r_t02
    assert "水下无人自主航行器" in r_t02

    # I01-T03: multi-field utterance with "系列" suffix writes equipment_family + depth + coords
    llm.queue_plan(make_plan("WRITE"))
    llm.queue_extraction(extraction_result(slot_candidate("water_depth", 300.0, raw_key="工作水深", raw_value="300米")))
    r_t03 = dm.process(
        "选观察级深海机器人系列，工作水深300米，起点东经115.2度北纬20.1度，终点东经115.25度北纬20.15度。",
        request_id="i01-t03",
    )
    assert dm.task_state.get("equipment_family") == "观察级深海机器人"
    assert dm.task_state.get("water_depth") == 300.0
    assert dm.task_state.get("start_point") == {"lat": 20.1, "lon": 115.2}
    assert dm.task_state.get("end_point") == {"lat": 20.15, "lon": 115.25}
    assert "300" in r_t03

    # 首测 T61: incompatible unit with trailing action clause must trigger mismatch, not generic hold
    llm.queue_plan(make_plan("WRITE"))
    r_t61 = dm.process("使用金牛座一号机巡检这条管道。", request_id="i01-t61")
    assert "CRAWLER-1600-001" in r_t61 or "履带式" in r_t61
    assert "不支持" in r_t61 or "不匹配" in r_t61 or "无法" in r_t61
    assert dm.task_state.get("equipment_unit_id") != "CRAWLER-1600-001"


def test_i03_tool_query_with_depth_and_sync_time_routes_to_device_capability():
    kb = KnowledgeBase()
    ev = kb.execute_typed_query(
        "TOOL_QUERY",
        "请只查询 OBSROV-75-001 的型号、最大作业水深、自带载荷、可选载荷以及设备目录最后同步时间。",
    )
    assert ev["found"] is True
    assert ev["query_type"] == "DEVICE_CAPABILITY"
    assert ev.get("updated_at") == kb.config_updated_at
    assert any(item.get("max_depth_m") == 600 for item in ev.get("results", []) if isinstance(item, dict))


def test_i05_status_query_strips_markdown_markers():
    kb = KnowledgeBase()
    dm, llm = _make_dm(kb)
    seed_complete_valid_pipeline_task(dm, kb)
    llm.queue_plan(make_plan("READ", query_intent="ENVIRONMENT_STATUS", subject_type="environment", relation="status"))
    llm.replies.append("**当前状态**：流速 **0.2 m/s**，## 正常。")
    reply = dm.process("当前海流流速状态如何？", request_id="i05-status")
    assert "**" not in reply
    assert "## " not in reply


def test_i08_nl_recheck_phrase_and_definitional_guard():
    kb = KnowledgeBase()
    dm, llm = _make_dm(kb)
    seed_complete_valid_pipeline_task(dm, kb)
    dm.phase = "confirming"
    dm._recheck_draft = MagicMock(return_value="已完成约束复核。")

    # I08-R1-T04: "请检查本任务最近的环境数据时间和机器人状态" must trigger recheck
    r_recheck = dm.process("请检查本任务最近的环境数据时间和机器人状态", request_id="i08-r1-t04")
    assert r_recheck == "已完成约束复核。"
    dm._recheck_draft.assert_called_once()

    # Definitional read query must NOT trigger _recheck_draft
    dm._recheck_draft.reset_mock()
    llm.queue_plan(make_plan("READ", query_intent="KNOWLEDGE_QA"))
    llm.replies.append("观测数据时效指实时遥测采样允许的最大时间间隔。")
    r_def = dm.process("什么是观测数据时效，最近的环境数据时间要求是多少？", request_id="i08-def")
    dm._recheck_draft.assert_not_called()
    assert "时效" in r_def


def test_i11_shift_end_recovers_after_seconds_zero_review():
    now = datetime(2026, 12, 30, 22, 0, tzinfo=get_business_timezone())
    state = {"start_time": "2026-12-30T23:10:00", "end_time": "2026-12-31T01:10:00"}
    dec = time_decision.decide("只把结束时间延后25分钟，开始时间不变。", state, now)
    assert dec and dec.operation == "shift_end"
    got = {c["canonical_key"]: c["normalized_value"] for c in dec.candidates}
    assert got == {"end_time": "2026-12-31T01:35:00"}

    slots = {
        "start_time": Slot("start_time", state["start_time"], status="valid"),
        "end_time": Slot("end_time", "2026-12-31T01:35:00", status="valid"),
    }
    orig = {
        "start_time": Slot("start_time", state["start_time"], status="valid"),
        "end_time": Slot("end_time", state["end_time"], status="valid"),
    }
    issues = []
    res = time_decision.reconcile(
        dec, {"kind": time_decision.REVIEW, "message": "err", "seconds": 0},
        slots, orig, {"end_time": "2026-12-31T01:35:00"}, issues,
    )
    assert res is None and not issues


def test_i12_t02_depth_filter_and_localized_task_label():
    kb = KnowledgeBase()
    dm, _ = _make_dm(kb, plan=make_plan("READ", query_intent="TOOL_QUERY"))
    reply = dm.process("需要在650米水深做管缆巡检，可以用哪款机器人？请按最大工作水深筛选。", request_id="i12-t02-e2e")
    assert "pipeline_inspection" not in reply
    assert "管缆巡检" in reply
    assert "水下无人自主航行器 324CC" in reply and "1000" in reply
    assert "75HP" not in reply and "150HP" not in reply


def test_i13_publish_block_non_numeric_velocity_and_blocked_clear_anomaly(tmp_path):
    kb = KnowledgeBase()
    state_file = tmp_path / "state.yaml"
    state_file.write_text("robots: {}\n", encoding="utf-8")
    kb.state_info.state_file = state_file
    dm, _ = _make_dm(kb)
    seed_complete_valid_pipeline_task(dm, kb)
    unit_id = dm.task_state["equipment_unit_id"]
    kb.state_info.set_status(unit_id, {
        "current_velocity": 0.25,
        "is_online": True,
        "is_busy": False,
        "thruster_status": "normal",
    })
    dm.phase = "confirming"

    # Non-numeric velocity warning must trigger anomaly pause and read current_velocity
    r_anom = dm.process("现场报告水流速度过大，请复核准入。", request_id="i13-nonnum")
    assert "0.25" in r_anom and "暂挂" in r_anom
    assert dm._field_anomaly_report is not None

    # Publish confirmation in chat while anomaly active must politely refuse
    r_pub = dm.process("确认发布当前任务。", request_id="i13-pub-blocked")
    assert "暂挂" in r_pub and dm.phase != "done"

    # Make live telemetry violate current_speed (> 1.5 m/s) before clearing anomaly
    kb.state_info.set_status(unit_id, {
        "current_velocity": 2.4,
        "current_speed": 2.4,
        "is_online": True,
        "is_busy": False,
    })
    r_clear = dm.process("已核实以实时遥测为准", request_id="i13-clear-blocked")
    assert dm._field_anomaly_report is None
    assert "解除" in r_clear
    assert dm.phase in ("blocked_hard", "blocked_soft")
    assert "约束" in r_clear or "流速" in r_clear or "警告" in r_clear


def test_i14_standalone_default_coordinates_catalog_and_custom():
    kb = KnowledgeBase()
    dm, _ = _make_dm(kb)
    dm.slot_store.init_task_slots(dm.builder.get_schema("tree_valve_operation", "normal"))
    slots = dm.slot_store.clone_slots()
    slots["task_type_key"] = Slot("task_type_key", "tree_valve_operation", status="valid")
    slots["task_type"] = Slot("task_type", "采油树控制面板插入", status="valid")
    slots["oilfield_name"] = Slot("oilfield_name", "陆丰14-8油田", status="valid")
    slots["oilfield_entity_id"] = Slot("oilfield_entity_id", "lufeng_14_8", status="valid")
    slots["oilfield_coordinates"] = Slot("oilfield_coordinates", {"lat": 21.652, "lon": 116.182}, status="valid", source="user_input")
    dm.slot_store.commit_transaction(slots, [], request_id="seed-cat")
    dm._rebuild_cache(commit_derived=False)

    dm.process("使用默认坐标", request_id="i14-cat-default")
    assert dm.slot_store.slots["oilfield_coordinates"].source == "oilfield_default"
    assert dm.task_state["oilfield_coordinates"] != {"lat": 21.652, "lon": 116.182}

    # Custom area with no oilfield_entity_id must explain there are no catalog default coordinates
    dm2, _ = _make_dm(kb)
    dm2.slot_store.init_task_slots(dm2.builder.get_schema("tree_valve_operation", "normal"))
    s2 = dm2.slot_store.clone_slots()
    s2["task_type_key"] = Slot("task_type_key", "tree_valve_operation", status="valid")
    s2["task_type"] = Slot("task_type", "采油树控制面板插入", status="valid")
    s2["oilfield_name"] = Slot("oilfield_name", "蓝鲸测试区A", status="valid", source="user_input")
    s2["oilfield_coordinates"] = Slot("oilfield_coordinates", {"lat": 20.77, "lon": 115.66}, status="valid", source="user_input")
    dm2.slot_store.commit_transaction(s2, [], request_id="seed-custom-a")
    dm2._rebuild_cache(commit_derived=False)
    r_custom = dm2.process("使用默认坐标", request_id="i14-custom-default")
    assert "蓝鲸测试区A" in r_custom and "自定义区域" in r_custom
    assert dm2.task_state["oilfield_coordinates"] == {"lat": 20.77, "lon": 115.66}


def test_i18_no_draft_cross_robot_query_and_default_prefix_strip():
    kb = KnowledgeBase()
    dm, _ = _make_dm(kb)
    # Without any draft, asking onboard payloads of a named robot returns format_onboard_summary
    r_nodraft = dm.process("观察级深海机器人 75HP 自带哪些固有载荷，哪些是选装载荷？", request_id="i18-nodraft")
    assert "观察级深海机器人 75HP" in r_nodraft
    assert "单目水下成像系统" in r_nodraft and "双目水下成像系统" in r_nodraft

    # With an active draft bound to 150HP, asking about 75HP queries 75HP without leaking 150HP tools
    seed_complete_valid_pipeline_task(dm, kb)
    r_cross = dm.process("观察级深海机器人 75HP 原装固有载荷有哪些？", request_id="i18-cross")
    assert "观察级深海机器人 75HP" in r_cross
    assert "单目水下成像系统" in r_cross

    # "默认的单目水下成像系统" must strip "默认的" cleanly
    req = payload_editor.parse_request("把默认的单目水下成像系统替换成双目水下成像系统", kb.assets["payload_catalog"])
    assert len(req.edits) == 1 and req.edits[0].targets == ("单目水下成像系统",)


def test_i19_work_class_rated_unit_alias():
    kb = KnowledgeBase()
    units, _, _, _ = device_authorization.named_devices(["使用工作级250HP一号机。"], kb)
    assert units == {"WROV-250-001"}


def test_i14_r22_t03_switch_from_custom_area_and_clear_custom_coords():
    msg = "改到陆丰14-8油田，请清除上一个地点的自定义坐标，重新从油田目录加载默认经纬度。"
    assert oilfield_linker.requests_default_coordinates(msg) is True

    kb = KnowledgeBase()
    dm, llm = _make_dm(kb)
    dm.slot_store.init_task_slots(dm.builder.get_schema("tree_valve_operation", "normal"))
    slots = dm.slot_store.clone_slots()
    slots["task_type_key"] = Slot("task_type_key", "tree_valve_operation", status="valid")
    slots["task_type"] = Slot("task_type", "采油树控制面板插入", status="valid")
    slots["oilfield_name"] = Slot("oilfield_name", "蓝鲸测试区A", status="valid", source="user_input")
    slots["oilfield_coordinates"] = Slot("oilfield_coordinates", {"lat": 20.77, "lon": 115.66}, status="valid", source="user_input")
    dm.slot_store.commit_transaction(slots, [], request_id="seed-r22")
    dm._rebuild_cache(commit_derived=False)

    llm.queue_plan(make_plan("WRITE"))
    llm.queue_extraction(extraction_result(
        slot_candidate("oilfield_name", "陆丰14-8油田", raw_key="油田名称", raw_value="陆丰14-8油田"),
    ))
    dm.process(msg, request_id="i14-r22-t03")

    assert dm.task_state.get("oilfield_name") == "陆丰14-8油田"
    assert dm.task_state.get("oilfield_entity_id") == "lufeng_14_8"
    assert dm.task_state.get("oilfield_coordinates") == {"lat": 21.655, "lon": 116.185}
    assert dm.slot_store.slots["oilfield_coordinates"].source == "oilfield_default"
    val_res = getattr(dm.slot_store, "validation_result", None)
    v_codes = [getattr(v, "constraint_id", None) for v in (getattr(val_res, "violations", None) or [])]
    assert "C028" not in v_codes


def test_i05_r1_t02_device_class_evidence_includes_models_and_registered_unit_ids():
    kb = KnowledgeBase()
    dm, llm = _make_dm(kb)
    llm.queue_plan(make_plan(
        "READ",
        query_intent="DEVICE_CAPABILITY",
        subject_type="device_class",
        subject_text="观察级ROV",
        relation="describe",
        source_policy="project_kb",
    ))
    llm.replies.append("观察级ROV包括轻型工作级深海机器人 150HP（LROV-150-001、LROV-150-002）和观察级深海机器人 75HP（OBSROV-75-001）。")
    dm.process("观察级ROV包含哪些型号及在册单机？", request_id="i05-r1-t02")

    assert len(llm.chat_calls) == 1
    prompt_text = "\n".join(str(m.get("content", "")) for m in llm.chat_calls[0])
    assert '"models"' in prompt_text
    assert '"registered_unit_ids"' in prompt_text
    for unit_id in ("LROV-150-001", "LROV-150-002", "OBSROV-75-001"):
        assert unit_id in prompt_text


def test_i03_r13_t01_knowledge_responder_prompt_requires_verbatim_unit_ids():
    from src.prompts import KNOWLEDGE_RESPONDER_SYSTEM

    assert "unit_id" in KNOWLEDGE_RESPONDER_SYSTEM
    assert "unit_ids" in KNOWLEDGE_RESPONDER_SYSTEM
    assert "registered_unit_ids" in KNOWLEDGE_RESPONDER_SYSTEM
    assert "display_name" in KNOWLEDGE_RESPONDER_SYSTEM


def test_web_backend_draft_changed_409_includes_session_id():
    import web_backend

    with web_backend.app.app_context():
        resp, status = web_backend._draft_changed("sess-409-test")
    assert status == 409
    body = resp.get_json()
    assert body["error"] == "DraftVersionChanged"
    assert body["session_id"] == "sess-409-test"
