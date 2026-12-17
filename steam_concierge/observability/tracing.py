"""OpenTelemetry distributed tracing setup for Steam Backlog Concierge.

Links end-to-end spans from user query -> coordinator -> parallel/sequential
sub-agents -> Steam tools -> guardrails -> background memory consolidation.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    ConsoleSpanExporter,
    SimpleSpanProcessor,
    SpanExporter,
)

_TRACING_INITIALIZED = False


def configure_tracing(
    *,
    service_name: str = "steam-backlog-concierge",
    exporter_mode: str = "none",
    gcp_project_id: str | None = None,
    custom_exporter: SpanExporter | None = None,
) -> TracerProvider:
    """Configure OpenTelemetry tracing with GCP Cloud Trace, Console, or custom exporter.

    Args:
        service_name: Logical OTel ``service.name`` resource attribute.
        exporter_mode: One of ``gcp``, ``console``, or ``none``.
        gcp_project_id: Optional GCP project ID for Cloud Trace export.
        custom_exporter: Optional explicit ``SpanExporter`` (useful for testing/OTLP).
    """
    global _TRACING_INITIALIZED

    existing_provider = trace.get_tracer_provider()
    if isinstance(existing_provider, TracerProvider):
        provider = existing_provider
    else:
        resource = Resource.create(
            {
                "service.name": service_name,
                "service.version": "0.1.0",
                "service.namespace": "concierge-agents",
            }
        )
        provider = TracerProvider(resource=resource)
        trace.set_tracer_provider(provider)
        _TRACING_INITIALIZED = True

    if custom_exporter is not None:
        provider.add_span_processor(SimpleSpanProcessor(custom_exporter))
    elif exporter_mode == "console":
        provider.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter()))
    elif exporter_mode == "gcp":
        try:
            from opentelemetry.exporter.cloud_trace import CloudTraceSpanExporter

            gcp_exporter = CloudTraceSpanExporter(project_id=gcp_project_id)
            provider.add_span_processor(BatchSpanProcessor(gcp_exporter))
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "Cloud Trace exporter unavailable (%s); continuing with local tracing.",
                type(exc).__name__,
            )

    return provider


def get_tracer(name: str = "steam_concierge") -> trace.Tracer:
    """Return an OpenTelemetry tracer scoped to the given component."""
    return trace.get_tracer(name)


def get_current_trace_context() -> dict[str, str]:
    """Extract current active ``trace_id`` and ``span_id`` hex strings for log correlation."""
    span = trace.get_current_span()
    ctx = span.get_span_context() if span else None
    if ctx is None or not ctx.is_valid:
        return {}
    return {
        "trace_id": format(ctx.trace_id, "032x"),
        "span_id": format(ctx.span_id, "016x"),
    }


@contextmanager
def traced_span(
    name: str,
    attributes: dict[str, Any] | None = None,
    tracer_name: str = "steam_concierge",
) -> Iterator[trace.Span]:
    """Context manager creating a linked OpenTelemetry child span with safe attributes."""
    tracer = get_tracer(tracer_name)
    with tracer.start_as_current_span(name) as span:
        if attributes:
            for key, value in attributes.items():
                if isinstance(value, (bool, str, int, float)):
                    span.set_attribute(key, value)
                elif value is not None:
                    span.set_attribute(key, str(value))
        yield span
