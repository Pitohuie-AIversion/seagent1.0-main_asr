"""Global pytest configuration and shared fixtures for SEAgent test suite."""

from __future__ import annotations

import shutil
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from tests.runtime_isolation import configure_test_artifact_paths  # noqa: E402

# Configure isolated test artifact paths before running tests
configure_test_artifact_paths()

if TYPE_CHECKING:
    from src.dialogue_manager import DialogueManager
    from src.knowledge_retriever import KnowledgeBase
    from tests.interaction_plan_support import DummyLLM, ScriptedLLM


@pytest.fixture
def make_scripted_llm() -> Callable[..., ScriptedLLM]:
    """Return a factory that creates fresh ``ScriptedLLM`` test doubles."""
    from tests.interaction_plan_support import ScriptedLLM

    def _factory(**kwargs: Any) -> ScriptedLLM:
        return ScriptedLLM(**kwargs)

    return _factory


@pytest.fixture
def scripted_llm() -> ScriptedLLM:
    """Return a fresh ``ScriptedLLM`` instance with empty queues."""
    from tests.interaction_plan_support import ScriptedLLM

    return ScriptedLLM()


@pytest.fixture
def make_dummy_llm() -> Callable[..., DummyLLM]:
    """Return a factory that creates fresh ``DummyLLM`` test doubles."""
    from tests.interaction_plan_support import DummyLLM

    def _factory(default_reply: str = "默认LLM测试回复", **kwargs: Any) -> DummyLLM:
        return DummyLLM(default_reply=default_reply, **kwargs)

    return _factory


@pytest.fixture
def dummy_llm() -> DummyLLM:
    """Return a fresh ``DummyLLM`` instance."""
    from tests.interaction_plan_support import DummyLLM

    return DummyLLM()


@pytest.fixture
def isolated_state_file(tmp_path: Path) -> Path:
    """Copy ``config/state.yaml`` into ``tmp_path / 'state.yaml'`` and return its path."""
    repo_state = PROJECT_ROOT / "config" / "state.yaml"
    if not repo_state.exists():
        raise FileNotFoundError(f"Baseline state file not found: {repo_state}")
    state_file = tmp_path / "state.yaml"
    shutil.copy2(repo_state, state_file)
    return state_file


@pytest.fixture
def make_kb(isolated_state_file: Path) -> Callable[..., KnowledgeBase]:
    """Return a factory creating a ``KnowledgeBase`` whose ``state_info.state_file`` points into ``tmp_path``."""
    from src.knowledge_retriever import KnowledgeBase

    def _factory(*, state_file: Path | str | None = None) -> KnowledgeBase:
        kb = KnowledgeBase()
        kb.state_info.state_file = Path(state_file) if state_file is not None else isolated_state_file
        return kb

    return _factory


@pytest.fixture
def make_dialogue_manager(tmp_path: Path) -> Callable[..., DialogueManager]:
    """Return a factory creating isolated ``DialogueManager(llm=..., kb=...)`` instances."""
    from src.dialogue_manager import DialogueManager
    from src.llm_client import LLMClient
    from tests.interaction_plan_support import make_isolated_dm

    created_count = 0

    def _factory(
        llm: Any = None,
        kb: KnowledgeBase | None = None,
        *,
        session_id: str | None = None,
        copy_state_yaml: bool = True,
    ) -> DialogueManager:
        nonlocal created_count
        if kb is None:
            target_dir = tmp_path if created_count == 0 else tmp_path / f"dm_{created_count}"
            created_count += 1
            return make_isolated_dm(
                target_dir,
                llm=llm,
                copy_state_yaml=copy_state_yaml,
                session_id=session_id,
            )
        resolved_llm = llm if llm is not None else LLMClient(None, None)
        return DialogueManager(resolved_llm, kb, session_id=session_id)

    return _factory


@pytest.fixture
def flask_client(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """Yield ``web_backend.app.test_client()`` with ``app.testing=True`` restored on teardown."""
    import web_backend

    monkeypatch.setattr(web_backend.app, "testing", True)
    yield web_backend.app.test_client()
