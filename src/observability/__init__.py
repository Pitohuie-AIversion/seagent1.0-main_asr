"""Observability and Distributed Tracing for SEAgent."""

from .tracer import (
    clear_recorded_spans,
    export_spans_as_dicts,
    get_recorded_spans,
    get_tracer,
    is_otel_content_capture_enabled,
    is_tracing_available,
    record_gen_ai_response_attributes,
    trace_gen_ai_call,
    trace_mcp_call,
    trace_span,
    traced_span,
)

__all__ = [
    "clear_recorded_spans",
    "export_spans_as_dicts",
    "get_recorded_spans",
    "get_tracer",
    "is_otel_content_capture_enabled",
    "is_tracing_available",
    "record_gen_ai_response_attributes",
    "trace_gen_ai_call",
    "trace_mcp_call",
    "trace_span",
    "traced_span",
]
