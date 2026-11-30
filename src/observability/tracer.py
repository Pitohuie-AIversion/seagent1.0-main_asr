"""OpenTelemetry Distributed Tracing and Observability for SEAgent."""
from __future__ import annotations

import functools
import inspect
import logging
import os
import re
from contextlib import contextmanager
from typing import Any, Callable, Generator

logger = logging.getLogger(__name__)

# Try importing OpenTelemetry components
_OTEL_AVAILABLE = False
_in_memory_exporter = None
_tracer_provider = None

try:
    from opentelemetry import trace as otel_trace
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor

    try:
        from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    except ImportError:
        from opentelemetry.sdk.trace.export import InMemorySpanExporter

    from opentelemetry.trace import Status, StatusCode

    _in_memory_exporter = InMemorySpanExporter()
    _tracer_provider = TracerProvider()
    _tracer_provider.add_span_processor(SimpleSpanProcessor(_in_memory_exporter))

    # Optional remote OTLP exporter if configured in environment
    otlp_endpoint = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT")
    if otlp_endpoint:
        try:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

            _tracer_provider.add_span_processor(SimpleSpanProcessor(OTLPSpanExporter(endpoint=otlp_endpoint)))
            logger.info("[Observability] Configured OTLP Span Exporter to %s", otlp_endpoint)
        except Exception as exc:
            logger.warning("[Observability] Could not initialize OTLP exporter: %s", exc)

    otel_trace.set_tracer_provider(_tracer_provider)
    _OTEL_AVAILABLE = True
except Exception as exc:
    logger.debug("[Observability] OpenTelemetry SDK running in fallback mode: %s", exc)
    _OTEL_AVAILABLE = False


class _NoOpSpan:
    """Fallback span when OpenTelemetry is unavailable or inactive."""

    def set_attribute(self, key: str, value: Any) -> None:
        pass

    def set_attributes(self, attributes: dict[str, Any]) -> None:
        pass

    def record_exception(self, exception: BaseException) -> None:
        pass

    def set_status(self, status: Any, description: str | None = None) -> None:
        pass


def is_tracing_available() -> bool:
    """Return True if OpenTelemetry SDK is active and configured."""
    return _OTEL_AVAILABLE


def get_tracer(name: str = "seagent"):
    """Get an OpenTelemetry tracer instance or dummy tracer."""
    if _OTEL_AVAILABLE:
        return otel_trace.get_tracer(name)
    return None


def get_recorded_spans():
    """Retrieve all recorded spans from the in-memory exporter (for tests & debugging)."""
    if _in_memory_exporter is not None:
        return _in_memory_exporter.get_finished_spans()
    return []


def clear_recorded_spans() -> None:
    """Clear all finished spans from the in-memory exporter."""
    if _in_memory_exporter is not None:
        _in_memory_exporter.clear()


def export_spans_as_dicts(limit: int = 50) -> list[dict[str, Any]]:
    """Export recorded in-memory spans as JSON-serializable dictionaries."""
    spans = get_recorded_spans()
    result = []
    for s in spans[-limit:]:
        trace_id = f"{s.context.trace_id:032x}" if getattr(s, "context", None) else ""
        span_id = f"{s.context.span_id:016x}" if getattr(s, "context", None) else ""
        parent_id = None
        if getattr(s, "parent", None) and hasattr(s.parent, "span_id"):
            parent_id = f"{s.parent.span_id:016x}"

        duration_ms = None
        if getattr(s, "start_time", None) and getattr(s, "end_time", None):
            duration_ms = round((s.end_time - s.start_time) / 1e6, 2)

        status_str = "OK"
        if getattr(s, "status", None):
            if hasattr(s.status, "status_code"):
                status_str = str(s.status.status_code.name)
            else:
                status_str = str(s.status)

        result.append({
            "name": getattr(s, "name", "unknown"),
            "trace_id": trace_id,
            "span_id": span_id,
            "parent_id": parent_id,
            "start_time_ns": getattr(s, "start_time", None),
            "end_time_ns": getattr(s, "end_time", None),
            "duration_ms": duration_ms,
            "status": status_str,
            "attributes": dict(getattr(s, "attributes", None) or {}),
        })
    return result



def _coerce_otel_attr_value(value: Any) -> Any:
    if isinstance(value, (bool, str, int, float)):
        return value
    if isinstance(value, (list, tuple)) and all(isinstance(item, (bool, str, int, float)) for item in value):
        return list(value)
    return str(value)


def is_otel_content_capture_enabled() -> bool:
    """Return True only when explicit opt-in content capture is enabled."""
    return os.getenv("SEAGENT_OTEL_CAPTURE_CONTENT", "0").strip().lower() in {
        "1", "true", "yes", "on",
    }


def _redact_debug_text(text: str, max_chars: int = 256) -> str:
    redacted = re.sub(r"(Bearer\s+)[A-Za-z0-9._-]+", r"\1[REDACTED]", text, flags=re.IGNORECASE)
    redacted = re.sub(
        r"((?:api[_-]?key|token|secret|password)\s*[:=]\s*)['\"]?[^\s,'\";]+['\"]?",
        r"\1[REDACTED]",
        redacted,
        flags=re.IGNORECASE,
    )
    return redacted[:max_chars]


@contextmanager
def trace_span(
    name: str,
    attributes: dict[str, Any] | None = None,
    tracer_name: str = "seagent",
) -> Generator[Any, None, None]:
    """Context manager to trace a code block with OpenTelemetry span semantics."""
    if not _OTEL_AVAILABLE:
        yield _NoOpSpan()
        return

    tracer = otel_trace.get_tracer(tracer_name)
    with tracer.start_as_current_span(name) as span:
        if attributes:
            for k, v in attributes.items():
                if v is not None:
                    span.set_attribute(k, _coerce_otel_attr_value(v))
        try:
            yield span
        except Exception as exc:
            span.record_exception(exc)
            span.set_status(Status(StatusCode.ERROR, str(exc)))
            raise


def record_gen_ai_response_attributes(
    span: Any,
    *,
    finish_reason: str | None = None,
    usage: dict[str, Any] | None = None,
    model_name: str | None = None,
    response_text: str | None = None,
) -> None:
    """Attach standard OpenTelemetry ``gen_ai.*`` response & token-usage attributes."""
    if span is None:
        return
    if model_name:
        span.set_attribute("gen_ai.response.model", str(model_name))
    if finish_reason:
        span.set_attribute("gen_ai.response.finish_reasons", [str(finish_reason)])
    if isinstance(usage, dict):
        in_tok = usage.get("input_tokens")
        out_tok = usage.get("output_tokens")
        if isinstance(in_tok, int) and not isinstance(in_tok, bool):
            span.set_attribute("gen_ai.usage.input_tokens", in_tok)
        if isinstance(out_tok, int) and not isinstance(out_tok, bool):
            span.set_attribute("gen_ai.usage.output_tokens", out_tok)
    if response_text and is_otel_content_capture_enabled():
        span.set_attribute("gen_ai.completion.preview", _redact_debug_text(str(response_text)))


@contextmanager
def trace_gen_ai_call(
    operation_name: str = "chat",
    *,
    system: str = "seagent",
    model: str | None = None,
    temperature: float | None = None,
    max_tokens: int | None = None,
    role: str | None = None,
    response_mode: str | None = None,
    prompt_messages: list[dict[str, Any]] | None = None,
) -> Generator[Any, None, None]:
    """Trace an LLM inference call using OpenTelemetry GenAI semantic conventions.

    Prompts and completions are strictly omitted by default and only captured
    (redacted & truncated) when ``SEAGENT_OTEL_CAPTURE_CONTENT=1`` is explicitly set.
    """
    attrs: dict[str, Any] = {
        "gen_ai.operation.name": operation_name,
        "gen_ai.system": system,
    }
    if model:
        attrs["gen_ai.request.model"] = str(model)
    if temperature is not None:
        attrs["gen_ai.request.temperature"] = float(temperature)
    if max_tokens is not None:
        attrs["gen_ai.request.max_tokens"] = int(max_tokens)
    if role:
        attrs["seagent.model_role"] = str(role)
    if response_mode:
        attrs["seagent.response_mode"] = str(response_mode)
    if prompt_messages and is_otel_content_capture_enabled():
        last_user = next(
            (str(m.get("content", "")) for m in reversed(prompt_messages) if m.get("role") == "user"),
            "",
        )
        if last_user:
            attrs["gen_ai.prompt.preview"] = _redact_debug_text(last_user)

    span_name = f"gen_ai.{operation_name}"
    with trace_span(span_name, attributes=attrs) as span:
        yield span


@contextmanager
def trace_mcp_call(
    method_name: str,
    *,
    tool_name: str | None = None,
    target_unit: str | None = None,
    intent_id: str | None = None,
    attributes: dict[str, Any] | None = None,
) -> Generator[Any, None, None]:
    """Trace an MCP tool or ROS 2 MCP bridge operation using ``mcp.*`` conventions."""
    attrs: dict[str, Any] = {
        "mcp.method.name": method_name,
    }
    if tool_name:
        attrs["mcp.tool.name"] = str(tool_name)
    if target_unit:
        attrs["seagent.target_unit"] = str(target_unit)
    if intent_id:
        attrs["seagent.intent_id"] = str(intent_id)
    if attributes:
        attrs.update(attributes)

    with trace_span(f"mcp.{method_name}", attributes=attrs) as span:
        yield span


def traced_span(
    span_name: str | None = None,
    tracer_name: str = "seagent",
    attributes_fn: Callable[..., dict[str, Any]] | None = None,
):
    """Decorator to automatically wrap a function execution in an OpenTelemetry span."""

    def decorator(fn: Callable):
        name = span_name or f"{fn.__module__}.{fn.__qualname__}"

        if inspect.iscoroutinefunction(fn):

            @functools.wraps(fn)
            async def async_wrapper(*args, **kwargs):
                attrs = None
                if attributes_fn:
                    try:
                        attrs = attributes_fn(*args, **kwargs)
                    except Exception:
                        pass
                with trace_span(name, attributes=attrs, tracer_name=tracer_name) as span:
                    result = await fn(*args, **kwargs)
                    return result

            return async_wrapper
        else:

            @functools.wraps(fn)
            def sync_wrapper(*args, **kwargs):
                attrs = None
                if attributes_fn:
                    try:
                        attrs = attributes_fn(*args, **kwargs)
                    except Exception:
                        pass
                with trace_span(name, attributes=attrs, tracer_name=tracer_name) as span:
                    result = fn(*args, **kwargs)
                    return result

            return sync_wrapper

    return decorator
