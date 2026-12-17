"""Taste memory search, genre novelty/fatigue scoring, and async session feedback tools."""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from steam_concierge.observability.tracing import traced_span
from steam_concierge.schemas import (
    GameNoveltyScore,
    NoveltyScoreInput,
    NoveltyScoreOutput,
    PlaySessionFeedbackInput,
    PlaySessionFeedbackOutput,
    TasteMemorySearchInput,
    TasteMemorySearchOutput,
    build_guided_tool_error,
    format_validation_error,
)
from steam_concierge.tools.runtime_context import get_runtime


def search_player_taste_and_fatigue_memory(
    query: str,
    top_k: int = 5,
) -> dict[str, Any]:
    """Search persistent semantic taste memory for player preferences, schedule habits, and fatigue.

    Call this tool in parallel with library discovery to learn what genres the player has
    been overplaying recently, what moods and pacing styles they enjoy, and what recurring
    schedule patterns they prefer.

    Args:
        query: Natural-language query summarizing the user's request (2-300 characters),
            e.g. ``"cozy short weekday evening game avoiding roguelike burnout"``.
        top_k: Number of highest-similarity semantic memory entries to return (1-15).

    Returns:
        A dictionary matching ``TasteMemorySearchOutput`` containing ``recent_genres_played``,
        ``saturated_genres`` (genres to avoid for freshness), and ranked semantic ``matches``.
    """
    try:
        validated = TasteMemorySearchInput(query=query, top_k=top_k)
    except ValidationError as exc:
        return format_validation_error(exc, "search_player_taste_and_fatigue_memory")

    runtime = get_runtime()
    with traced_span("tool.impl.search_player_taste_and_fatigue_memory"):
        matches = runtime.vector_store.search(query=validated.query, top_k=validated.top_k)
        saturated_genres = runtime.vector_store.get_saturated_genres()

        _, games = runtime.steam_repo.list_games(include_archived=False)
        recent_genres: list[str] = []
        for game in games:
            if game.last_played_days_ago is not None and game.last_played_days_ago <= 14:
                for genre in game.genres:
                    if genre not in recent_genres:
                        recent_genres.append(genre)

        output = TasteMemorySearchOutput(
            recent_genres_played=recent_genres,
            saturated_genres=saturated_genres,
            matches=matches,
        )
        return output.model_dump()


def calculate_genre_novelty_and_variety_scores(
    candidate_app_ids: list[int],
) -> dict[str, Any]:
    """Score candidate Steam games on novelty and freshness against recent genre saturation.

    Use this tool after identifying candidate games so the planner can intentionally pick
    fresh experiences instead of recommending the same overplayed genres again.

    Args:
        candidate_app_ids: List of 1 to 20 owned Steam ``app_id`` integers to evaluate.

    Returns:
        A dictionary matching ``NoveltyScoreOutput`` with ``ranked_novelty`` sorted from
        highest novelty (freshest palate cleanser) to lowest, or a guided ``ToolErrorPayload``
        if any ``app_id`` is invalid or unowned.
    """
    try:
        validated = NoveltyScoreInput(candidate_app_ids=candidate_app_ids)
    except ValidationError as exc:
        return format_validation_error(exc, "calculate_genre_novelty_and_variety_scores")

    runtime = get_runtime()
    with traced_span(
        "tool.impl.calculate_genre_novelty_and_variety_scores",
        {"candidate.count": len(validated.candidate_app_ids)},
    ):
        _, all_games = runtime.steam_repo.list_games(include_archived=True)
        game_map = {g.app_id: g for g in all_games}
        missing = [aid for aid in validated.candidate_app_ids if aid not in game_map]
        if missing:
            return build_guided_tool_error(
                error_code="UNKNOWN_CANDIDATE_APP_IDS",
                message=f"One or more candidate app_ids are not in the player's library: {missing}",
                recovery_instructions=(
                    "Remove the unowned app_ids listed in 'message' and pass only verified "
                    "app_ids returned by fetch_steam_library_catalog or "
                    "filter_backlog_games_by_schedule_and_mood."
                ),
                valid_options=[str(g.app_id) for g in all_games[:10]],
                retryable=True,
            )

        saturated_lower = {g.lower() for g in runtime.vector_store.get_saturated_genres()}
        recent_lower: set[str] = set()
        for g in all_games:
            if g.last_played_days_ago is not None and g.last_played_days_ago <= 14:
                recent_lower.update(genre.lower() for genre in g.genres)

        avoid_set = saturated_lower | recent_lower
        scores: list[GameNoveltyScore] = []
        for aid in validated.candidate_app_ids:
            game = game_map[aid]
            overlap_genres = [g for g in game.genres if g.lower() in avoid_set]
            overlap_penalty = round(min(1.0, len(overlap_genres) / max(1, len(game.genres))), 3)

            if game.playtime_minutes == 0:
                unplayed_bonus = 1.0
            elif game.playtime_minutes <= 60:
                unplayed_bonus = 0.75
            elif game.playtime_minutes <= 180:
                unplayed_bonus = 0.45
            else:
                unplayed_bonus = 0.1

            recency_penalty = (
                0.35
                if (game.last_played_days_ago is not None and game.last_played_days_ago <= 14)
                else 0.0
            )
            novelty = max(
                0.0,
                min(
                    1.0,
                    round(
                        0.55 + (0.35 * unplayed_bonus) - (0.45 * overlap_penalty) - recency_penalty,
                        3,
                    ),
                ),
            )

            if overlap_genres:
                rationale = (
                    f"Lower novelty due to overlap with recently played/saturated genre(s): "
                    f"{', '.join(overlap_genres)}."
                )
            elif game.playtime_minutes == 0:
                rationale = (
                    f"High freshness: completely unplayed {'/'.join(game.genres)} game with zero "
                    "overlap with recently saturated genres."
                )
            else:
                rationale = (
                    f"Strong variety pick: {'/'.join(game.genres)} breaks away from recent "
                    "genres while advancing an unfinished backlog title."
                )

            scores.append(
                GameNoveltyScore(
                    app_id=game.app_id,
                    title=game.title,
                    novelty_score=novelty,
                    genre_overlap_penalty=overlap_penalty,
                    unplayed_bonus=unplayed_bonus,
                    rationale=rationale,
                )
            )

        scores.sort(key=lambda s: s.novelty_score, reverse=True)
        output = NoveltyScoreOutput(ranked_novelty=scores)
        return output.model_dump()


def record_completed_play_session_feedback(
    app_id: int,
    minutes_played: int,
    outcome: str,
    notes: str,
) -> dict[str, Any]:
    """Record a completed Steam play session and asynchronously update taste memory.

    Use this tool when the user reports playing a game and shares how they felt about it.
    Updates lifetime playtime immediately and dispatches PII-redacted semantic memory
    consolidation as a non-blocking background task.

    Args:
        app_id: Owned Steam application ID of the game that was played.
        minutes_played: Length of the completed play session in minutes (5-600).
        outcome: Player's sentiment for the session. Must be one of:
            ``"loved"``, ``"enjoyed"``, ``"neutral"``, ``"bounce_off"``, ``"completed"``.
        notes: Short free-text reflection (3-400 characters) explaining what clicked or didn't.
            Any accidental PII (emails, SteamIDs, phone numbers) is automatically redacted.

    Returns:
        A dictionary matching ``PlaySessionFeedbackOutput`` confirming the updated playtime
        and background memory consolidation queue status, or a guided ``ToolErrorPayload``.
    """
    try:
        validated = PlaySessionFeedbackInput(
            app_id=app_id,
            minutes_played=minutes_played,
            outcome=outcome,  # type: ignore[arg-type]
            notes=notes,
        )
    except ValidationError as exc:
        err = format_validation_error(exc, "record_completed_play_session_feedback")
        err["valid_options"] = [
            "outcome must be one of: loved, enjoyed, neutral, bounce_off, completed",
            "minutes_played must be between 5 and 600",
        ]
        return err

    runtime = get_runtime()
    with traced_span(
        "tool.impl.record_completed_play_session_feedback",
        {"steam.app_id": validated.app_id, "session.outcome": validated.outcome},
    ):
        updated_game = runtime.steam_repo.record_play_session(
            app_id=validated.app_id,
            minutes_played=validated.minutes_played,
        )
        if updated_game is None:
            return build_guided_tool_error(
                error_code="GAME_NOT_FOUND_IN_LIBRARY",
                message=f"Cannot record feedback: Steam app_id={validated.app_id} is not owned.",
                recovery_instructions=(
                    "Call fetch_steam_library_catalog to find the exact app_id for the game the "
                    "user mentioned, then retry record_completed_play_session_feedback."
                ),
                retryable=True,
            )

        redaction = runtime.redactor.redact_text(validated.notes)
        category = "fatigue_signal" if validated.outcome == "bounce_off" else "play_session"
        summary = (
            f"Played {updated_game.title} ({', '.join(updated_game.genres)}) for "
            f"{validated.minutes_played} min; outcome={validated.outcome}. "
            f"Notes: {redaction.sanitized}"
        )
        queued_async = runtime.memory_consolidator.schedule_feedback_consolidation(
            summary=summary,
            category=category,
            genres=updated_game.genres,
        )

        output = PlaySessionFeedbackOutput(
            app_id=updated_game.app_id,
            game_title=updated_game.title,
            updated_playtime_minutes=updated_game.playtime_minutes,
            memory_consolidation_queued=queued_async,
            pii_redacted=redaction.redaction_count > 0,
        )
        return output.model_dump()
