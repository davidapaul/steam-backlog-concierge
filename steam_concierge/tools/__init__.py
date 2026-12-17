"""Public tool exports and strict JSON Schema registry for Steam Backlog Concierge."""

from __future__ import annotations

from typing import Any

from steam_concierge.schemas import (
    BulkArchiveGamesInput,
    BulkArchiveGamesOutput,
    CritiqueVerdictOutput,
    GameSessionProfileInput,
    GameSessionProfileOutput,
    NoveltyScoreInput,
    NoveltyScoreOutput,
    PlaySessionFeedbackInput,
    PlaySessionFeedbackOutput,
    ResetTasteMemoryInput,
    ResetTasteMemoryOutput,
    ScheduleFilterInput,
    ScheduleFilterOutput,
    SteamLibraryCatalogOutput,
    SteamLibraryQueryInput,
    TasteMemorySearchInput,
    TasteMemorySearchOutput,
    UpdatePriorityTierInput,
    UpdatePriorityTierOutput,
    WeeklyPlayPlanInput,
    WeeklyPlayPlanOutput,
)
from steam_concierge.tools.backlog_action_tools import (
    bulk_archive_stale_backlog_games,
    reset_player_taste_memory_profile,
    schedule_weekly_game_play_blocks,
    submit_recommendation_critique_verdict,
    update_backlog_game_priority_tier,
)
from steam_concierge.tools.library_tools import (
    fetch_steam_library_catalog,
    filter_backlog_games_by_schedule_and_mood,
    inspect_steam_game_session_profile,
)
from steam_concierge.tools.taste_memory_tools import (
    calculate_genre_novelty_and_variety_scores,
    record_completed_play_session_feedback,
    search_player_taste_and_fatigue_memory,
)


def export_tool_json_schemas() -> dict[str, dict[str, Any]]:
    """Export explicit JSON Schema definitions for all tool inputs and outputs."""
    return {
        "fetch_steam_library_catalog": {
            "input": SteamLibraryQueryInput.model_json_schema(),
            "output": SteamLibraryCatalogOutput.model_json_schema(),
        },
        "filter_backlog_games_by_schedule_and_mood": {
            "input": ScheduleFilterInput.model_json_schema(),
            "output": ScheduleFilterOutput.model_json_schema(),
        },
        "inspect_steam_game_session_profile": {
            "input": GameSessionProfileInput.model_json_schema(),
            "output": GameSessionProfileOutput.model_json_schema(),
        },
        "search_player_taste_and_fatigue_memory": {
            "input": TasteMemorySearchInput.model_json_schema(),
            "output": TasteMemorySearchOutput.model_json_schema(),
        },
        "calculate_genre_novelty_and_variety_scores": {
            "input": NoveltyScoreInput.model_json_schema(),
            "output": NoveltyScoreOutput.model_json_schema(),
        },
        "record_completed_play_session_feedback": {
            "input": PlaySessionFeedbackInput.model_json_schema(),
            "output": PlaySessionFeedbackOutput.model_json_schema(),
        },
        "schedule_weekly_game_play_blocks": {
            "input": WeeklyPlayPlanInput.model_json_schema(),
            "output": WeeklyPlayPlanOutput.model_json_schema(),
        },
        "update_backlog_game_priority_tier": {
            "input": UpdatePriorityTierInput.model_json_schema(),
            "output": UpdatePriorityTierOutput.model_json_schema(),
        },
        "bulk_archive_stale_backlog_games": {
            "input": BulkArchiveGamesInput.model_json_schema(),
            "output": BulkArchiveGamesOutput.model_json_schema(),
        },
        "reset_player_taste_memory_profile": {
            "input": ResetTasteMemoryInput.model_json_schema(),
            "output": ResetTasteMemoryOutput.model_json_schema(),
        },
        "submit_recommendation_critique_verdict": {
            "output": CritiqueVerdictOutput.model_json_schema(),
        },
    }


__all__ = [
    "bulk_archive_stale_backlog_games",
    "calculate_genre_novelty_and_variety_scores",
    "export_tool_json_schemas",
    "fetch_steam_library_catalog",
    "filter_backlog_games_by_schedule_and_mood",
    "inspect_steam_game_session_profile",
    "record_completed_play_session_feedback",
    "reset_player_taste_memory_profile",
    "schedule_weekly_game_play_blocks",
    "search_player_taste_and_fatigue_memory",
    "submit_recommendation_critique_verdict",
    "update_backlog_game_priority_tier",
]
