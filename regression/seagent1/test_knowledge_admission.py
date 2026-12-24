"""Check query isolation at the HTTP publication boundary using private files and no bridge."""
from copy import deepcopy

import pytest

from src.publication_review import draft_version, publication_token
from tests.test_workspace_continuity import publishing, workspace


@pytest.mark.parametrize("interrupt", [False, True], ids=["control", "catalogue"])
def test_review_publish_and_post_publish_queries(publishing, workspace, tmp_path, monkeypatch, interrupt):
    import web_backend as web

    client, data = publishing
    _, dm = workspace
    assert data["publication_token"] and dm.phase == "confirming"
    slots = deepcopy(dm.slot_store.export_snapshot())
    version = draft_version(dm)
    if interrupt:
        for message, term in [("凤凰座是什么", "600HP"), ("它有哪些载荷？", "固有"), ("它能潜多深", "3000 米"),
                              ("什么是多波束声呐？", "海床测绘"), ("它有哪些能力？", "条带式"),
                              ("哪些机器人支持液压飞线插拔工具？", "250HP")]:
            result = client.post("/api/chat", json=dict(session_id="current", message=message,
                                                        expected_slot_version=version))
            assert result.status_code == 200 and term in result.json["reply"]
            assert not result.json["newly_archived"] and not result.json.get("ros2_control")
            assert result.json["publication_token"] == data["publication_token"]
            assert result.json["ui_state"]["actions"]["can_publish"]
            assert dm.slot_store.export_snapshot() == slots and dm.phase == "confirming"
        reply = client.post("/api/chat", json=dict(session_id="current", message="好的",
                                                   expected_slot_version=version))
        assert not reply.json["newly_archived"] and not list(tmp_path.rglob("task_intent_*.json"))
    assert publication_token(dm, "current") == data["publication_token"]
    result = client.post("/api/chat", json=data)
    assert result.status_code == 200 and result.json["newly_archived"] and dm.phase == "done"
    path, = tmp_path.rglob("task_intent_*.json")
    content = path.read_bytes()
    published = deepcopy(dm.final_result)
    if interrupt:
        monkeypatch.setattr(web, "_control_archived_intent", lambda *a: pytest.fail("unexpected control"))
        for message in ("金牛座是什么？", "凤凰座是什么？", "凤凰座是什么，暂停任务"):
            result = client.post("/api/chat", json=dict(session_id="current", message=message))
            assert result.status_code == 200
            assert ("1600HP" if "金牛座" in message else "600HP") in result.json["reply"]
            assert not result.json.get("ros2_control") and not result.json["newly_archived"]
            assert result.json["ui_state"]["read_only"]
            assert dm.final_result == published and dm.phase == "done"
    assert list(tmp_path.rglob("task_intent_*.json")) == [path] and path.read_bytes() == content


def test_task_reference_and_advice_use_different_sources(workspace):
    client, dm = workspace
    from tests.interaction_plan_support import make_plan, empty_extraction
    dm.llm.default_plan = make_plan("WRITE")
    dm.llm.default_extraction = dict(empty_extraction(), time_relation={})
    dm.process("创建管缆巡检任务，水深300米。")
    dm.process("指定机器人编号OBSROV-75-001")
    before = deepcopy(dm.task_state)
    for text, expect in (("介绍一下凤凰座", "600HP"), ("当前任务的机器人是什么？", "75HP"),
                        ("凤凰座能做管缆巡检吗？", "不满足"), ("介绍一下凤凰座", "600HP")):
        response = client.post("/api/chat", json=dict(session_id="current", message=text))
        assert response.status_code == 200 and expect in response.json["reply"]
        assert dm.task_state == before


@pytest.mark.parametrize("invalid_depth", [False, True])
def test_query_leaves_complete_admission_result_unchanged(publishing, workspace, invalid_depth):
    from src.simulated_time import evaluate_at, get_current_datetime

    client, dm = workspace
    state = deepcopy(dm.task_state)
    if invalid_depth:
        state["water_depth"] = 99999

    def validate():
        result = dm.validator.validate_task(
            deepcopy(state), purpose="publish", task_version=dm.slot_store.version, require_complete=True,
        )
        assert result.overall_status != "validation_error"
        return result.overall_status, result.checks, [v.to_dict() for v in result.violations]

    with evaluate_at(get_current_datetime()):
        before = validate()
        if invalid_depth:
            assert before[0] == "blocked_hard"
        else:
            assert before[0] in {"valid", "pending_runtime_validation"}
        for text in ("凤凰座是什么？", "它能做管缆巡检吗？", "当前任务有哪些可选机器人？"):
            response = client.post("/api/chat", json=dict(session_id="current", message=text))
            assert response.status_code == 200 and not response.json["newly_archived"]
        assert before == validate()
