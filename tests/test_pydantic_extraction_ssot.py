"""Unit tests for Pydantic v2 SSOT schemas and bounded extraction validation retries."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from src.dialogue_manager import DialogueManager
from src.extraction.extractor import MAX_EXTRACTION_VALIDATION_RETRIES, ParameterExtractor
from src.extraction.schemas import (
    INTERACTION_PLAN_JSON_SCHEMA as SSOT_INTERACTION_PLAN_SCHEMA,
    SLOT_EXTRACTION_JSON_SCHEMA as SSOT_SLOT_EXTRACTION_SCHEMA,
    TASK_SELECTION_JSON_SCHEMA as SSOT_TASK_SELECTION_SCHEMA,
    TEMPORAL_RELATION_JSON_SCHEMA as SSOT_TEMPORAL_RELATION_SCHEMA,
    validate_extraction_payload,
)
from src.llm_client import (
    INTERACTION_PLAN_JSON_SCHEMA,
    LLMClient,
    SLOT_EXTRACTION_JSON_SCHEMA,
    TEMPORAL_RELATION_JSON_SCHEMA,
)
from src.extraction.extractor import TASK_SELECTION_JSON_SCHEMA
from tests.interaction_plan_support import ScriptedLLM, make_plan


def test_pydantic_ssot_schemas_are_reexported_and_xgrammar_compatible():
    assert INTERACTION_PLAN_JSON_SCHEMA is SSOT_INTERACTION_PLAN_SCHEMA
    assert SLOT_EXTRACTION_JSON_SCHEMA is SSOT_SLOT_EXTRACTION_SCHEMA
    assert TEMPORAL_RELATION_JSON_SCHEMA is SSOT_TEMPORAL_RELATION_SCHEMA
    assert TASK_SELECTION_JSON_SCHEMA is SSOT_TASK_SELECTION_SCHEMA

    assert INTERACTION_PLAN_JSON_SCHEMA["properties"]["warning_action"]["enum"] == ["acknowledge", None]
    assert INTERACTION_PLAN_JSON_SCHEMA["properties"]["schema_version"]["const"] == 1

    xgrammar = pytest.importorskip("xgrammar")
    for schema in (
        INTERACTION_PLAN_JSON_SCHEMA,
        TEMPORAL_RELATION_JSON_SCHEMA,
        SLOT_EXTRACTION_JSON_SCHEMA,
        TASK_SELECTION_JSON_SCHEMA,
    ):
        grammar = xgrammar.Grammar.from_json_schema(schema)
        assert grammar is not None


def test_validate_extraction_payload_catches_invalid_stage1_and_stage2_contracts():
    ok_flat, err_flat = validate_extraction_payload({"water_depth": 300}, task_type_key="pipeline_inspection")
    assert ok_flat is True
    assert err_flat is None

    ok_none, err_none = validate_extraction_payload(None, task_type_key="pipeline_inspection")
    assert ok_none is False
    assert "NoneType" in (err_none or "")

    ok_stage1, err_stage1 = validate_extraction_payload(
        {
            "slot_candidates": [
                {
                    "raw_key": "水深",
                    "canonical_key": "water_depth",
                    "raw_value": "300米",
                    "normalized_value": 300,
                    "confidence": 0.9,
                }
            ],
            "list_mutations": [],
            "time_relation": None,
            "unresolved": [],
        },
        task_type_key=None,
    )
    assert ok_stage1 is False
    assert "canonical_key" in (err_stage1 or "")

    ok_conf, err_conf = validate_extraction_payload(
        {
            "slot_candidates": [
                {
                    "raw_key": "水深",
                    "canonical_key": "water_depth",
                    "raw_value": "300米",
                    "normalized_value": 300,
                    "confidence": 1.8,
                }
            ],
            "list_mutations": [],
            "time_relation": None,
            "unresolved": [],
        },
        task_type_key="pipeline_inspection",
    )
    assert ok_conf is False
    assert "confidence" in (err_conf or "")


def test_bounded_validation_retry_recovers_with_field_feedback():
    captured_calls: list[list[dict]] = []

    class RetryingLLM:
        is_mock = False

        def extract_json(self, messages, max_tokens=800, role=None, json_schema=None):
            del max_tokens, role, json_schema
            captured_calls.append([dict(m) for m in messages])
            if len(captured_calls) == 1:
                return {
                    "slot_candidates": [
                        {
                            "raw_key": "水深",
                            "canonical_key": "water_depth",
                            "raw_value": "300米",
                            "normalized_value": 300,
                            "confidence": 2.5,
                        }
                    ],
                    "list_mutations": [],
                    "time_relation": None,
                    "unresolved": [],
                }
            return {
                "slot_candidates": [
                    {
                        "raw_key": "水深",
                        "canonical_key": "water_depth",
                        "raw_value": "300米",
                        "normalized_value": 300,
                        "confidence": 0.95,
                    }
                ],
                "list_mutations": [],
                "time_relation": None,
                "unresolved": [],
            }

    extractor = ParameterExtractor(RetryingLLM(), max_validation_retries=2)
    result = extractor.extract_updates(
        "水深设为300米",
        {"task_type_key": "pipeline_inspection"},
        task_type_key="pipeline_inspection",
        required=[{"key": "water_depth", "type": "number", "required": True}],
    )

    assert len(captured_calls) == 2
    assert "校验错误详情" in captured_calls[1][-1]["content"]
    assert "confidence" in captured_calls[1][-1]["content"]
    assert len(result["slot_candidates"]) == 1
    assert result["slot_candidates"][0]["normalized_value"] == 300


def test_bounded_validation_retry_stops_at_max_and_preserves_confirmed_slot_value():
    llm = ScriptedLLM(
        plans=[make_plan("WRITE")],
        extractions=[
            {
                "slot_candidates": [
                    {
                        "raw_key": "作业类型",
                        "canonical_key": "task_type_key",
                        "raw_value": "管缆巡检",
                        "normalized_value": "pipeline_inspection",
                        "confidence": 0.95,
                    },
                    {
                        "raw_key": "作业类型",
                        "canonical_key": "task_type",
                        "raw_value": "管缆巡检",
                        "normalized_value": "管缆巡检",
                        "confidence": 0.95,
                    },
                ],
                "list_mutations": [],
                "time_relation": None,
                "unresolved": [],
            },
            {
                "slot_candidates": [
                    {
                        "raw_key": "水深",
                        "canonical_key": "water_depth",
                        "raw_value": "250米",
                        "normalized_value": 250.0,
                        "confidence": 0.95,
                    }
                ],
                "list_mutations": [],
                "time_relation": None,
                "unresolved": [],
            },
        ],
    )
    dm = DialogueManager(llm=llm)
    dm.process("我要做管缆巡检，水深250米", request_id="req_init_depth")
    assert dm.slot_store.slots["water_depth"].value == 250.0
    assert dm.slot_store.slots["water_depth"].status == "valid"

    failing_llm = MagicMock(spec=LLMClient)
    failing_llm.is_mock = False
    failing_llm.classify_interaction.return_value = make_plan("WRITE")
    failing_llm.extract_json.return_value = None
    failing_llm.filter_reply.side_effect = lambda text, **kw: str(text)
    dm.llm = failing_llm
    dm.extractor = ParameterExtractor(failing_llm)
    dm.intent_router.llm = failing_llm

    dm.process("把水深按刚才讨论的调整一下", request_id="req_retry_exhaust")

    # Initial call + max_validation_retries retries
    assert failing_llm.extract_json.call_count == 1 + MAX_EXTRACTION_VALIDATION_RETRIES
    assert dm.slot_store.slots["water_depth"].value == 250.0
    assert dm.slot_store.slots["water_depth"].status == "valid"
