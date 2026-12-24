"""Independent catalogue lookups, including follow-ups while a draft is open."""
from pathlib import Path

import pytest
import yaml

from regression.seagent1.test_knowledge_isolation import ask, inspection, kb  # noqa: F401
from src.knowledge_query_service import catalogue_answer, locked_catalogue_answer, read_turn
from src.query_context import Scope, task_history
from tests.interaction_plan_support import make_plan
from tests.test_trial_intent_decisions import manager, restored

CONFIG = Path(__file__).resolve().parents[2] / "config"
ASSETS = yaml.safe_load((CONFIG / "assets.yaml").read_text())
MODELS = yaml.safe_load((CONFIG / "robot_fleet.yaml").read_text())["model_variants"]


def asset_cases():
    aliases = {}
    for item in [*ASSETS["payload_catalog"].values(), *ASSETS["cable_types"]]:
        name = item.get("name") or item["label"]
        for term in [name, *item.get("aliases", [])]:
            aliases.setdefault(term, {})[name] = item.get("description") or item["purpose"]
    return aliases


@pytest.mark.parametrize("term,expected", asset_cases().items())
def test_whole_registered_names_and_aliases(kb, term, expected):
    for text in (f"什么是{term}？", f"{term}是干嘛的？"):
        turn = read_turn(kb, text, selected="SPECIAL-600-001", task_key="pipeline_burial")
        assert turn and not turn.edit and not turn.hold, text
        query, = turn.queries
        assert query.scope == Scope.CATALOG
        reply = catalogue_answer(kb, query)
        assert all(name in reply for name in expected), reply
        if len(expected) > 1:
            assert "请明确" in reply and not turn.subject
        else:
            assert next(iter(expected.values())) in reply


@pytest.mark.parametrize("phase", ["collecting", "confirming", "blocked_hard", "blocked_soft", "done", "rejected"])
@pytest.mark.parametrize("op", ["READ", "WRITE", "CONTROL", "CLARIFY"])
def test_draft_independent_facts_and_continuations(inspection, phase, op):
    dm = restored(inspection)
    dm.phase = phase
    dm.llm.default_plan = make_plan(op)
    assert "600HP" in ask(dm, "什么是凤凰座？")
    assert "600 HP" in ask(dm, "那它的功率呢？")
    assert "1600 HP" in ask(dm, "那金牛座呢？")
    assert "32000 千克" in ask(dm, "重量呢")
    assert "侧扫声呐系统" in ask(dm, "能带什么工具？")
    assert "固有" in ask(dm, "它自带前视声呐吗？")
    assert "多普勒" in ask(dm, "请问，什么是 DVL？")
    assert "底锁测速" in ask(dm, "它有什么用途？")
    assert "305 米" in ask(dm, "介绍一下流花11-1油田")
    assert "115.73" in ask(dm, "它的坐标是多少？")
    assert "305 米" in ask(dm, "那水深呢？")
    assert "75HP" in ask(dm, "当前任务的机器人是什么？")
    assert not dm.llm.chat_calls


@pytest.mark.parametrize("tool", ["多波束声呐系统", "液压飞线插拔工具", "前视声呐系统", "单目水下成像系统", "合成孔径声呐"])
def test_reverse_lookup_never_filters_to_active_job(inspection, tool):
    dm = restored(inspection)
    result = ask(dm, f"哪些机器人支持{tool}？")
    for model in MODELS.values():
        params = model["hard_params"]
        expected = any(tool in (items or []) for key in ("onboard_payloads", "supported_payloads")
                       for items in params[key].values())
        assert (model["full_name"] in result) == expected, result
    assert "请" in ask(dm, "它的功率是多少？")


def test_optional_fixed_absent_and_current_device(inspection):
    dm = restored(inspection)
    reply = ask(dm, "凤凰座能搭载侧扫声纳吗？")
    assert "600HP" in reply and "选配" in reply and "侧扫声呐系统" in reply
    assert "固有" in ask(dm, "凤凰座能带前视声呐吗")
    assert "未列出" in ask(dm, "凤凰座能带液压飞线插拔工具吗")
    reply = ask(dm, "当前任务的机器人可以携带激光标尺吗？")
    assert "OBSROV-75-001" in reply and "选配" in reply
    assert "请" in ask(manager(dm.kb), "当前机器人能带激光标尺吗？")


def test_compare_and_topic_switch_after_restore(inspection):
    dm = restored(inspection)
    reply = ask(dm, "多波束声呐和侧扫声呐有什么区别？")
    assert "条带式" in reply and "海底两侧" in reply
    assert "请" in ask(dm, "它的用途是什么？")
    assert "侧扫声呐系统" in ask(dm, "介绍一下侧扫声呐")
    dm = restored(dm)
    assert "海底扫测" in ask(dm, "有什么用？")
    assert "光信号" in ask(dm, "光纤通信缆是什么")
    assert "传输电力" in ask(dm, "那电力电缆呢？")
    reply = ask(dm, "什么是凤凰座？功率呢？")
    assert "600HP" in reply and "600 HP" in reply
    assert "600 HP" in ask(restored(dm), "功率呢？")
    assert "侧扫声呐" not in str(task_history(dm.conversation_history))


def test_catalogue_mixed_edit_is_scoped_and_controls_are_held(inspection):
    dm = restored(inspection)
    result = dm.process("水深改为350米，什么是侧扫声呐？")
    assert dm.task_state["water_depth"] == 350 and "海底两侧" in result
    assert dm.llm.extract_calls[-1][-1]["content"] == "水深改为350米"
    assert "什么是侧扫声呐" not in str(dm.llm.extract_calls)
    result = ask(dm, "什么是多波束声呐？确认发布。")
    assert "条带式" in result and "未执行" in result
    assert "多普勒" in locked_catalogue_answer(dm.kb, "什么是DVL？")
    assert not locked_catalogue_answer(dm.kb, "当前任务的机器人能带激光标尺吗？")
    assert not locked_catalogue_answer(dm.kb, "什么是DVL？确认发布。")
    dm.process("添加侧扫声呐系统")
    assert dm.task_state["payload"] == ["侧扫声呐系统"]


@pytest.mark.parametrize("message", [
    "携带侧扫声呐", "换成多波束声呐", "不要带侧扫声呐", "如果带侧扫声呐会怎样？",
    "用凤凰座", "凤凰座", "水深350米", "开始时间改为下午三点", "油田改为流花11-1油田",
    "侧扫声呐", "电力电缆", "把管缆类型改为电力电缆", "什么是侧扫声呐假型号？",
])
def test_no_implicit_reads_on_values_conditions_or_unknown_terms(kb, message):
    assert not read_turn(kb, message, last="凤凰座", selected="OBSROV-75-001")


def test_tool_declaration_and_device_omission(inspection):
    dm = restored(inspection)
    assert "海底两侧" in ask(dm, "介绍下侧扫声呐的用途")
    assert "海底扫测" in ask(dm, "它有什么功能")
    assert "600HP" in ask(dm, "哪些机器人能搭载它")
    assert "600HP" in ask(dm, "什么是凤凰座？")
    for text in ("支持侧扫声呐吗", "能带侧扫声呐吗？", "凤凰座是否能搭载侧扫声呐",
                 "凤凰座支持搭载侧扫声呐吗", "侧扫声呐能装在凤凰座上吗"):
        reply = ask(dm, text)
        assert "600HP" in reply and "选配" in reply
        assert "600HP" in ask(dm, "凤凰座是什么？")
    assert "侧扫声呐系统" in ask(dm, "可以选配哪些载荷")
    assert "600HP" in ask(dm, "侧扫声呐能搭载在哪些机器人上")
    assert "305 米" in ask(dm, "流花11-1油田有多深")
    assert "305 米" in ask(dm, "水深是多少")
    assert "1600HP" in ask(dm, "那金牛座的最大作业水深是多少")


def test_followups_exclude_incompatible_references(inspection):
    dm = restored(inspection)
    assert "多普勒" in ask(dm, "什么是DVL？")
    reply = ask(dm, "它的功率呢？")
    assert "HP" not in reply and "请" in reply
    assert not read_turn(dm.kb, "携带侧扫声呐", last="凤凰座")
    assert not read_turn(dm.kb, "选配侧扫声呐", last="凤凰座")
    assert not read_turn(dm.kb, "能带侧扫声呐吗", last="流花11-1油田")
    assert not read_turn(dm.kb, "帮我带上侧扫声呐", last="凤凰座")


@pytest.mark.parametrize("model", MODELS.values(), ids=MODELS.keys())
def test_all_catalogue_mounts_against_fleet_data(kb, model):
    params = model["hard_params"]
    onboard = {t for group in params["onboard_payloads"].values() for t in group or []}
    optional = {t for group in params["supported_payloads"].values() for t in group or []}
    for name in sorted({item["name"] for item in ASSETS["payload_catalog"].values()}):
        message = f"{model['full_name']}能搭载{name}吗？"
        turn = read_turn(kb, message, last="凤凰座", selected="OBSROV-75-001")
        assert turn and not turn.edit and not turn.hold, message
        query, = turn.queries
        assert query.relation == "carriage" and query.other == name, message
        reply = catalogue_answer(kb, query)
        status = "列为固有载荷" if name in onboard else "可选配" if name in optional else "均未列出"
        assert status in reply and model["full_name"] in reply and name in reply, reply


def test_walkthrough_survives_snapshot_restore(inspection):
    dm = restored(inspection)
    assert "600HP" in ask(dm, "什么是凤凰座？")
    assert "600 HP" in ask(dm, "它的功率呢？")
    dm = restored(dm)
    for message, fact in [
        ("那金牛座呢？", "1600 HP"),
        ("凤凰座能搭载侧扫声呐吗？", "选配"),
        ("什么是侧扫声呐？", "海底两侧"),
        ("哪些机器人能搭载它？", "600HP"),
        ("流花11-1油田有多深", "305 米"),
        ("当前任务的机器人是什么？", "OBSROV-75-001"),
        ("凤凰座的额定水深是多少？", "3000 米"),
    ]:
        assert fact in ask(dm, message), message
