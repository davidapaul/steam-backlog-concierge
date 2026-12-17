"""Backlog management, schedule persistence, self-eval critic, and HITL-gated tools.

High-stakes destructive actions (bulk-archiving backlog games and wiping long-term
taste memory) enforce native ADK Human-in-the-Loop confirmation via
``ToolContext.request_confirmation(...)`` before mutating persistent state.
"""

from __future__ import annotations

from typing import Any

from google.adk.tools.tool_context import ToolContext
from pydantic import ValidationError

from steam_concierge.observability.tracing import traced_span
from steam_concierge.schemas import (
    BulkArchiveGamesInput,
    BulkArchiveGamesOutput,
    CritiqueVerdictOutput,
    ResetTasteMemoryInput,
    ResetTasteMemoryOutput,
    UpdatePriorityTierInput,
    UpdatePriorityTierOutput,
    WeeklyPlayPlanInput,
    build_guided_tool_error,
    format_validation_error,
)
from steam_concierge.tools.runtime_context import get_runtime

ALLOWED_PRIORITY_TIERS = ["now_playing", "up_next", "someday", "completed", "archived"]


def schedule_weekly_game_play_blocks(
    blocks: list[dict[str, Any]],
) -> dict[str, Any]:
    """Persist concrete weekly Steam gaming blocks matched to the player's busy calendar.

    Call this tool when the player asks to save or lock in a weekly play schedule.
    Verifies every scheduled ``app_id`` exists in the player's owned Steam library before
    saving to persistent storage.

    Args:
        blocks: Non-empty list (1 to 7 items) of play block dictionaries, each containing:
            - ``slot_label`` (str): Human-readable slot (e.g., ``"Tue 8:30 PM Wind-Down"``).
            - ``duration_minutes`` (int): Minutes available in that slot (15-360).
            - ``app_id`` (int): Owned Steam application ID.
            - ``game_title`` (str): Exact Steam game title.
            - ``why_it_fits`` (str): Concise explanation of schedule & energy fit (>=10 chars).
            - ``novelty_angle`` (str): Why this keeps play fresh (>=10 chars).

    Returns:
        A confirmation dictionary with ``saved_block_count`` and ``total_planned_minutes``,
        or a guided ``ToolErrorPayload`` if any game is unowned or schema fields are invalid.
    """
    try:
        validated = WeeklyPlayPlanInput(blocks=blocks)  # type: ignore[arg-type]
    except ValidationError as exc:
        return format_validation_error(exc, "schedule_weekly_game_play_blocks")

    runtime = get_runtime()
    with traced_span(
        "tool.impl.schedule_weekly_game_play_blocks",
        {"schedule.block_count": len(validated.blocks)},
    ):
        missing_ids = [
            b.app_id for b in validated.blocks if runtime.steam_repo.get_game(b.app_id) is None
        ]
        if missing_ids:
            return build_guided_tool_error(
                error_code="UNOWNED_GAMES_IN_SCHEDULE",
                message=f"Cannot schedule unowned Steam app_ids: {missing_ids}",
                recovery_instructions=(
                    "Replace every unowned app_id with a verified app_id from "
                    "fetch_steam_library_catalog, then retry schedule_weekly_game_play_blocks."
                ),
                retryable=True,
            )

        saved_count = runtime.vector_store.save_weekly_blocks(blocks=validated.blocks)
        total_minutes = sum(b.duration_minutes for b in validated.blocks)
        return {
            "status": "success",
            "saved_block_count": saved_count,
            "total_planned_minutes": total_minutes,
            "slots": [
                f"{b.slot_label}: {b.game_title} ({b.duration_minutes}m)" for b in validated.blocks
            ],
        }


def update_backlog_game_priority_tier(
    app_id: int,
    new_tier: str,
    reason: str = "",
) -> dict[str, Any]:
    """Move a single owned Steam game to a new backlog priority shelf.

    Use this tool for safe single-game organization (such as promoting a game to
    ``up_next``, marking it ``now_playing``, or celebrating it as ``completed``).
    For bulk archiving multiple games at once, use ``bulk_archive_stale_backlog_games``
    so Human-in-the-Loop confirmation is enforced.

    Args:
        app_id: Owned Steam application ID.
        new_tier: Target backlog shelf. Must be one of:
            ``"now_playing"``, ``"up_next"``, ``"someday"``, ``"completed"``, ``"archived"``.
        reason: Optional short note explaining why the priority changed (max 250 chars).

    Returns:
        A dictionary matching ``UpdatePriorityTierOutput`` showing previous and new tiers,
        or a guided ``ToolErrorPayload`` if inputs are invalid or the game is not owned.
    """
    try:
        validated = UpdatePriorityTierInput(
            app_id=app_id,
            new_tier=new_tier,  # type: ignore[arg-type]
            reason=reason,
        )
    except ValidationError as exc:
        err = format_validation_error(exc, "update_backlog_game_priority_tier")
        err["valid_options"] = ALLOWED_PRIORITY_TIERS
        return err

    runtime = get_runtime()
    with traced_span(
        "tool.impl.update_backlog_game_priority_tier",
        {"steam.app_id": validated.app_id, "backlog.new_tier": validated.new_tier},
    ):
        updated = runtime.steam_repo.update_priority_tier(
            app_id=validated.app_id,
            new_tier=validated.new_tier,
        )
        if updated is None:
            return build_guided_tool_error(
                error_code="GAME_NOT_FOUND_IN_LIBRARY",
                message=f"Steam app_id={validated.app_id} does not exist in the player's library.",
                recovery_instructions=(
                    "Call fetch_steam_library_catalog to verify the game's app_id, then retry "
                    "update_backlog_game_priority_tier."
                ),
                retryable=True,
            )

        game, previous_tier = updated
        output = UpdatePriorityTierOutput(
            app_id=game.app_id,
            game_title=game.title,
            previous_tier=previous_tier,
            new_tier=game.priority_tier,
        )
        return output.model_dump()


def bulk_archive_stale_backlog_games(
    app_ids: list[int],
    reason: str,
    tool_context: ToolContext,
) -> dict[str, Any]:
    """Archive multiple stale Steam games out of active recommendations (REQUIRES HITL APPROVAL).

    High-stakes batch mutation guarded by ADK's native Human-in-the-Loop confirmation
    protocol (``tool_context.request_confirmation``). The first invocation pauses execution
    and surfaces the exact titles and app_ids to the human player; archiving executes ONLY
    after explicit human approval.

    Args:
        app_ids: List of 1 to 25 owned Steam application IDs proposed for bulk archiving.
        reason: Clear human-readable rationale for archiving these games (5-300 chars).
        tool_context: ADK-injected ``ToolContext`` used to pause and inspect human confirmation.

    Returns:
        A dictionary matching ``BulkArchiveGamesOutput`` with ``status`` set to
        ``"pending_confirmation"``, ``"cancelled"``, or ``"success"``, or a guided
        ``ToolErrorPayload`` if any ``app_id`` is invalid.
    """
    try:
        validated = BulkArchiveGamesInput(app_ids=app_ids, reason=reason)
    except ValidationError as exc:
        return format_validation_error(exc, "bulk_archive_stale_backlog_games")

    runtime = get_runtime()
    with traced_span(
        "tool.impl.bulk_archive_stale_backlog_games",
        {"hitl.required": True, "backlog.candidate_count": len(validated.app_ids)},
    ):
        resolved_games = []
        missing_ids = []
        for aid in validated.app_ids:
            game = runtime.steam_repo.get_game(aid)
            if game is None:
                missing_ids.append(aid)
            else:
                resolved_games.append(game)

        if missing_ids:
            return build_guided_tool_error(
                error_code="UNKNOWN_ARCHIVE_APP_IDS",
                message=f"Cannot archive unowned Steam app_ids: {missing_ids}",
                recovery_instructions=(
                    "Verify owned app_ids via fetch_steam_library_catalog and remove invalid IDs "
                    "before requesting bulk archive confirmation."
                ),
                retryable=True,
            )

        titles = [g.title for g in resolved_games]
        confirmation = tool_context.tool_confirmation
        if confirmation is None:
            tool_context.request_confirmation(
                hint=(
                    f"Confirm archiving {len(titles)} Steam game(s) from active recommendations: "
                    f"{', '.join(titles)}. Reason: {validated.reason}"
                ),
                payload={
                    "action": "bulk_archive_stale_backlog_games",
                    "app_ids": validated.app_ids,
                    "titles": titles,
                    "reason": validated.reason,
                },
            )
            return BulkArchiveGamesOutput(
                status="pending_confirmation",
                archived_app_ids=[],
                archived_titles=[],
                message=(
                    f"Paused for human confirmation before archiving {len(titles)} game(s): "
                    f"{', '.join(titles)}."
                ),
            ).model_dump()

        if not confirmation.confirmed:
            return BulkArchiveGamesOutput(
                status="cancelled",
                archived_app_ids=[],
                archived_titles=[],
                message="Bulk archive cancelled by player; no Steam backlog entries were modified.",
            ).model_dump()

        archived = runtime.steam_repo.bulk_archive_games(app_ids=validated.app_ids)
        return BulkArchiveGamesOutput(
            status="success",
            archived_app_ids=[g.app_id for g in archived],
            archived_titles=[g.title for g in archived],
            message=f"Archived {len(archived)} game(s) after explicit player confirmation.",
        ).model_dump()


def reset_player_taste_memory_profile(
    reason: str,
    tool_context: ToolContext,
) -> dict[str, Any]:
    """Permanently wipe the player's learned taste and fatigue memory (REQUIRES HITL APPROVAL).

    High-stakes irreversible operation guarded by ADK's native Human-in-the-Loop hook
    (``tool_context.request_confirmation``). Never executes without explicit user approval.

    Args:
        reason: Human-readable reason for resetting the long-term taste profile (5-300 chars).
        tool_context: ADK-injected ``ToolContext`` managing human approval pause/resume.

    Returns:
        A dictionary matching ``ResetTasteMemoryOutput`` reporting ``"pending_confirmation"``,
        ``"cancelled"``, or ``"success"`` alongside ``cleared_records_count``.
    """
    try:
        validated = ResetTasteMemoryInput(reason=reason)
    except ValidationError as exc:
        return format_validation_error(exc, "reset_player_taste_memory_profile")

    runtime = get_runtime()
    with traced_span("tool.impl.reset_player_taste_memory_profile", {"hitl.required": True}):
        confirmation = tool_context.tool_confirmation
        if confirmation is None:
            tool_context.request_confirmation(
                hint=(
                    "Confirm permanently clearing your learned Steam gaming taste, schedule "
                    f"habits, and fatigue memory? Reason: {validated.reason}"
                ),
                payload={
                    "action": "reset_player_taste_memory_profile",
                    "reason": validated.reason,
                },
            )
            return ResetTasteMemoryOutput(
                status="pending_confirmation",
                cleared_records_count=0,
                message="Paused for explicit human confirmation before wiping taste memory.",
            ).model_dump()

        if not confirmation.confirmed:
            return ResetTasteMemoryOutput(
                status="cancelled",
                cleared_records_count=0,
                message="Taste memory reset cancelled by player; all preferences preserved.",
            ).model_dump()

        cleared = runtime.vector_store.clear_all_memories()
        return ResetTasteMemoryOutput(
            status="success",
            cleared_records_count=cleared,
            message=f"Cleared {cleared} long-term taste memory record(s) after player confirmation.",
        ).model_dump()


def submit_recommendation_critique_verdict(
    approved: bool,
    overall_score: float,
    approval_summary: str,
    issues: list[dict[str, Any]] | None = None,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Record the self-evaluation critic's verdict and exit the refinement loop when approved.

    Called exclusively by ``recommendation_critic_agent`` inside ``plan_and_critique_loop``
    after verifying that the draft recommendation plan:
    1. Only recommends games actually owned in the Steam library (ownership grounding).
    2. Fits the player's stated session time budget (schedule fit).
    3. Avoids saturated/recently overplayed genres to keep gaming fresh (novelty variety).
    4. Matches requested mood and energy level (mood/energy alignment).

    When ``approved`` is True, sets ``tool_context.actions.escalate = True`` so ADK's
    ``LoopAgent`` exits immediately and hands off to ``concierge_presenter_agent``.

    Args:
        approved: True if the draft plan passes all blocking checks, False to request revision.
        overall_score: Normalized quality score between 0.0 and 1.0.
        approval_summary: Concise justification for approving or requesting a revision.
        issues: Optional list of defect objects containing ``check_name``, ``severity``,
            ``detail``, and ``fix_instruction``.
        tool_context: ADK-injected ``ToolContext`` used to persist state and trigger loop exit.

    Returns:
        Validated ``CritiqueVerdictOutput`` dictionary, or a guided ``ToolErrorPayload``.
    """
    try:
        verdict = CritiqueVerdictOutput(
            approved=approved,
            overall_score=overall_score,
            issues=issues or [],  # type: ignore[arg-type]
            approval_summary=approval_summary,
        )
    except ValidationError as exc:
        return format_validation_error(exc, "submit_recommendation_critique_verdict")

    payload = verdict.model_dump()
    if tool_context is not None:
        tool_context.state["critique_verdict"] = payload
        if verdict.approved:
            tool_context.actions.escalate = True
    return {"status": "approved" if verdict.approved else "revise", **payload}
