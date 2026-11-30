"""Regression tests for shared pytest fixtures and interaction-plan helpers."""

from __future__ import annotations

import inspect
import os
from pathlib import Path

import pytest

from src.dialogue_manager import DialogueManager
from src.knowledge_retriever import KnowledgeBase
from src.llm_client import LLMClient
from tests.interaction_plan_support import (
    DummyLLM,
    ScriptedLLM,
    empty_extraction,
    extraction_result,
    make_isolated_dm,
    make_plan,
    slot_candidate,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
REPO_STATE_FILE = PROJECT_ROOT / "config" / "state.yaml"


def test_dummy_llm_chat_generate_filter_and_signatures() -> None:
    """DummyLLM matches both legacy DummyLLM and LLMClient call signatures."""
    llm = DummyLLM()
    assert isinstance(llm, LLMClient)
    assert llm.is_mock is True
    assert llm.llm is None
    assert llm.default_reply == "默认LLM测试回复"

    custom = DummyLLM("自定义测试回复")
    messages = [{"role": "user", "content": "hello"}]
    assert custom.chat(messages) == "自定义测试回复"
    assert custom.chat(messages, temperature=0.2, max_tokens=256, role="router", extra="ignored") == "自定义测试回复"
    assert custom.generate(messages) == "自定义测试回复"
    assert custom.generate(messages, temperature=0.1, max_tokens=128, stop=["END"], role="general") == "自定义测试回复"
    assert len(custom.chat_calls) == 4

    assert custom.filter_reply("正常回复") == "正常回复"
    assert custom.filter_reply("正常回复", role="filter_reply") == "正常回复"
    assert custom.filter_reply(text="兼容text关键字") == "兼容text关键字"
    assert custom.filter_reply(None) == ""

    sig = inspect.signature(custom.extract_json)
    assert "json_schema" in sig.parameters
    assert "role" in sig.parameters


def test_dummy_llm_plans_queue_strict_and_optional_fallback() -> None:
    """DummyLLM fails closed when plans are empty unless default_plan is provided."""
    strict_llm = DummyLLM()
    messages = [{"role": "user", "content": "你好"}]
    with pytest.raises(AssertionError, match="TurnPlan"):
        strict_llm.classify_interaction(messages)

    plan_read = make_plan("READ")
    plan_write = make_plan("WRITE")
    strict_llm.plans.append(plan_read)
    strict_llm.queue_plan(plan_write)

    first = strict_llm.classify_interaction(messages, max_tokens=480, role="router")
    first["operation"] = "MUTATED"
    second = strict_llm.classify_interaction(messages)
    assert second["operation"] == "WRITE"
    assert len(strict_llm.classify_calls) == 3

    with pytest.raises(AssertionError, match="TurnPlan"):
        strict_llm.classify_interaction(messages)

    fallback_llm = DummyLLM(default_plan=make_plan("CLARIFY"))
    assert fallback_llm.classify_interaction(messages)["operation"] == "CLARIFY"


def test_dummy_llm_extract_json_queue_and_default() -> None:
    """DummyLLM supports queued extractions and falls back to empty_extraction."""
    llm = DummyLLM()
    messages = [{"role": "user", "content": "水深300米"}]

    assert llm.extract_json(messages) == empty_extraction()

    queued = extraction_result(slot_candidate("water_depth", 300.0, raw_value="300米"))
    llm.queue_extraction(queued)
    extracted = llm.extract_json(messages, max_tokens=600, role="extractor", json_schema={"type": "object"})
    assert extracted == queued
    assert llm.extract_json(messages) == empty_extraction()
    assert len(llm.extract_calls) == 3


def test_make_isolated_dm_isolates_state_yaml_and_supports_options(tmp_path: Path) -> None:
    """make_isolated_dm isolates state mutations inside tmp_dir without touching repo state.yaml."""
    repo_mtime_before = REPO_STATE_FILE.stat().st_mtime_ns
    repo_bytes_before = REPO_STATE_FILE.read_bytes()
    sandbox_state = Path(os.environ["SEAGENT_STATE_FILE"]).resolve()
    sandbox_bytes_before = sandbox_state.read_bytes()

    target_dir = tmp_path / "nested_dm"
    llm = DummyLLM(default_plan=make_plan("READ"))
    dm = make_isolated_dm(target_dir, llm=llm, session_id="sess-isolated")

    assert isinstance(dm, DialogueManager)
    assert dm.llm is llm
    assert dm.session_id == "sess-isolated"
    expected_state = (target_dir / "state.yaml").resolve()
    assert dm.kb.state_info.state_file.resolve() == expected_state
    assert expected_state.exists()

    dm.kb.state_info.set_status("OBSROV-75-001", {"overall_status": "available", "current_velocity": 0.456})
    assert "0.456" in expected_state.read_text(encoding="utf-8")

    # Ensure dialogue processing works with queued DummyLLM TurnPlan
    dm.llm.queue_plan(make_plan("READ", query_intent="GENERAL_CHAT"))
    reply = dm.process("你好", request_id="req-isolated-dm")
    assert reply == llm.default_reply

    # Repo config/state.yaml and global sandbox state.yaml must remain untouched
    assert REPO_STATE_FILE.stat().st_mtime_ns == repo_mtime_before
    assert REPO_STATE_FILE.read_bytes() == repo_bytes_before
    assert sandbox_state.read_bytes() == sandbox_bytes_before


def test_make_isolated_dm_without_copy_state_yaml(tmp_path: Path) -> None:
    """copy_state_yaml=False binds state_file into tmp_dir without copying baseline state.yaml."""
    target_dir = tmp_path / "empty_dm"
    dm = make_isolated_dm(target_dir, copy_state_yaml=False)

    assert dm.kb.state_info.state_file.resolve() == (target_dir / "state.yaml").resolve()
    assert not (target_dir / "state.yaml").exists()
    assert dm.kb.state_info.get_all_info() == {}


def test_scripted_and_dummy_llm_fixtures(
    scripted_llm: ScriptedLLM,
    make_scripted_llm,
    dummy_llm: DummyLLM,
    make_dummy_llm,
) -> None:
    """LLM fixtures provide fresh, independent instances per injection and factory call."""
    assert isinstance(scripted_llm, ScriptedLLM)
    assert isinstance(dummy_llm, DummyLLM)

    scripted_llm.queue_plan(make_plan("WRITE"))
    other_scripted = make_scripted_llm(default_reply="factory-reply")
    assert isinstance(other_scripted, ScriptedLLM)
    assert len(other_scripted.plans) == 0
    assert other_scripted.chat([{"role": "user", "content": "hi"}]) == "factory-reply"

    dummy_llm.queue_plan(make_plan("READ"))
    other_dummy = make_dummy_llm("custom-dummy")
    assert isinstance(other_dummy, DummyLLM)
    assert len(other_dummy.plans) == 0
    assert other_dummy.chat([{"role": "user", "content": "hi"}]) == "custom-dummy"


def test_isolated_state_file_and_make_kb_isolation(
    tmp_path: Path,
    isolated_state_file: Path,
    make_kb,
) -> None:
    """Mutating make_kb().state_info writes to tmp_path and never touches config/state.yaml."""
    repo_mtime_before = REPO_STATE_FILE.stat().st_mtime_ns
    repo_bytes_before = REPO_STATE_FILE.read_bytes()

    assert isolated_state_file.resolve() == (tmp_path / "state.yaml").resolve()
    assert isolated_state_file.exists()

    kb = make_kb()
    assert isinstance(kb, KnowledgeBase)
    assert kb.state_info.state_file.resolve() == isolated_state_file.resolve()

    kb.state_info.set_status("OBSROV-75-001", {"overall_status": "busy", "turbidity": 12.5})
    updated_text = isolated_state_file.read_text(encoding="utf-8")
    assert "12.5" in updated_text

    assert REPO_STATE_FILE.stat().st_mtime_ns == repo_mtime_before
    assert REPO_STATE_FILE.read_bytes() == repo_bytes_before


def test_make_dialogue_manager_fixture(
    tmp_path: Path,
    make_dialogue_manager,
    scripted_llm: ScriptedLLM,
    make_kb,
) -> None:
    """make_dialogue_manager isolates state files per manager and honors custom llm/kb."""
    repo_bytes_before = REPO_STATE_FILE.read_bytes()

    dm1 = make_dialogue_manager(llm=scripted_llm, session_id="sess-1")
    dm2 = make_dialogue_manager()
    assert dm1.llm is scripted_llm
    assert dm1.session_id == "sess-1"
    assert dm1.kb.state_info.state_file.resolve() == (tmp_path / "state.yaml").resolve()
    assert dm2.kb.state_info.state_file.resolve().is_relative_to(tmp_path.resolve())
    assert dm2.kb.state_info.state_file.resolve() != dm1.kb.state_info.state_file.resolve()

    dm1.kb.state_info.set_status("OBSROV-75-001", {"current_velocity": 0.789})
    assert "0.789" in dm1.kb.state_info.state_file.read_text(encoding="utf-8")
    assert "0.789" not in dm2.kb.state_info.state_file.read_text(encoding="utf-8")

    custom_kb = make_kb(state_file=tmp_path / "custom_state.yaml")
    dm3 = make_dialogue_manager(kb=custom_kb)
    assert dm3.kb is custom_kb
    assert REPO_STATE_FILE.read_bytes() == repo_bytes_before


@pytest.fixture
def _verify_app_testing_restored():
    """Outer fixture ensuring flask_client restores web_backend.app.testing on teardown."""
    import web_backend

    original = web_backend.app.testing
    web_backend.app.testing = False
    try:
        yield
        assert web_backend.app.testing is False
        assert web_backend.app.config.get("TESTING") is False
    finally:
        web_backend.app.testing = original


def test_flask_client_sets_and_restores_app_testing(
    _verify_app_testing_restored,
    flask_client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """flask_client sets app.testing=True during test execution and restores it afterward."""
    import web_backend

    assert web_backend.app.testing is True
    assert web_backend.app.config.get("TESTING") is True

    assert flask_client.get("/favicon.ico").status_code == 204
    monkeypatch.setitem(web_backend.app.config, "SEAGENT_API_TOKENS", [])
    resp = flask_client.get("/api/time/current")
    assert resp.status_code == 200
    assert resp.get_json()["code"] == 200


def test_flask_client_supports_context_manager(flask_client) -> None:
    """flask_client can also be entered as a context manager by callers."""
    with flask_client as client:
        assert client.get("/favicon.ico").status_code == 204
