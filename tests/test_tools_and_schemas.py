"""Tests for Category 1: Tool & Interface Design (docstrings, naming, JSON schemas, guided errors)."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from steam_concierge.config import AppSettings, SteamDataMode
from steam_concierge.secrets import SecretProvider
from steam_concierge.steam.repository import SteamApiError, SteamLibraryRepository
from steam_concierge.tools import (
    bulk_archive_stale_backlog_games,
    calculate_genre_novelty_and_variety_scores,
    export_tool_json_schemas,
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

ALL_TOOLS = [
    fetch_steam_library_catalog,
    filter_backlog_games_by_schedule_and_mood,
    inspect_steam_game_session_profile,
    search_player_taste_and_fatigue_memory,
    calculate_genre_novelty_and_variety_scores,
    record_completed_play_session_feedback,
    schedule_weekly_game_play_blocks,
    update_backlog_game_priority_tier,
    bulk_archive_stale_backlog_games,
    reset_player_taste_memory_profile,
    submit_recommendation_critique_verdict,
]


def test_all_tools_have_comprehensive_docstrings_and_descriptive_names() -> None:
    """Every tool must have specific verb-noun naming and Args/Returns documentation."""
    for tool_fn in ALL_TOOLS:
        name = tool_fn.__name__
        doc = tool_fn.__doc__ or ""
        assert len(name.split("_")) >= 3, f"Tool name '{name}' should be highly descriptive."
        assert "Args:" in doc, f"Tool '{name}' docstring must document Args."
        assert "Returns:" in doc, f"Tool '{name}' docstring must document Returns."
        assert len(doc.strip()) >= 180, f"Tool '{name}' docstring is too brief."


def test_explicit_json_schemas_exported_for_all_tools() -> None:
    """Explicit Pydantic JSON schemas must be generated for every domain tool."""
    schemas = export_tool_json_schemas()
    assert len(schemas) == len(ALL_TOOLS)
    filter_in = schemas["filter_backlog_games_by_schedule_and_mood"]["input"]
    assert filter_in["additionalProperties"] is False
    assert "available_minutes_per_session" in filter_in["properties"]


def test_fetch_and_filter_steam_library_happy_path(runtime) -> None:
    """Synthetic catalog returns 24 games and schedule filtering finds cozy short games."""
    catalog = fetch_steam_library_catalog(include_archived=False)
    assert catalog["status"] == "success"
    assert catalog["data_source"] == "synthetic"
    assert catalog["total_owned_count"] == 24
    assert catalog["unplayed_count"] >= 10

    filtered = filter_backlog_games_by_schedule_and_mood(
        available_minutes_per_session=30,
        energy_level="low",
        desired_moods=["cozy"],
        exclude_genres=["Roguelike"],
    )
    assert filtered["status"] == "success"
    assert filtered["matched_count"] >= 3
    titles = [c["game"]["title"] for c in filtered["candidates"]]
    assert "A Short Hike" in titles
    assert "Balatro" not in titles  # excluded roguelike


def test_guided_error_handling_for_invalid_inputs_and_missing_games(runtime) -> None:
    """Invalid inputs or impossible filters must return guided recovery instructions, never crash."""
    bad_minutes = filter_backlog_games_by_schedule_and_mood(available_minutes_per_session=5)
    assert bad_minutes["status"] == "error"
    assert bad_minutes["error_code"] == "INVALID_TOOL_ARGUMENTS"
    assert "recovery_instructions" in bad_minutes
    assert bad_minutes["valid_options"]

    impossible_filter = filter_backlog_games_by_schedule_and_mood(
        available_minutes_per_session=15,
        energy_level="low",
        require_coop=True,
        require_steam_deck_verified=True,
        max_total_campaign_hours=1.5,
    )
    assert impossible_filter["status"] == "error"
    assert impossible_filter["error_code"] == "NO_GAMES_MATCH_FILTERS"
    assert "Relax" in impossible_filter["recovery_instructions"]

    missing_game = inspect_steam_game_session_profile(app_id=99999999)
    assert missing_game["status"] == "error"
    assert missing_game["error_code"] == "GAME_NOT_FOUND_IN_LIBRARY"
    assert "fetch_steam_library_catalog" in missing_game["recovery_instructions"]


def test_novelty_scoring_penalizes_saturated_roguelikes(runtime) -> None:
    """Unplayed non-roguelike gems must score higher in novelty than recently played roguelikes."""
    result = calculate_genre_novelty_and_variety_scores(
        candidate_app_ids=[1145360, 2379780, 1055540, 753640]
    )
    assert result["status"] == "success"
    ranked = result["ranked_novelty"]
    top_ids = {item["app_id"] for item in ranked[:2]}
    assert top_ids == {1055540, 753640}
    assert ranked[-1]["novelty_score"] < ranked[0]["novelty_score"]


def test_schedule_blocks_and_priority_tier_mutations(runtime) -> None:
    """Owned schedule blocks persist cleanly; unowned app_ids trigger guided errors."""
    bad_schedule = schedule_weekly_game_play_blocks(
        blocks=[
            {
                "slot_label": "Tue 8 PM",
                "duration_minutes": 30,
                "app_id": 999999,
                "game_title": "Fake Game",
                "why_it_fits": "Fits a 30-minute break.",
                "novelty_angle": "Brand new adventure genre.",
            }
        ]
    )
    assert bad_schedule["status"] == "error"
    assert bad_schedule["error_code"] == "UNOWNED_GAMES_IN_SCHEDULE"

    good_schedule = schedule_weekly_game_play_blocks(
        blocks=[
            {
                "slot_label": "Tue 8:30 PM",
                "duration_minutes": 30,
                "app_id": 1055540,
                "game_title": "A Short Hike",
                "why_it_fits": "Fits a low-energy 30-minute weeknight.",
                "novelty_angle": "Cozy exploration break from roguelikes.",
            }
        ]
    )
    assert good_schedule["status"] == "success"
    assert good_schedule["saved_block_count"] == 1

    tier_update = update_backlog_game_priority_tier(app_id=753640, new_tier="now_playing")
    assert tier_update["status"] == "success"
    assert tier_update["new_tier"] == "now_playing"


def test_live_steam_api_adapter_with_mock_http_transport(tmp_path: Path, monkeypatch) -> None:
    """Live Steam Web API mode works cleanly with mocked HTTPS transport and fails safely without creds."""
    settings = AppSettings(
        steam_data_mode=SteamDataMode.LIVE,
        taste_memory_db_path=tmp_path / "taste.db",
    )
    monkeypatch.delenv("STEAM_WEB_API_KEY", raising=False)
    monkeypatch.delenv("STEAM_DEFAULT_USER_ID", raising=False)
    repo_no_creds = SteamLibraryRepository(
        db_path=tmp_path / "steam_no_creds.db",
        settings=settings,
        secret_provider=SecretProvider(settings),
    )
    with pytest.raises(SteamApiError):
        repo_no_creds.list_games()

    monkeypatch.setenv("STEAM_WEB_API_KEY", "a" * 32)
    monkeypatch.setenv("STEAM_DEFAULT_USER_ID", "76561198000000001")

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.scheme == "https"
        return httpx.Response(
            200,
            json={
                "response": {
                    "game_count": 2,
                    "games": [
                        {"appid": 1055540, "name": "A Short Hike", "playtime_forever": 15},
                        {"appid": 413150, "name": "Stardew Valley", "playtime_forever": 0},
                    ],
                }
            },
        )

    mock_client = httpx.Client(transport=httpx.MockTransport(_mock_handler))
    repo_live = SteamLibraryRepository(
        db_path=tmp_path / "steam_live.db",
        settings=settings,
        secret_provider=SecretProvider(settings),
        http_client=mock_client,
    )
    source, games = repo_live.list_games()
    assert source == "steam_web_api"
    assert len(games) == 2
    assert any(g.title == "Stardew Valley" for g in games)
