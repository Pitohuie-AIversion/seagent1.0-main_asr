from copy import deepcopy

import pytest
from flask import Flask, g

from regression.seagent1 import key_field_faults


@pytest.mark.parametrize("raw", [None, '未闭合的"', [], {}, {"slot_candidates": {}},
                                   {"slot_candidates": [None]}, {"slot_candidates": [{}]},
                                   {"slot_candidates": [], "unresolved": "wrong"}])
def test_invalid_model_output_is_not_an_injection(raw):
    assert key_field_faults.inject(raw, "extra") is None


@pytest.mark.parametrize("fault", ["extra", "cable", "omit", "duplicate", "depth_number", "depth_string", "noise", "well"])
def test_parsed_injection_does_not_modify_raw_output(fault):
    raw = {"slot_candidates": [{"canonical_key": "water_depth", "normalized_value": 208}], "unresolved": []}
    saved = deepcopy(raw)
    changed = key_field_faults.inject(raw, fault)
    assert isinstance(changed, dict) and changed != saved and raw == saved


@pytest.mark.parametrize("calls,structured", [(0, True), (1, False), (1, True)])
def test_injection_marker_requires_real_inference_and_a_structured_result(calls, structured):
    class Client:
        def extract_json(self, *args, **kwargs):
            g.real_calls += calls
            return {"slot_candidates": []} if structured else None

    key_field_faults.instrument(Client)
    with Flask(__name__).test_request_context(headers={"X-Field-Test": "extra"}):
        g.real_calls = 0
        result = Client().extract_json([])
        assert bool(getattr(g, "field_injected", "")) == bool(calls and structured)
        assert bool(result and result["slot_candidates"]) == bool(calls and structured)
