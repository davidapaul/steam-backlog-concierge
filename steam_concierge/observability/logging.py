"""Structured JSON logging with OpenTelemetry trace correlation and active PII scrubbing."""

from __future__ import annotations

import logging
import sys
from typing import Any

import structlog

from steam_concierge.observability.pii_redactor import PiiRedactor
from steam_concierge.observability.tracing import get_current_trace_context

_DEFAULT_REDACTOR = PiiRedactor()


def _add_gcp_severity(
    _logger: Any,
    method_name: str,
    event_dict: dict[str, Any],
) -> dict[str, Any]:
    """Attach Google Cloud Logging–compatible ``severity`` alongside standard level."""
    mapping = {
        "debug": "DEBUG",
        "info": "INFO",
        "warning": "WARNING",
        "warn": "WARNING",
        "error": "ERROR",
        "exception": "ERROR",
        "critical": "CRITICAL",
    }
    event_dict["severity"] = mapping.get(method_name.lower(), "INFO")
    return event_dict


def _inject_trace_context(
    _logger: Any,
    _method_name: str,
    event_dict: dict[str, Any],
) -> dict[str, Any]:
    """Attach active OpenTelemetry ``trace_id`` and ``span_id`` to every JSON log entry."""
    trace_ctx = get_current_trace_context()
    if trace_ctx:
        event_dict.setdefault("trace_id", trace_ctx["trace_id"])
        event_dict.setdefault("span_id", trace_ctx["span_id"])
    return event_dict


def _make_pii_scrubbing_processor(redactor: PiiRedactor):
    """Build a structlog processor that scrubs PII/secrets from every log event."""

    def _scrub_pii(
        _logger: Any,
        _method_name: str,
        event_dict: dict[str, Any],
    ) -> dict[str, Any]:
        result = redactor.redact_object(event_dict)
        sanitized = result.sanitized
        if result.redaction_count > 0:
            sanitized["pii_redacted_fields"] = list(result.categories)
        return sanitized

    return _scrub_pii


def configure_structured_logging(
    *,
    log_level: str = "INFO",
    redactor: PiiRedactor | None = None,
    stream: Any | None = None,
) -> None:
    """Configure single-line structured JSON logging across stdlib and structlog."""
    active_redactor = redactor or _DEFAULT_REDACTOR
    level_value = getattr(logging, log_level.upper(), logging.INFO)

    logging.basicConfig(
        format="%(message)s",
        stream=stream or sys.stdout,
        level=level_value,
        force=True,
    )

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            _add_gcp_severity,
            _inject_trace_context,
            _make_pii_scrubbing_processor(active_redactor),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(sort_keys=True),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(level_value),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(file=stream or sys.stdout),
        cache_logger_on_first_use=False,
    )


def get_logger(component: str) -> structlog.stdlib.BoundLogger:
    """Return a structured JSON logger bound with its logical component name."""
    return structlog.get_logger().bind(component=component)
