"""ADK BasePlugin for structured JSON logging, Intent-vs-Outcome capture, and OTel tracing.

Hooks into every ADK lifecycle phase (run, agent, model, tool) to:
1. Open and close linked OpenTelemetry spans for distributed tracing.
2. Emit paired structured JSON records: ``phase='intent'`` before execution and
   ``phase='outcome'`` after execution (or on error), linked by ``correlation_id``.
3. Trigger non-blocking background memory consolidation after completed runs.
"""

from __future__ import annotations

import time
import uuid
from typing import Any

from google.adk.agents.base_agent import BaseAgent
from google.adk.agents.callback_context import CallbackContext
from google.adk.agents.invocation_context import InvocationContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.plugins.base_plugin import BasePlugin
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext
from google.genai import types
from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.trace import Span, Status, StatusCode

from steam_concierge.observability.logging import get_logger
from steam_concierge.observability.pii_redactor import PiiRedactor
from steam_concierge.observability.tracing import get_tracer


class AgentOpsObservabilityPlugin(BasePlugin):
    """Cross-cutting ADK plugin recording Intent vs. Outcome telemetry and OTel spans."""

    def __init__(
        self,
        *,
        name: str = "agentops_observability_plugin",
        redactor: PiiRedactor | None = None,
        memory_consolidator: Any | None = None,
    ) -> None:
        super().__init__(name=name)
        self._logger = get_logger("agentops.observability")
        self._tracer = get_tracer("steam_concierge.adk")
        self._redactor = redactor or PiiRedactor()
        self._memory_consolidator = memory_consolidator

        # Active span & timing registries keyed by invocation/agent/tool correlation key
        self._run_spans: dict[str, tuple[Span, Any, float, str]] = {}
        self._agent_spans: dict[str, tuple[Span, Any, float, str]] = {}
        self._model_spans: dict[str, tuple[Span, Any, float, str]] = {}
        self._tool_spans: dict[str, tuple[Span, Any, float, str]] = {}

    def _safe_summary(self, value: Any, max_chars: int = 300) -> Any:
        redacted = self._redactor.redact_object(value).sanitized
        text = str(redacted)
        if len(text) > max_chars:
            return text[:max_chars] + "...[truncated]"
        return redacted

    async def before_run_callback(
        self,
        *,
        invocation_context: InvocationContext,
    ) -> types.Content | None:
        invocation_id = invocation_context.invocation_id
        session_id = invocation_context.session.id if invocation_context.session else "unknown"
        correlation_id = f"run-{uuid.uuid4().hex[:12]}"

        span = self._tracer.start_span(
            "concierge.invocation",
            attributes={
                "adk.invocation_id": invocation_id,
                "adk.session_id": session_id,
                "agentops.correlation_id": correlation_id,
            },
        )
        token = otel_context.attach(trace.set_span_in_context(span))
        self._run_spans[invocation_id] = (span, token, time.perf_counter(), correlation_id)

        self._logger.info(
            "invocation_intent",
            phase="intent",
            correlation_id=correlation_id,
            invocation_id=invocation_id,
            session_id=session_id,
            intended_action="process_concierge_request",
        )
        return None

    async def after_run_callback(
        self,
        *,
        invocation_context: InvocationContext,
    ) -> None:
        invocation_id = invocation_context.invocation_id
        session = invocation_context.session
        session_id = session.id if session else "unknown"
        entry = self._run_spans.pop(invocation_id, None)
        latency_ms = 0.0
        correlation_id = "unknown"

        if entry is not None:
            span, token, start_ts, correlation_id = entry
            latency_ms = round((time.perf_counter() - start_ts) * 1000, 2)
            span.set_attribute("agentops.latency_ms", latency_ms)
            span.set_status(Status(StatusCode.OK))
            span.end()
            otel_context.detach(token)

        self._logger.info(
            "invocation_outcome",
            phase="outcome",
            correlation_id=correlation_id,
            invocation_id=invocation_id,
            session_id=session_id,
            status="success",
            intent_fulfilled=True,
            latency_ms=latency_ms,
        )

        # Schedule non-blocking background memory consolidation without delaying the response.
        if self._memory_consolidator is not None and session is not None:
            self._memory_consolidator.schedule_session_consolidation(
                session=session,
                memory_service=invocation_context.memory_service,
            )

    async def before_agent_callback(
        self,
        *,
        agent: BaseAgent,
        callback_context: CallbackContext,
    ) -> types.Content | None:
        key = f"{callback_context.invocation_id}:{agent.name}"
        correlation_id = f"agt-{uuid.uuid4().hex[:12]}"
        model_name = str(getattr(agent, "model", "workflow_orchestrator"))

        span = self._tracer.start_span(
            f"agent.{agent.name}",
            attributes={
                "adk.agent_name": agent.name,
                "adk.model": model_name,
                "agentops.correlation_id": correlation_id,
            },
        )
        token = otel_context.attach(trace.set_span_in_context(span))
        self._agent_spans[key] = (span, token, time.perf_counter(), correlation_id)

        self._logger.info(
            "agent_intent",
            phase="intent",
            correlation_id=correlation_id,
            agent_name=agent.name,
            model_name=model_name,
            intended_action=f"execute_agent:{agent.name}",
            invocation_id=callback_context.invocation_id,
        )
        return None

    async def after_agent_callback(
        self,
        *,
        agent: BaseAgent,
        callback_context: CallbackContext,
    ) -> types.Content | None:
        key = f"{callback_context.invocation_id}:{agent.name}"
        entry = self._agent_spans.pop(key, None)
        latency_ms = 0.0
        correlation_id = "unknown"

        if entry is not None:
            span, token, start_ts, correlation_id = entry
            latency_ms = round((time.perf_counter() - start_ts) * 1000, 2)
            span.set_attribute("agentops.latency_ms", latency_ms)
            span.set_status(Status(StatusCode.OK))
            span.end()
            otel_context.detach(token)

        self._logger.info(
            "agent_outcome",
            phase="outcome",
            correlation_id=correlation_id,
            agent_name=agent.name,
            status="success",
            intent_fulfilled=True,
            latency_ms=latency_ms,
            invocation_id=callback_context.invocation_id,
        )
        return None

    async def before_model_callback(
        self,
        *,
        callback_context: CallbackContext,
        llm_request: LlmRequest,
    ) -> LlmResponse | None:
        key = f"{callback_context.invocation_id}:{callback_context.agent_name}"
        correlation_id = f"llm-{uuid.uuid4().hex[:12]}"
        model_name = llm_request.model or "unspecified"

        span = self._tracer.start_span(
            f"llm.{model_name}",
            attributes={
                "adk.agent_name": callback_context.agent_name,
                "llm.model": model_name,
                "llm.message_count": len(llm_request.contents or []),
                "agentops.correlation_id": correlation_id,
            },
        )
        token = otel_context.attach(trace.set_span_in_context(span))
        self._model_spans[key] = (span, token, time.perf_counter(), correlation_id)

        self._logger.info(
            "model_intent",
            phase="intent",
            correlation_id=correlation_id,
            agent_name=callback_context.agent_name,
            model_name=model_name,
            message_count=len(llm_request.contents or []),
            intended_action="generate_llm_response",
        )
        return None

    async def after_model_callback(
        self,
        *,
        callback_context: CallbackContext,
        llm_response: LlmResponse,
    ) -> LlmResponse | None:
        key = f"{callback_context.invocation_id}:{callback_context.agent_name}"
        entry = self._model_spans.pop(key, None)
        latency_ms = 0.0
        correlation_id = "unknown"

        has_error = bool(getattr(llm_response, "error_code", None))
        if entry is not None:
            span, token, start_ts, correlation_id = entry
            latency_ms = round((time.perf_counter() - start_ts) * 1000, 2)
            span.set_attribute("agentops.latency_ms", latency_ms)
            span.set_status(Status(StatusCode.ERROR if has_error else StatusCode.OK))
            span.end()
            otel_context.detach(token)

        self._logger.info(
            "model_outcome",
            phase="outcome",
            correlation_id=correlation_id,
            agent_name=callback_context.agent_name,
            status="error" if has_error else "success",
            intent_fulfilled=not has_error,
            error_code=getattr(llm_response, "error_code", None),
            latency_ms=latency_ms,
        )
        return None

    async def before_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
    ) -> dict[str, Any] | None:
        key = f"{tool_context.invocation_id}:{tool.name}:{tool_context.function_call_id or 'call'}"
        correlation_id = f"tol-{uuid.uuid4().hex[:12]}"
        sanitized_args = self._safe_summary(tool_args)

        span = self._tracer.start_span(
            f"tool.{tool.name}",
            attributes={
                "adk.tool_name": tool.name,
                "adk.agent_name": tool_context.agent_name,
                "agentops.correlation_id": correlation_id,
            },
        )
        token = otel_context.attach(trace.set_span_in_context(span))
        self._tool_spans[key] = (span, token, time.perf_counter(), correlation_id)

        self._logger.info(
            "tool_intent",
            phase="intent",
            correlation_id=correlation_id,
            agent_name=tool_context.agent_name,
            tool_name=tool.name,
            intended_action=f"invoke_tool:{tool.name}",
            tool_args=sanitized_args,
        )
        return None

    async def after_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
        result: dict[str, Any],
    ) -> dict[str, Any] | None:
        key = f"{tool_context.invocation_id}:{tool.name}:{tool_context.function_call_id or 'call'}"
        entry = self._tool_spans.pop(key, None)
        latency_ms = 0.0
        correlation_id = "unknown"

        outcome_status = result.get("status", "success") if isinstance(result, dict) else "success"
        intent_fulfilled = outcome_status in {"success", "approved"}
        error_code = result.get("error_code") if isinstance(result, dict) else None

        if entry is not None:
            span, token, start_ts, correlation_id = entry
            latency_ms = round((time.perf_counter() - start_ts) * 1000, 2)
            span.set_attribute("agentops.latency_ms", latency_ms)
            span.set_attribute("agentops.outcome_status", str(outcome_status))
            span.set_attribute("agentops.intent_fulfilled", intent_fulfilled)
            if outcome_status == "error":
                span.set_status(Status(StatusCode.ERROR, str(error_code or "tool_error")))
            else:
                span.set_status(Status(StatusCode.OK))
            span.end()
            otel_context.detach(token)

        self._logger.info(
            "tool_outcome",
            phase="outcome",
            correlation_id=correlation_id,
            agent_name=tool_context.agent_name,
            tool_name=tool.name,
            status=outcome_status,
            intent_fulfilled=intent_fulfilled,
            error_code=error_code,
            latency_ms=latency_ms,
            result_summary=self._safe_summary(result, max_chars=240),
        )
        return None

    async def on_tool_error_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
        error: Exception,
    ) -> dict[str, Any] | None:
        key = f"{tool_context.invocation_id}:{tool.name}:{tool_context.function_call_id or 'call'}"
        entry = self._tool_spans.pop(key, None)
        latency_ms = 0.0
        correlation_id = "unknown"

        if entry is not None:
            span, token, start_ts, correlation_id = entry
            latency_ms = round((time.perf_counter() - start_ts) * 1000, 2)
            span.record_exception(error)
            span.set_status(Status(StatusCode.ERROR, type(error).__name__))
            span.end()
            otel_context.detach(token)

        self._logger.error(
            "tool_outcome",
            phase="outcome",
            correlation_id=correlation_id,
            agent_name=tool_context.agent_name,
            tool_name=tool.name,
            status="exception",
            intent_fulfilled=False,
            error_type=type(error).__name__,
            error_detail=self._safe_summary(str(error), max_chars=200),
            latency_ms=latency_ms,
        )
        return None
