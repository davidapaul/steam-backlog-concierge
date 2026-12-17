"""Strict Pydantic v2 JSON schemas for tool inputs, outputs, agent contracts, and guided errors.

Every tool validates arguments against these models (with ``extra='forbid'``) and
returns schema-conformant JSON payloads. On validation or runtime failures, tools
return a ``ToolErrorPayload`` containing concrete recovery instructions for the LLM.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

EnergyLevel = Literal["low", "medium", "high"]
MoodTag = Literal[
    "cozy",
    "story-rich",
    "tactical",
    "fast-paced",
    "atmospheric",
    "brain-teaser",
    "creative",
    "social-coop",
    "adrenaline",
    "meditative",
]
BacklogPriorityTier = Literal["now_playing", "up_next", "someday", "completed", "archived"]
SessionOutcome = Literal["loved", "enjoyed", "neutral", "bounce_off", "completed"]


class ToolErrorPayload(BaseModel):
    """Structured error response that instructs the LLM how to recover instead of crashing."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["error"] = "error"
    error_code: str = Field(..., description="Machine-readable error category code.")
    message: str = Field(..., description="Clear human-readable summary of what failed.")
    recovery_instructions: str = Field(
        ...,
        description="Actionable step-by-step instructions telling the agent how to fix or work around the failure.",
    )
    valid_options: list[str] = Field(
        default_factory=list,
        description="Allowed enum values, valid app_ids, or suggested parameter adjustments.",
    )
    retryable: bool = Field(
        default=True,
        description="Whether calling the tool again with corrected parameters is expected to succeed.",
    )


def build_guided_tool_error(
    *,
    error_code: str,
    message: str,
    recovery_instructions: str,
    valid_options: list[str] | None = None,
    retryable: bool = True,
) -> dict[str, Any]:
    """Build a serialized ``ToolErrorPayload`` dictionary for LLM self-recovery."""
    return ToolErrorPayload(
        error_code=error_code,
        message=message,
        recovery_instructions=recovery_instructions,
        valid_options=valid_options or [],
        retryable=retryable,
    ).model_dump()


def format_validation_error(exc: ValidationError, tool_name: str) -> dict[str, Any]:
    """Convert a Pydantic ``ValidationError`` into a guided LLM recovery payload."""
    field_summaries = [
        f"{'.'.join(str(part) for part in err['loc'])}: {err['msg']}" for err in exc.errors()
    ]
    return build_guided_tool_error(
        error_code="INVALID_TOOL_ARGUMENTS",
        message=f"Input validation failed for {tool_name}: {'; '.join(field_summaries)}",
        recovery_instructions=(
            f"Fix the invalid parameter(s) listed in 'message' to satisfy the JSON schema "
            f"constraints for {tool_name}, then retry the tool call."
        ),
        valid_options=field_summaries,
        retryable=True,
    )


class SteamGameRecord(BaseModel):
    """Canonical representation of an owned Steam game in the player's backlog."""

    model_config = ConfigDict(extra="forbid")

    app_id: int = Field(..., ge=1, description="Unique Steam application ID.")
    title: str = Field(..., min_length=1, max_length=200)
    genres: list[str] = Field(..., min_length=1)
    tags: list[str] = Field(default_factory=list)
    playtime_minutes: int = Field(..., ge=0, description="Total lifetime playtime in minutes.")
    last_played_days_ago: int | None = Field(
        default=None,
        ge=0,
        description="Days since last launch, or None if never played.",
    )
    typical_session_minutes: int = Field(
        ...,
        ge=10,
        le=360,
        description="Recommended minimum satisfying session length in minutes.",
    )
    main_story_hours: float = Field(
        ...,
        ge=0.5,
        le=500.0,
        description="Estimated hours to finish the main campaign or core loop.",
    )
    energy_level: EnergyLevel = Field(
        ...,
        description="Cognitive/reflex intensity required to enjoy a session.",
    )
    mood_tags: list[MoodTag] = Field(..., min_length=1)
    coop_supported: bool = Field(default=False)
    steam_deck_verified: bool = Field(default=False)
    metacritic_score: int = Field(..., ge=1, le=100)
    release_year: int = Field(..., ge=1990, le=2030)
    priority_tier: BacklogPriorityTier = Field(default="someday")
    archived: bool = Field(default=False)
    notes: str = Field(default="", max_length=500)


class SteamLibraryQueryInput(BaseModel):
    """Validated input schema for ``fetch_steam_library_catalog``."""

    model_config = ConfigDict(extra="forbid")

    include_archived: bool = Field(
        default=False,
        description="Whether to include games archived out of the active backlog.",
    )
    only_unplayed_or_underplayed: bool = Field(
        default=False,
        description="When true, return only games with <= 120 minutes of lifetime playtime.",
    )
    max_results: int = Field(
        default=30,
        ge=1,
        le=100,
        description="Maximum number of games to return.",
    )


class SteamLibraryCatalogOutput(BaseModel):
    """Structured output schema for ``fetch_steam_library_catalog``."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["success"] = "success"
    data_source: Literal["synthetic", "steam_web_api"]
    total_owned_count: int = Field(..., ge=0)
    unplayed_count: int = Field(..., ge=0)
    returned_count: int = Field(..., ge=0)
    games: list[SteamGameRecord]


class ScheduleFilterInput(BaseModel):
    """Validated input schema for ``filter_backlog_games_by_schedule_and_mood``."""

    model_config = ConfigDict(extra="forbid")

    available_minutes_per_session: int = Field(
        ...,
        ge=15,
        le=360,
        description="Minutes available in a single gaming sitting (15-360).",
    )
    max_total_campaign_hours: float | None = Field(
        default=None,
        ge=1.0,
        le=300.0,
        description="Optional cap on total main-story completion hours.",
    )
    energy_level: EnergyLevel | None = Field(
        default=None,
        description="Desired mental/reflex intensity ('low', 'medium', or 'high').",
    )
    desired_moods: list[MoodTag] = Field(
        default_factory=list,
        description="Preferred mood tags from the allowed MoodTag vocabulary.",
    )
    exclude_genres: list[str] = Field(
        default_factory=list,
        description="Genres to skip right now to prevent genre fatigue.",
    )
    require_steam_deck_verified: bool = Field(
        default=False,
        description="Require Steam Deck Verified compatibility for portable play.",
    )
    require_coop: bool = Field(
        default=False,
        description="Require co-op multiplayer support.",
    )
    prefer_unplayed: bool = Field(
        default=True,
        description="Boost games with zero or low playtime to reduce backlog pile-up.",
    )
    limit: int = Field(default=8, ge=1, le=20)


class FilteredGameCandidate(BaseModel):
    """A single schedule-matched Steam game candidate with fit explanation."""

    model_config = ConfigDict(extra="forbid")

    game: SteamGameRecord
    schedule_fit_score: float = Field(..., ge=0.0, le=1.0)
    fit_reasons: list[str]


class ScheduleFilterOutput(BaseModel):
    """Structured output schema for ``filter_backlog_games_by_schedule_and_mood``."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["success"] = "success"
    matched_count: int = Field(..., ge=0)
    candidates: list[FilteredGameCandidate]


class GameSessionProfileInput(BaseModel):
    """Validated input schema for ``inspect_steam_game_session_profile``."""

    model_config = ConfigDict(extra="forbid")

    app_id: int = Field(..., ge=1, description="Steam application ID to inspect.")


class GameSessionProfileOutput(BaseModel):
    """Structured output schema for ``inspect_steam_game_session_profile``."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["success"] = "success"
    game: SteamGameRecord
    estimated_sessions_to_finish: int = Field(..., ge=1)
    backlog_staleness_label: Literal["brand_new", "untouched_gem", "dormant", "active_rotation"]
    session_pacing_advice: str


class TasteMemorySearchInput(BaseModel):
    """Validated input schema for ``search_player_taste_and_fatigue_memory``."""

    model_config = ConfigDict(extra="forbid")

    query: str = Field(
        ...,
        min_length=2,
        max_length=300,
        description="Natural-language description of desired mood, genre, or recent gaming context.",
    )
    top_k: int = Field(default=5, ge=1, le=15)


class TasteMemoryMatch(BaseModel):
    """Single semantic memory record returned from persistent taste storage."""

    model_config = ConfigDict(extra="forbid")

    memory_id: str
    category: Literal["preference", "play_session", "fatigue_signal", "schedule_habit"]
    summary: str
    similarity_score: float = Field(..., ge=0.0, le=1.0)
    created_at: str


class TasteMemorySearchOutput(BaseModel):
    """Structured output schema for ``search_player_taste_and_fatigue_memory``."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["success"] = "success"
    recent_genres_played: list[str]
    saturated_genres: list[str]
    matches: list[TasteMemoryMatch]


class NoveltyScoreInput(BaseModel):
    """Validated input schema for ``calculate_genre_novelty_and_variety_scores``."""

    model_config = ConfigDict(extra="forbid")

    candidate_app_ids: list[int] = Field(
        ...,
        min_length=1,
        max_length=20,
        description="Steam app_ids to rank for freshness and genre diversity.",
    )


class GameNoveltyScore(BaseModel):
    """Computed freshness/variety breakdown for a single owned game."""

    model_config = ConfigDict(extra="forbid")

    app_id: int
    title: str
    novelty_score: float = Field(..., ge=0.0, le=1.0)
    genre_overlap_penalty: float = Field(..., ge=0.0, le=1.0)
    unplayed_bonus: float = Field(..., ge=0.0, le=1.0)
    rationale: str


class NoveltyScoreOutput(BaseModel):
    """Structured output schema for ``calculate_genre_novelty_and_variety_scores``."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["success"] = "success"
    ranked_novelty: list[GameNoveltyScore]


class PlaySessionFeedbackInput(BaseModel):
    """Validated input schema for ``record_completed_play_session_feedback``."""

    model_config = ConfigDict(extra="forbid")

    app_id: int = Field(..., ge=1)
    minutes_played: int = Field(..., ge=5, le=600)
    outcome: SessionOutcome
    notes: str = Field(
        ...,
        min_length=3,
        max_length=400,
        description="What felt fun, tedious, or memorable during this session.",
    )


class PlaySessionFeedbackOutput(BaseModel):
    """Structured output schema for ``record_completed_play_session_feedback``."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["success"] = "success"
    app_id: int
    game_title: str
    updated_playtime_minutes: int
    memory_consolidation_queued: bool
    pii_redacted: bool


class WeeklyPlayBlock(BaseModel):
    """Single concrete play slot matched to the player's busy calendar."""

    model_config = ConfigDict(extra="forbid")

    slot_label: str = Field(..., description="e.g., 'Weeknight Wind-Down (Tue 8:30 PM)'")
    duration_minutes: int = Field(..., ge=15, le=360)
    app_id: int = Field(..., ge=1)
    game_title: str = Field(..., min_length=1)
    why_it_fits: str = Field(..., min_length=10)
    novelty_angle: str = Field(..., min_length=10)


class WeeklyPlayPlanInput(BaseModel):
    """Validated input schema for ``schedule_weekly_game_play_blocks``."""

    model_config = ConfigDict(extra="forbid")

    blocks: list[WeeklyPlayBlock] = Field(..., min_length=1, max_length=7)


class WeeklyPlayPlanOutput(BaseModel):
    """Structured recommendation plan emitted by ``schedule_planner_agent``."""

    model_config = ConfigDict(extra="forbid")

    primary_pick_app_id: int = Field(..., ge=1)
    primary_pick_title: str = Field(..., min_length=1)
    backup_pick_app_id: int = Field(..., ge=1)
    backup_pick_title: str = Field(..., min_length=1)
    variety_wildcard_app_id: int = Field(..., ge=1)
    variety_wildcard_title: str = Field(..., min_length=1)
    total_planned_minutes: int = Field(..., ge=15)
    schedule_blocks: list[WeeklyPlayBlock] = Field(..., min_length=1, max_length=7)
    novelty_summary: str = Field(..., min_length=15)
    fatigue_avoided: list[str] = Field(default_factory=list)


class CritiqueIssue(BaseModel):
    """A concrete policy, ownership, novelty, or schedule defect caught by self-eval."""

    model_config = ConfigDict(extra="forbid")

    check_name: Literal[
        "ownership_grounding", "schedule_fit", "novelty_variety", "mood_energy_match"
    ]
    severity: Literal["blocking", "advisory"]
    detail: str
    fix_instruction: str


class CritiqueVerdictOutput(BaseModel):
    """Structured self-evaluation result emitted by ``recommendation_critic_agent``."""

    model_config = ConfigDict(extra="forbid")

    approved: bool
    overall_score: float = Field(..., ge=0.0, le=1.0)
    issues: list[CritiqueIssue] = Field(default_factory=list)
    approval_summary: str


class UpdatePriorityTierInput(BaseModel):
    """Validated input schema for ``update_backlog_game_priority_tier``."""

    model_config = ConfigDict(extra="forbid")

    app_id: int = Field(..., ge=1)
    new_tier: BacklogPriorityTier
    reason: str = Field(default="", max_length=250)


class UpdatePriorityTierOutput(BaseModel):
    """Structured output schema for ``update_backlog_game_priority_tier``."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["success"] = "success"
    app_id: int
    game_title: str
    previous_tier: BacklogPriorityTier
    new_tier: BacklogPriorityTier


class BulkArchiveGamesInput(BaseModel):
    """Validated input schema for HITL-gated ``bulk_archive_stale_backlog_games``."""

    model_config = ConfigDict(extra="forbid")

    app_ids: list[int] = Field(..., min_length=1, max_length=25)
    reason: str = Field(..., min_length=5, max_length=300)


class BulkArchiveGamesOutput(BaseModel):
    """Structured output schema for ``bulk_archive_stale_backlog_games``."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["success", "pending_confirmation", "cancelled"]
    archived_app_ids: list[int] = Field(default_factory=list)
    archived_titles: list[str] = Field(default_factory=list)
    message: str


class ResetTasteMemoryInput(BaseModel):
    """Validated input schema for HITL-gated ``reset_player_taste_memory_profile``."""

    model_config = ConfigDict(extra="forbid")

    reason: str = Field(..., min_length=5, max_length=300)


class ResetTasteMemoryOutput(BaseModel):
    """Structured output schema for ``reset_player_taste_memory_profile``."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["success", "pending_confirmation", "cancelled"]
    cleared_records_count: int = Field(default=0, ge=0)
    message: str
