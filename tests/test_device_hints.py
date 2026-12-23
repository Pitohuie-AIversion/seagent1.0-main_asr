import json

import pytest

from regression.seagent1.device_hint_cases import DATA, check, generate, plan
from regression.seagent1.test_draft_write_evidence import depth, seed_draft
from src.dialogue_manager import DialogueManager
from src.knowledge_retriever import KnowledgeBase
from tests.interaction_plan_support import ScriptedLLM
from tests.interaction_plan_support import empty_extraction, make_plan


CASES = [json.loads(line) for line in DATA.read_text(encoding="utf-8").splitlines()]


@pytest.fixture(scope="module")
def kb(tmp_path_factory):
    knowledge = KnowledgeBase()
    knowledge.state_info.state_file = tmp_path_factory.mktemp("device-hints") / "state.yaml"
    return knowledge


def manager(kb, **script):
    return DialogueManager(ScriptedLLM(**script), kb)


def test_frozen_hints():
    assert generate() == CASES and len(CASES) == 104
    assert len({(r["start"], r["text"], r["confirm"]) for r in CASES}) == len(CASES)


@pytest.mark.parametrize("row", CASES, ids=lambda r: r["id"])
def test_device_hint(kb, row):
    routes = [dict(make_plan("WRITE"), **plan(name)) if name else make_plan("WRITE")
              for name in (row["fault"], "accept")]
    dm = manager(kb, plans=routes, extractions=[depth(row["expected"]), empty_extraction()]
                 if row["kind"].startswith("edit") else [empty_extraction()])
    if row["kind"].endswith("ambiguous"):
        dm.extractor.resolve_allowed_candidate = lambda *args, **kw: None
    seed_draft(dm)
    slots, unresolved, version = dm.slot_store.snapshot()
    slots["water_depth"].value = row["start"]
    dm.slot_store.commit_transaction(slots, unresolved, expected_version=version)
    dm._rebuild_cache()
    for text, kind in [(row["text"], row["kind"]), (row["confirm"], "accept")]:
        if not text:
            break
        before = dm.slot_store.export_snapshot()
        version = dm.slot_store.version
        reply = dm.process(text)
        check(reply, dm.task_state, dm.slot_store.version, row, kind, version)
        if version == dm.slot_store.version:
            assert dm.slot_store.export_snapshot() == before
        assert dm.conversation_history[-1]["content"] == reply
        restored = manager(kb, plans=[dict(make_plan("WRITE"), **plan("accept"))],
                           extractions=[empty_extraction()])
        restored.load_snapshot(json.loads(json.dumps(dm.export_snapshot())), resume_draft=True)
        assert restored.task_state == dm.task_state and restored.slot_store.version == dm.slot_store.version
        dm = restored


@pytest.mark.parametrize("message", [
    "水深310米，请推荐设备", "不要把水深改成310米，再推荐设备", "如果水深改成310米，再推荐设备",
    "水深改成310米可以吗？再推荐设备", "示例：水深改成310米，再推荐设备",
    "水深改成310米还是320米，再推荐设备", "水深改成310米，先别改，再推荐设备",
])
def test_menu_cannot_authorize_a_depth_change(kb, message):
    dm = manager(kb, plans=[make_plan("WRITE")], extractions=[depth(310)])
    seed_draft(dm)
    before = dm.slot_store.export_snapshot()
    dm.process(message)
    assert dm.slot_store.export_snapshot() == before


def test_unavailable_menu_does_not_erase_receipt(kb, monkeypatch):
    dm = manager(kb, plans=[make_plan("WRITE")], extractions=[depth(310)])
    seed_draft(dm)

    def unavailable(*args):
        raise OSError("offline")

    monkeypatch.setattr("src.dialogue_manager.compatible_units", unavailable)
    reply = dm.process("水深改成310米，再推荐设备")
    assert dm.task_state["water_depth"] == 310
    assert "已记录" in reply and "暂时无法获取设备候选" in reply
    assert dm.conversation_history[-1]["content"] == reply
