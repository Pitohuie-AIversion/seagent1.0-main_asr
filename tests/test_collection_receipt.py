import pytest

from src.dialogue_manager import DialogueManager
from src.knowledge_retriever import KnowledgeBase
from src.session.interaction_plan import validate_interaction_plan
from src.slots.slot_store import Slot
from tests.interaction_plan_support import ScriptedLLM, extraction_result, make_plan, slot_candidate


@pytest.mark.parametrize('lang', ['zh', 'en'])
def test_plain_parameter_write_uses_checked_state_and_legal_next_choices(lang, monkeypatch):
    llm = ScriptedLLM(
        default_plan={**make_plan('WRITE'), 'receipt_only': True},
        default_extraction=extraction_result(slot_candidate('water_depth', 210)),
    )
    manager = DialogueManager(llm, KnowledgeBase())
    task_key = 'pipeline_inspection'
    manager.slot_store.init_task_slots(manager.builder.get_schema(task_key, 'normal'))
    existing = {
        'task_type_key': task_key, 'task_type': '管缆巡检',
        'start_time': '2026-12-02T10:00:00', 'end_time': '2026-12-02T12:00:00',
    }
    for key, value in existing.items():
        manager.slot_store.slots[key] = Slot(key, value=value, status='valid')
    manager._rebuild_cache()
    checks = []

    def preview(changed, purpose):
        checks.append(purpose)
        return {'type': 'none', 'violations': [], 'runtime_validation_deferred': True}

    monkeypatch.setattr(manager, '_run_constraint_check', preview)
    message = '使用210米水深。' if lang == 'zh' else 'Use a surveyed depth of 210 metres.'
    reply = manager.process(message, lang=lang)
    assert manager.task_state['water_depth'] == 210
    assert checks == ['interactive']
    assert not llm.chat_calls
    assert '210' in reply
    assert ('海底油气管道' if lang == 'zh' else 'Power Cable') in reply
    assert ('运行时环境与遥测核验尚未进行' if lang == 'zh' else 'telemetry checks are pending') in reply
    assert manager.conversation_history[-1]['content'] == reply
    assert manager.phase == 'collecting'


def test_mixed_write_keeps_conversational_answer():
    llm = ScriptedLLM(
        default_plan={**make_plan('WRITE'), 'receipt_only': False},
        default_extraction=extraction_result(slot_candidate('water_depth', 210)),
        default_reply='侧扫声呐能观察海底地形的纹理。',
    )
    manager = DialogueManager(llm, KnowledgeBase())
    task = 'pipeline_inspection'
    manager.slot_store.init_task_slots(manager.builder.get_schema(task, 'normal'))
    manager.slot_store.slots['task_type_key'] = Slot('task_type_key', value=task, status='valid')
    manager._rebuild_cache()
    reply = manager.process('水深改为210米，也解释一下侧扫声呐能看见什么。')
    assert llm.chat_calls
    assert manager.task_state['water_depth'] == 210
    assert '海底地形的纹理' in reply


@pytest.mark.parametrize(('operation', 'value', 'expected'), [
    ('WRITE', True, True), ('WRITE', False, False), ('WRITE', 'true', False),
    ('READ', True, False), ('CONTROL', True, False),
])
def test_only_validated_plain_writes_can_request_a_receipt(operation, value, expected):
    plan = validate_interaction_plan({**make_plan(operation), 'receipt_only': value})
    assert plan.receipt_only is expected


@pytest.mark.parametrize(('lang', 'text', 'label'), [
    ('zh', '起草一份管缆巡检任务，水深210米。', '管缆巡检'),
    ('en', 'Draft a pipeline inspection at a depth of 210 metres.', 'Pipeline Inspection'),
])
def test_new_draft_reports_which_check_started_before_result_events(lang, text, label):
    llm = ScriptedLLM(
        plans=[{**make_plan('WRITE'), 'receipt_only': True}],
        extractions=[
            extraction_result(slot_candidate('task_type', '管缆巡检'), slot_candidate('task_type_key', 'pipeline_inspection')),
            extraction_result(slot_candidate('water_depth', 210)),
        ],
    )
    manager = DialogueManager(llm, KnowledgeBase())
    events = []
    manager.process(text, event_sink=lambda event, data: events.append((event, data)), lang=lang)
    check = next(i for i, (event, data) in enumerate(events) if data.get('step') == 'checking_task_parameters')
    assert events[check][0] == 'step'
    assert label in events[check][1]['message']
    assert check < next(i for i, (event, _) in enumerate(events) if event == 'slot')
