"""Tests for Categories 2, 3 & 4: Multi-Agent Topology, Model Routing, Compaction, Logs & OTel."""

from __future__ import annotations

import io
import json
from types import SimpleNamespace

import pytest
from google.adk.agents import LlmAgent, LoopAgent, ParallelAgent, SequentialAgent
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from steam_concierge.agent import build_concierge_app
from steam_concierge.observability.logging import configure_structured_logging
from steam_concierge.observability.plugin import AgentOpsObservabilityPlugin
from steam_concierge.observability.tracing import configure_tracing


def _walk_agents(agent) -> dict[str, object]:
    found = {agent.name: agent}
    for sub in getattr(agent, "sub_agents", None) or []:
        found.update(_walk_agents(sub))
    return found


def test_multi_agent_patterns_strategic_routing_and_compaction(isolated_settings) -> None:
    """Verify multi-agent architecture, Flash-vs-Pro routing, compaction, caching, and plugins."""
    cfg = isolated_settings.model_copy(update={"enable_context_caching": True})
    concierge_app, _ = build_concierge_app(cfg)

    agents = _walk_agents(concierge_app.root_agent)
    assert isinstance(agents["steam_concierge_coordinator"], LlmAgent)
    assert isinstance(agents["recommendation_workflow"], SequentialAgent)
    assert isinstance(agents["context_gathering_stage"], ParallelAgent)
    assert isinstance(agents["plan_and_critique_loop"], LoopAgent)
    assert isinstance(agents["backlog_action_agent"], LlmAgent)

    # Strategic model routing: Pro reserved for complex multi-constraint schedule planning
    assert agents["schedule_planner_agent"].model == "gemini-2.5-pro"
    assert agents["steam_concierge_coordinator"].model == "gemini-2.5-flash"
    assert agents["library_inventory_agent"].model == "gemini-2.5-flash"
    assert agents["taste_novelty_agent"].model == "gemini-2.5-flash"
    assert agents["recommendation_critic_agent"].model == "gemini-2.5-flash"
    assert agents["concierge_presenter_agent"].model == "gemini-2.5-flash"
    assert agents["backlog_action_agent"].model == "gemini-2.5-flash"

    # Compaction, caching, resumability & plugins
    assert concierge_app.events_compaction_config is not None
    assert concierge_app.events_compaction_config.compaction_interval == 4
    assert concierge_app.context_cache_config is not None
    assert concierge_app.resumability_config.is_resumable is True
    plugin_names = [p.name for p in concierge_app.plugins]
    assert "security_and_policy_plugin" in plugin_names
    assert "agentops_observability_plugin" in plugin_names
    assert "reflect_retry_tool_plugin" in plugin_names


@pytest.mark.asyncio
async def test_structured_json_intent_vs_outcome_logging_and_otel_spans() -> None:
    """Observability plugin emits paired intent/outcome JSON logs with PII scrubbed and linked OTel spans."""
    span_exporter = InMemorySpanExporter()
    configure_tracing(service_name="steam-concierge-test", custom_exporter=span_exporter)

    log_stream = io.StringIO()
    configure_structured_logging(log_level="INFO", stream=log_stream)

    plugin = AgentOpsObservabilityPlugin()
    tool = SimpleNamespace(name="filter_backlog_games_by_schedule_and_mood")
    tool_ctx = SimpleNamespace(
        invocation_id="inv-trace-1",
        agent_name="library_inventory_agent",
        function_call_id="fc-99",
    )

    await plugin.before_tool_callback(
        tool=tool,  # type: ignore[arg-type]
        tool_args={"available_minutes_per_session": 30, "note": "secret@example.com"},
        tool_context=tool_ctx,  # type: ignore[arg-type]
    )
    await plugin.after_tool_callback(
        tool=tool,  # type: ignore[arg-type]
        tool_args={"available_minutes_per_session": 30},
        tool_context=tool_ctx,  # type: ignore[arg-type]
        result={"status": "success", "matched_count": 4},
    )

    lines = [line for line in log_stream.getvalue().splitlines() if line.strip()]
    records = [json.loads(line) for line in lines]
    assert len(records) == 2

    intent_log, outcome_log = records[0], records[1]
    assert intent_log["phase"] == "intent"
    assert outcome_log["phase"] == "outcome"
    assert intent_log["correlation_id"] == outcome_log["correlation_id"]
    assert outcome_log["intent_fulfilled"] is True
    assert "trace_id" in intent_log and "span_id" in intent_log
    assert "secret@example.com" not in json.dumps(intent_log)
    assert "[REDACTED_EMAIL]" in json.dumps(intent_log)

    finished_spans = span_exporter.get_finished_spans()
    assert any(
        span.name == "tool.filter_backlog_games_by_schedule_and_mood" for span in finished_spans
    )
