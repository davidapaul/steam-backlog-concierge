"""Steam library discovery, schedule-fit filtering, and game inspection tools.

Every tool validates inputs and outputs with strict Pydantic v2 JSON schemas and
returns actionable ``ToolErrorPayload`` recovery instructions on any error.
"""

from __future__ import annotations

import math
from typing import Any

from pydantic import ValidationError

from steam_concierge.observability.tracing import traced_span
from steam_concierge.schemas import (
    FilteredGameCandidate,
    GameSessionProfileInput,
    GameSessionProfileOutput,
    ScheduleFilterInput,
    ScheduleFilterOutput,
    SteamLibraryCatalogOutput,
    SteamLibraryQueryInput,
    build_guided_tool_error,
    format_validation_error,
)
from steam_concierge.steam.repository import SteamApiError
from steam_concierge.tools.runtime_context import get_runtime

ALLOWED_ENERGY_LEVELS = ["low", "medium", "high"]
ALLOWED_MOOD_TAGS = [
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


def fetch_steam_library_catalog(
    include_archived: bool = False,
    only_unplayed_or_underplayed: bool = False,
    max_results: int = 30,
) -> dict[str, Any]:
    """Retrieve the player's owned Steam games catalog with playtime and session metadata.

    Call this tool first when you need an authoritative inventory of games the player
    actually owns on Steam, including playtime, typical session duration, campaign
    length, energy requirement, mood tags, and backlog priority tier. Never recommend
    any game whose ``app_id`` is not returned by this catalog.

    Args:
        include_archived: Whether to include games previously archived out of the active
            backlog. Defaults to False so active recommendations stay clean.
        only_unplayed_or_underplayed: When True, restricts results to games with 120
            minutes or fewer of lifetime playtime to surface neglected backlog titles.
        max_results: Maximum number of game records to return (integer between 1 and 100).

    Returns:
        A JSON-serializable dictionary matching ``SteamLibraryCatalogOutput`` containing:
        - ``status``: ``"success"`` or ``"error"`` (with guided recovery instructions).
        - ``data_source``: ``"synthetic"`` or ``"steam_web_api"``.
        - ``total_owned_count``: Total games owned matching archive filter.
        - ``unplayed_count``: Number of completely unplayed games (0 minutes).
        - ``returned_count``: Number of games returned in ``games``.
        - ``games``: List of structured ``SteamGameRecord`` dictionaries.
    """
    try:
        validated = SteamLibraryQueryInput(
            include_archived=include_archived,
            only_unplayed_or_underplayed=only_unplayed_or_underplayed,
            max_results=max_results,
        )
    except ValidationError as exc:
        return format_validation_error(exc, "fetch_steam_library_catalog")

    runtime = get_runtime()
    with traced_span("tool.impl.fetch_steam_library_catalog"):
        try:
            source, games = runtime.steam_repo.list_games(
                include_archived=validated.include_archived
            )
        except SteamApiError as exc:
            return build_guided_tool_error(
                error_code="STEAM_API_UNAVAILABLE",
                message=str(exc),
                recovery_instructions=(
                    "Inform the user that live Steam Web API lookup failed due to missing "
                    "credentials or network issues, and advise setting STEAM_DATA_MODE=synthetic "
                    "or verifying STEAM_WEB_API_KEY and STEAM_DEFAULT_USER_ID."
                ),
                retryable=False,
            )

        unplayed_count = sum(1 for g in games if g.playtime_minutes == 0)
        filtered = (
            [g for g in games if g.playtime_minutes <= 120]
            if validated.only_unplayed_or_underplayed
            else games
        )
        sliced = filtered[: validated.max_results]
        output = SteamLibraryCatalogOutput(
            data_source="steam_web_api" if source == "steam_web_api" else "synthetic",
            total_owned_count=len(games),
            unplayed_count=unplayed_count,
            returned_count=len(sliced),
            games=sliced,
        )
        return output.model_dump()


def filter_backlog_games_by_schedule_and_mood(
    available_minutes_per_session: int,
    max_total_campaign_hours: float | None = None,
    energy_level: str | None = None,
    desired_moods: list[str] | None = None,
    exclude_genres: list[str] | None = None,
    require_steam_deck_verified: bool = False,
    require_coop: bool = False,
    prefer_unplayed: bool = True,
    limit: int = 8,
) -> dict[str, Any]:
    """Filter owned Steam games by realistic schedule fit, energy level, mood, and genre fatigue.

    Use this tool whenever the player shares how much time they have (for example,
    30 minutes on a weeknight or 90 minutes on Saturday) or describes their current
    mood, energy level, or genres they want to avoid.

    Args:
        available_minutes_per_session: Minutes the player can play in one sitting (15-360).
            Games whose typical satisfying session exceeds this budget by more than 10 minutes
            are excluded so recommendations never feel rushed.
        max_total_campaign_hours: Optional upper cap on estimated main-story hours (1.0-300.0).
        energy_level: Optional desired intensity: ``"low"``, ``"medium"``, or ``"high"``.
        desired_moods: Optional list of mood tags from: ``cozy``, ``story-rich``, ``tactical``,
            ``fast-paced``, ``atmospheric``, ``brain-teaser``, ``creative``, ``social-coop``,
            ``adrenaline``, ``meditative``.
        exclude_genres: Optional genre names to skip (case-insensitive) to keep play fresh.
        require_steam_deck_verified: When True, keep only Steam Deck Verified games.
        require_coop: When True, keep only games supporting co-op multiplayer.
        prefer_unplayed: When True, boosts unplayed or barely-started backlog games in ranking.
        limit: Maximum number of ranked candidates to return (1-20).

    Returns:
        A dictionary matching ``ScheduleFilterOutput`` containing ``matched_count`` and ranked
        ``candidates`` (each with ``game``, ``schedule_fit_score``, and ``fit_reasons``), or a
        guided ``ToolErrorPayload`` if parameters are invalid or no games match all filters.
    """
    try:
        validated = ScheduleFilterInput(
            available_minutes_per_session=available_minutes_per_session,
            max_total_campaign_hours=max_total_campaign_hours,
            energy_level=energy_level,  # type: ignore[arg-type]
            desired_moods=desired_moods or [],  # type: ignore[arg-type]
            exclude_genres=exclude_genres or [],
            require_steam_deck_verified=require_steam_deck_verified,
            require_coop=require_coop,
            prefer_unplayed=prefer_unplayed,
            limit=limit,
        )
    except ValidationError as exc:
        err = format_validation_error(exc, "filter_backlog_games_by_schedule_and_mood")
        err["valid_options"] = [
            "available_minutes_per_session: 15..360",
            f"energy_level: {', '.join(ALLOWED_ENERGY_LEVELS)}",
            f"desired_moods: {', '.join(ALLOWED_MOOD_TAGS)}",
        ]
        return err

    runtime = get_runtime()
    with traced_span(
        "tool.impl.filter_backlog_games_by_schedule_and_mood",
        {"schedule.minutes": validated.available_minutes_per_session},
    ):
        _, all_games = runtime.steam_repo.list_games(include_archived=False)
        excluded_lower = {g.strip().lower() for g in validated.exclude_genres}
        desired_mood_set = set(validated.desired_moods)

        candidates: list[FilteredGameCandidate] = []
        for game in all_games:
            # Strict schedule fit (allow at most 10-minute grace margin)
            if game.typical_session_minutes > validated.available_minutes_per_session + 10:
                continue
            if (
                validated.max_total_campaign_hours is not None
                and game.main_story_hours > validated.max_total_campaign_hours
            ):
                continue
            if validated.require_steam_deck_verified and not game.steam_deck_verified:
                continue
            if validated.require_coop and not game.coop_supported:
                continue
            if excluded_lower and any(g.lower() in excluded_lower for g in game.genres):
                continue
            if validated.energy_level and game.energy_level != validated.energy_level:
                continue

            score = 0.45
            reasons: list[str] = []

            if game.typical_session_minutes <= validated.available_minutes_per_session:
                score += 0.20
                reasons.append(
                    f"Typical {game.typical_session_minutes}-min session fits cleanly inside "
                    f"your {validated.available_minutes_per_session}-min window."
                )
            else:
                score += 0.08
                reasons.append(
                    f"Typical {game.typical_session_minutes}-min session is just within a "
                    f"10-min stretch of your {validated.available_minutes_per_session}-min window."
                )

            if desired_mood_set:
                matched_moods = sorted(desired_mood_set.intersection(game.mood_tags))
                if matched_moods:
                    score += min(0.20, 0.12 * len(matched_moods))
                    reasons.append(f"Matches requested mood(s): {', '.join(matched_moods)}.")
                else:
                    score -= 0.12

            if validated.prefer_unplayed:
                if game.playtime_minutes == 0:
                    score += 0.15
                    reasons.append("Untouched backlog gem (0 min played).")
                elif game.playtime_minutes <= 90:
                    score += 0.08
                    reasons.append(f"Lightly started ({game.playtime_minutes} min played).")

            if game.metacritic_score >= 88:
                score += 0.05
                reasons.append(f"Critically acclaimed ({game.metacritic_score} Metacritic).")

            bounded_score = max(0.0, min(1.0, round(score, 3)))
            candidates.append(
                FilteredGameCandidate(
                    game=game,
                    schedule_fit_score=bounded_score,
                    fit_reasons=reasons,
                )
            )

        if not candidates:
            return build_guided_tool_error(
                error_code="NO_GAMES_MATCH_FILTERS",
                message=(
                    f"No owned active games matched all filters simultaneously "
                    f"(session={validated.available_minutes_per_session}m, "
                    f"energy={validated.energy_level}, moods={validated.desired_moods}, "
                    f"coop={validated.require_coop}, deck={validated.require_steam_deck_verified})."
                ),
                recovery_instructions=(
                    "Relax ONE non-essential constraint and retry: for example, drop "
                    "'energy_level', increase 'available_minutes_per_session' by 15 minutes, "
                    "or remove 'max_total_campaign_hours'. Then call "
                    "filter_backlog_games_by_schedule_and_mood again."
                ),
                valid_options=[
                    "Try energy_level=None",
                    "Try desired_moods=[]",
                    "Call fetch_steam_library_catalog to inspect full library attributes",
                ],
                retryable=True,
            )

        candidates.sort(
            key=lambda c: (c.schedule_fit_score, c.game.metacritic_score),
            reverse=True,
        )
        sliced = candidates[: validated.limit]
        output = ScheduleFilterOutput(matched_count=len(sliced), candidates=sliced)
        return output.model_dump()


def inspect_steam_game_session_profile(app_id: int) -> dict[str, Any]:
    """Inspect detailed session pacing, completion effort, and backlog staleness for one game.

    Call this tool when you want deeper pacing guidance for a specific owned Steam game
    (such as how many sessions it takes to complete the main story and how long it has sat
    untouched in the player's library).

    Args:
        app_id: Positive integer Steam application ID from ``fetch_steam_library_catalog``.

    Returns:
        A dictionary matching ``GameSessionProfileOutput`` with the full game record,
        ``estimated_sessions_to_finish``, ``backlog_staleness_label``, and
        ``session_pacing_advice``, or a guided ``ToolErrorPayload`` if the ``app_id`` is not owned.
    """
    try:
        validated = GameSessionProfileInput(app_id=app_id)
    except ValidationError as exc:
        return format_validation_error(exc, "inspect_steam_game_session_profile")

    runtime = get_runtime()
    with traced_span("tool.impl.inspect_steam_game_session_profile", {"steam.app_id": app_id}):
        game = runtime.steam_repo.get_game(validated.app_id)
        if game is None:
            _, owned = runtime.steam_repo.list_games(include_archived=True)
            sample_ids = [f"{g.app_id} ({g.title})" for g in owned[:6]]
            return build_guided_tool_error(
                error_code="GAME_NOT_FOUND_IN_LIBRARY",
                message=f"Steam app_id={validated.app_id} is not in the player's owned library.",
                recovery_instructions=(
                    "Never recommend or inspect unowned app_ids. Call fetch_steam_library_catalog "
                    "to obtain valid owned app_ids, then retry inspect_steam_game_session_profile."
                ),
                valid_options=sample_ids,
                retryable=True,
            )

        remaining_minutes = max(
            game.typical_session_minutes,
            int(game.main_story_hours * 60) - game.playtime_minutes,
        )
        sessions_needed = max(1, math.ceil(remaining_minutes / game.typical_session_minutes))

        if game.playtime_minutes == 0:
            staleness = "untouched_gem" if game.metacritic_score >= 85 else "brand_new"
        elif game.last_played_days_ago is not None and game.last_played_days_ago <= 14:
            staleness = "active_rotation"
        else:
            staleness = "dormant"

        pacing_advice = (
            f"Best enjoyed in ~{game.typical_session_minutes}-minute {game.energy_level}-energy "
            f"sessions (~{sessions_needed} sessions remaining to finish the main experience)."
        )
        output = GameSessionProfileOutput(
            game=game,
            estimated_sessions_to_finish=sessions_needed,
            backlog_staleness_label=staleness,
            session_pacing_advice=pacing_advice,
        )
        return output.model_dump()
