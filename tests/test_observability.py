"""Unit tests for OpenTelemetry distributed tracing and observability."""

import pytest
from src.observability import (
    clear_recorded_spans,
    get_recorded_spans,
    get_tracer,
    is_tracing_available,
    trace_span,
    traced_span,
)


@pytest.fixture(autouse=True)
def reset_spans():
    if not is_tracing_available():
        pytest.skip("OpenTelemetry SDK is not installed or available in this environment")
    clear_recorded_spans()
    yield
    clear_recorded_spans()


def test_tracing_availability():
    assert is_tracing_available() is True
    tracer = get_tracer("test_tracer")
    assert tracer is not None


def test_trace_span_context_manager():
    with trace_span("seagent.test.operation", attributes={"unit_id": "ROV-001", "depth": 150.5}) as span:
        assert span is not None

    spans = get_recorded_spans()
    assert len(spans) == 1
    s = spans[0]
    assert s.name == "seagent.test.operation"
    assert s.attributes["unit_id"] == "ROV-001"
    assert s.attributes["depth"] == 150.5
    assert s.status.is_ok or s.status.status_code.name == "UNSET"


def test_trace_span_exception_recording():
    with pytest.raises(ValueError, match="simulated failure"):
        with trace_span("seagent.test.failure", attributes={"step": "validation"}):
            raise ValueError("simulated failure")

    spans = get_recorded_spans()
    assert len(spans) == 1
    s = spans[0]
    assert s.name == "seagent.test.failure"
    assert s.status.status_code.name == "ERROR"
    assert "simulated failure" in (s.status.description or "")
    assert len(s.events) >= 1  # Exception event recorded
    assert s.events[0].name == "exception"


def test_nested_spans():
    with trace_span("seagent.parent", attributes={"level": "parent"}):
        with trace_span("seagent.child", attributes={"level": "child"}):
            pass

    spans = get_recorded_spans()
    assert len(spans) == 2
    # Child finishes before parent
    child_span = spans[0]
    parent_span = spans[1]
    assert child_span.name == "seagent.child"
    assert parent_span.name == "seagent.parent"
    assert child_span.parent.span_id == parent_span.context.span_id


def test_traced_span_decorator_sync():
    @traced_span(span_name="seagent.decorated_sync", attributes_fn=lambda x: {"arg_val": x})
    def compute_something(x: int) -> int:
        return x * 2

    res = compute_something(42)
    assert res == 84

    spans = get_recorded_spans()
    assert len(spans) == 1
    assert spans[0].name == "seagent.decorated_sync"
    assert spans[0].attributes["arg_val"] == 42


@pytest.mark.asyncio
async def test_traced_span_decorator_async():
    @traced_span(span_name="seagent.decorated_async")
    async def async_fetch():
        return "async_result"

    res = await async_fetch()
    assert res == "async_result"

    spans = get_recorded_spans()
    assert len(spans) == 1
    assert spans[0].name == "seagent.decorated_async"


def test_system_components_emit_spans():
    from src.robot_gateway import RobotGateway, SimulatedRobotDriver
    from src.task_graph import TaskGraph, TaskNode

    # 1. Test RobotGateway span emission
    gw = RobotGateway()
    driver = SimulatedRobotDriver(unit_id="ROV-OTEL-001")
    gw.register_driver(driver, is_default=True)
    gw.dispatch_task({"task_id": "otel_task_1", "task_type": "inspection"})

    spans = get_recorded_spans()
    gw_spans = [s for s in spans if s.name == "seagent.robot_gateway.dispatch"]
    assert len(gw_spans) == 1
    assert gw_spans[0].attributes["target_unit"] == "ROV-OTEL-001"
    assert gw_spans[0].attributes["status"] == "SENT"

    # 2. Test TaskGraph span emission
    clear_recorded_spans()
    graph = TaskGraph()
    graph.add_node(TaskNode(node_id="A", task_type="survey"))
    graph.add_node(TaskNode(node_id="B", task_type="inspection"))
    graph.add_dependency("A", "B")
    batches = graph.get_execution_batches()
    assert len(batches) == 2

    graph_spans = get_recorded_spans()
    sched_spans = [s for s in graph_spans if s.name == "seagent.task_graph.schedule"]
    assert len(sched_spans) == 1
    assert sched_spans[0].attributes["node_count"] == 2
    assert sched_spans[0].attributes["batch_count"] == 2


def test_export_spans_as_dicts_and_dev_endpoints():
    from src.observability import clear_recorded_spans, export_spans_as_dicts, trace_span
    from web_backend import app

    clear_recorded_spans()
    with trace_span("seagent.test.export_op", attributes={"attr1": "val1", "num": 42}):
        pass

    dicts = export_spans_as_dicts(limit=10)
    assert len(dicts) == 1
    assert dicts[0]["name"] == "seagent.test.export_op"
    assert dicts[0]["attributes"]["attr1"] == "val1"
    assert dicts[0]["attributes"]["num"] == 42
    assert dicts[0]["trace_id"] != ""
    assert dicts[0]["span_id"] != ""

    # Test dev API endpoints
    client = app.test_client()
    resp = client.get("/api/dev/observability/spans?limit=10")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["ok"] is True
    assert data["spans_count"] >= 1
    assert data["spans"][0]["name"] == "seagent.test.export_op"

    # Test clear endpoint
    resp_clear = client.post("/api/dev/observability/clear")
    assert resp_clear.status_code == 200
    assert resp_clear.get_json()["ok"] is True

    # Spans should now be empty
    assert len(export_spans_as_dicts()) == 0


def test_gen_ai_semantic_conventions_and_privacy_redaction(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from src.llm_backends.base import LLMResponse, ToolCall
    from src.llm_backends.openai_http import OpenAICompatibleBackend
    from src.llm_client import LLMClient
    from src.tools.registry import ToolRegistry

    clear_recorded_spans()
    monkeypatch.delenv("SEAGENT_OTEL_CAPTURE_CONTENT", raising=False)

    backend = OpenAICompatibleBackend(
        base_url="http://127.0.0.1:8001/v1",
        api_key="super-secret-api-token-123",
        model_name="qwen27b",
    )
    fake_raw_resp = SimpleNamespace(
        model="qwen27b",
        usage=SimpleNamespace(prompt_tokens=42, completion_tokens=18, total_tokens=60),
        choices=[
            SimpleNamespace(
                finish_reason="stop",
                message=SimpleNamespace(content="SAFE_REPLY_TEXT", tool_calls=None),
            )
        ],
    )
    fake_openai_client = MagicMock()
    fake_openai_client.chat.completions.create.return_value = fake_raw_resp
    monkeypatch.setattr(backend, "_get_client", lambda: fake_openai_client)

    client = LLMClient(backends={"default": backend})
    out = client.generate_text(
        [{"role": "user", "content": "SECRET_USER_PROMPT_PAYLOAD Bearer tok_xyz"}],
        temperature=0.2,
        max_tokens=256,
    )
    assert out == "SAFE_REPLY_TEXT"

    spans = [s for s in get_recorded_spans() if s.name == "gen_ai.chat"]
    assert len(spans) == 1
    attrs = dict(spans[0].attributes)
    assert attrs["gen_ai.operation.name"] == "chat"
    assert attrs["gen_ai.system"] == "openai"
    assert attrs["gen_ai.request.model"] == "qwen27b"
    assert attrs["gen_ai.response.model"] == "qwen27b"
    assert attrs["gen_ai.usage.input_tokens"] == 42
    assert attrs["gen_ai.usage.output_tokens"] == 18
    assert list(attrs["gen_ai.response.finish_reasons"]) == ["stop"]
    # Opt-in content capture defaults to OFF: no prompt/completion/secret in span attrs
    serialized_attrs = str(attrs)
    assert "SECRET_USER_PROMPT_PAYLOAD" not in serialized_attrs
    assert "SAFE_REPLY_TEXT" not in serialized_attrs
    assert "super-secret-api-token-123" not in serialized_attrs

    # Test ToolRegistry mcp.* span + generate_with_tools
    clear_recorded_spans()
    reg = ToolRegistry.get_instance()

    def _dummy_ping(unit: str) -> str:
        return f"pong:{unit}"

    reg.register(_dummy_ping, name="dummy_ping_otel", description="ping test")
    tool_backend = MagicMock()
    tool_backend.generate.side_effect = [
        LLMResponse(
            text="",
            tool_calls=[ToolCall(id="call_1", name="dummy_ping_otel", arguments='{"unit": "ROV-9"}')],
            finish_reason="tool_calls",
            usage={"input_tokens": 10, "output_tokens": 5},
            model_name="mock-tool-model",
        ),
        LLMResponse(
            text="done",
            tool_calls=None,
            finish_reason="stop",
            usage={"input_tokens": 12, "output_tokens": 4},
            model_name="mock-tool-model",
        ),
    ]
    tool_client = LLMClient(backends={"default": tool_backend})
    tool_res = tool_client.generate_with_tools([{"role": "user", "content": "ping"}])
    assert tool_res.text == "done"

    recorded = get_recorded_spans()
    mcp_spans = [s for s in recorded if s.name == "mcp.tools/call"]
    assert len(mcp_spans) == 1
    assert mcp_spans[0].attributes["mcp.method.name"] == "tools/call"
    assert mcp_spans[0].attributes["mcp.tool.name"] == "dummy_ping_otel"
    assert mcp_spans[0].attributes["mcp.tool.status"] == "success"

    # Opt-in content capture still redacts Bearer tokens
    clear_recorded_spans()
    monkeypatch.setenv("SEAGENT_OTEL_CAPTURE_CONTENT", "1")
    out2 = client.generate_text(
        [{"role": "user", "content": "Check auth Bearer secret_token_abc999"}],
    )
    assert out2 == "SAFE_REPLY_TEXT"
    opt_in_span = [s for s in get_recorded_spans() if s.name == "gen_ai.chat"][-1]
    assert "[REDACTED]" in opt_in_span.attributes["gen_ai.prompt.preview"]
    assert "secret_token_abc999" not in opt_in_span.attributes["gen_ai.prompt.preview"]


def test_task_dispatch_emits_mcp_dispatch_span():
    from types import SimpleNamespace
    from src.dispatch.task_dispatch import _dispatch_completed_task_locked

    clear_recorded_spans()
    mgr = SimpleNamespace(
        final_result={"intent_id": "TI_OTEL_001"},
        task_state={"equipment_unit_id": "SIM-ROV-1"},
        ros2_dispatch={"reason": "legacy_history"},
    )
    res = _dispatch_completed_task_locked(mgr, bridge=None)
    assert res["state"] == "UNKNOWN"

    mcp_spans = [s for s in get_recorded_spans() if s.name == "mcp.task/dispatch"]
    assert len(mcp_spans) == 1
    attrs = dict(mcp_spans[0].attributes)
    assert attrs["mcp.method.name"] == "task/dispatch"
    assert attrs["mcp.tool.name"] == "ros_mcp.dispatch_intent"
    assert attrs["seagent.intent_id"] == "TI_OTEL_001"
    assert attrs["seagent.target_unit"] == "SIM-ROV-1"
    assert attrs["seagent.dispatch.state"] == "UNKNOWN"

