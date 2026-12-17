"""Multi-agent ADK orchestration and App entrypoint for Steam Backlog Concierge.

Exports both ``root_agent`` and ``app`` for seamless discovery by ``adk web``,
``adk run``, ``adk eval``, and ``adk deploy`` while wiring:
- Multi-agent topology: Coordinator -> SequentialAgent(ParallelAgent + LoopAgent + Presenter) + Action Agent
- Strategic Gemini Model Routing (Flash for fast tasks; Pro for complex schedule reasoning)
- History Compaction (``EventsCompactionConfig`` + ``LlmEventSummarizer``) & optional ``ContextCacheConfig``
- Resumability (``ResumabilityConfig``) for Human-in-the-Loop confirmation pause/resume
- Cross-cutting ADK plugins: ``SecurityAndPolicyPlugin``, ``AgentOpsObservabilityPlugin``,
  and ``ReflectAndRetryToolPlugin``
"""

from __future__ import annotations

from dotenv import load_dotenv
from google.adk.agents import LlmAgent, LoopAgent, ParallelAgent, SequentialAgent
from google.adk.agents.context_cache_config import ContextCacheConfig
from google.adk.apps.app import App, EventsCompactionConfig, ResumabilityConfig
from google.adk.apps.llm_event_summarizer import LlmEventSummarizer
from google.adk.models import Gemini
from google.adk.plugins import ReflectAndRetryToolPlugin

from steam_concierge.config import AppSettings, ModelTier
from steam_concierge.guardrails.policy_plugin import SecurityAndPolicyPlugin
from steam_concierge.observability.logging import configure_structured_logging
from steam_concierge.observability.plugin import AgentOpsObservabilityPlugin
from steam_concierge.observability.tracing import configure_tracing
from steam_concierge.prompts import (
    BACKLOG_ACTION_INSTRUCTION,
    CONCIERGE_PRESENTER_INSTRUCTION,
    COORDINATOR_INSTRUCTION,
    LIBRARY_INVENTORY_INSTRUCTION,
    RECOMMENDATION_CRITIC_INSTRUCTION,
    SCHEDULE_PLANNER_INSTRUCTION,
    TASTE_NOVELTY_INSTRUCTION,
)
from steam_concierge.schemas import WeeklyPlayPlanOutput
from steam_concierge.tools import (
    bulk_archive_stale_backlog_games,
    calculate_genre_novelty_and_variety_scores,
    fetch_steam_library_catalog,
    filter_backlog_games_by_schedule_and_mood,
    inspect_steam_game_session_profile,
    record_completed_play_session_feedback,
    reset_player_taste_memory_profile,
    schedule_weekly_game_play_blocks,
    search_player_taste_and_fatigue_memory,
    submit_recommendation_critique_verdict,
    update_backlog_game_priority_tier,
)
from steam_concierge.tools.runtime_context import ConciergeRuntime, build_runtime, set_runtime

load_dotenv()


def build_root_agent(settings: AppSettings) -> LlmAgent:
    """Construct the multi-agent Steam Backlog Concierge ADK agent tree."""
    router = settings.model_router

    # Stage 1 (Parallel Fan-Out): Library Discovery + Taste/Novelty Analysis on Flash
    library_inventory_agent = LlmAgent(
        name="library_inventory_agent",
        model=router.model_for(ModelTier.FAST_RETRIEVAL),
        description="Fetches owned Steam games and filters candidates by schedule, energy, and mood.",
        instruction=LIBRARY_INVENTORY_INSTRUCTION,
        tools=[
            fetch_steam_library_catalog,
            filter_backlog_games_by_schedule_and_mood,
            inspect_steam_game_session_profile,
        ],
        output_key="library_inventory_summary",
    )

    taste_novelty_agent = LlmAgent(
        name="taste_novelty_agent",
        model=router.model_for(ModelTier.FAST_RETRIEVAL),
        description="Queries persistent taste memory and scores backlog novelty against genre fatigue.",
        instruction=TASTE_NOVELTY_INSTRUCTION,
        tools=[
            search_player_taste_and_fatigue_memory,
            fetch_steam_library_catalog,
            calculate_genre_novelty_and_variety_scores,
        ],
        output_key="taste_novelty_summary",
    )

    context_gathering_stage = ParallelAgent(
        name="context_gathering_stage",
        description="Runs Steam library filtering and persistent taste/novelty retrieval concurrently.",
        sub_agents=[library_inventory_agent, taste_novelty_agent],
    )

    # Stage 2 (Self-Eval Loop): Pro Planner -> Flash Critic with structured JSON contracts
    schedule_planner_agent = LlmAgent(
        name="schedule_planner_agent",
        model=router.model_for(ModelTier.COMPLEX_PLANNING),
        description="Synthesizes multi-constraint schedule-fitted, novelty-balanced play plans.",
        instruction=SCHEDULE_PLANNER_INSTRUCTION,
        output_schema=WeeklyPlayPlanOutput,
        output_key="draft_play_plan",
    )

    recommendation_critic_agent = LlmAgent(
        name="recommendation_critic_agent",
        model=router.model_for(ModelTier.SELF_EVAL_CRITIC),
        description="Self-evaluates draft plans for Steam ownership, time fit, novelty, and mood.",
        instruction=RECOMMENDATION_CRITIC_INSTRUCTION,
        tools=[submit_recommendation_critique_verdict],
        output_key="critique_feedback",
    )

    plan_and_critique_loop = LoopAgent(
        name="plan_and_critique_loop",
        description="Iteratively plans and self-critiques recommendations until policy checks pass.",
        sub_agents=[schedule_planner_agent, recommendation_critic_agent],
        max_iterations=2,
    )

    # Stage 3 (Presentation): Concise, warm concierge briefing on Flash
    concierge_presenter_agent = LlmAgent(
        name="concierge_presenter_agent",
        model=router.model_for(ModelTier.FAST_PRESENTATION),
        description="Formats the verified recommendation plan into an actionable player briefing.",
        instruction=CONCIERGE_PRESENTER_INSTRUCTION,
    )

    recommendation_workflow = SequentialAgent(
        name="recommendation_workflow",
        description=(
            "End-to-end game recommendation pipeline: parallel library & taste analysis, "
            "Pro schedule planning with Flash self-eval critique loop, and final presentation."
        ),
        sub_agents=[
            context_gathering_stage,
            plan_and_critique_loop,
            concierge_presenter_agent,
        ],
    )

    # Specialist Action Sub-Agent: Session logging, priority shelves, and HITL destructive actions
    backlog_action_agent = LlmAgent(
        name="backlog_action_agent",
        model=router.model_for(ModelTier.ACTION_EXECUTION),
        description=(
            "Logs completed play sessions, updates backlog priority tiers, saves weekly schedules, "
            "and executes HITL-confirmed bulk archiving or taste-memory resets."
        ),
        instruction=BACKLOG_ACTION_INSTRUCTION,
        tools=[
            fetch_steam_library_catalog,
            record_completed_play_session_feedback,
            update_backlog_game_priority_tier,
            schedule_weekly_game_play_blocks,
            bulk_archive_stale_backlog_games,
            reset_player_taste_memory_profile,
        ],
    )

    # Root Coordinator / Dispatcher Agent
    return LlmAgent(
        name="steam_concierge_coordinator",
        model=router.model_for(ModelTier.FAST_TRIAGE),
        description="Concierge coordinator routing Steam backlog planning and management tasks.",
        instruction=COORDINATOR_INSTRUCTION,
        sub_agents=[recommendation_workflow, backlog_action_agent],
    )


def build_concierge_app(
    settings: AppSettings | None = None,
    runtime: ConciergeRuntime | None = None,
) -> tuple[App, ConciergeRuntime]:
    """Assemble the complete ADK ``App`` with compaction, caching, resumability, and plugins."""
    cfg = settings or AppSettings.from_env()
    active_runtime = runtime or build_runtime(cfg)
    set_runtime(active_runtime)

    configure_tracing(
        service_name="steam-backlog-concierge",
        exporter_mode=cfg.otel_exporter,
        gcp_project_id=cfg.gcp_project_id,
    )
    configure_structured_logging(
        log_level=cfg.log_level,
        redactor=active_runtime.redactor,
    )

    router = cfg.model_router
    coordinator = build_root_agent(cfg)

    compaction_config = EventsCompactionConfig(
        summarizer=LlmEventSummarizer(
            llm=Gemini(model=router.model_for(ModelTier.HISTORY_COMPACTION))
        ),
        compaction_interval=cfg.compaction_interval,
        overlap_size=cfg.compaction_overlap_size,
        token_threshold=12000,
        event_retention_size=2,
    )

    cache_config = (
        ContextCacheConfig(min_tokens=2048, ttl_seconds=600, cache_intervals=10)
        if cfg.enable_context_caching
        else None
    )

    plugins = [
        SecurityAndPolicyPlugin(
            redactor=active_runtime.redactor,
            enable_model_armor=cfg.enable_model_armor,
            gcp_project_id=cfg.gcp_project_id,
            gcp_location=cfg.gcp_location,
            model_armor_template_id=cfg.model_armor_template_id,
        ),
        AgentOpsObservabilityPlugin(
            redactor=active_runtime.redactor,
            memory_consolidator=active_runtime.memory_consolidator,
        ),
        ReflectAndRetryToolPlugin(
            max_retries=3,
            throw_exception_if_retry_exceeded=False,
        ),
    ]

    concierge_app = App(
        name=cfg.app_name,
        root_agent=coordinator,
        plugins=plugins,
        events_compaction_config=compaction_config,
        context_cache_config=cache_config,
        resumability_config=ResumabilityConfig(is_resumable=True),
    )
    return concierge_app, active_runtime


app, default_runtime = build_concierge_app()
root_agent = app.root_agent
