"""Dual-mode Steam library repository (synthetic SQLite state + optional live Steam Web API).

- Default ``synthetic`` mode seeds a local SQLite table with 24 rich backlog games so
  anyone can test recommendations, priority updates, and HITL bulk archiving with
  zero external API keys.
- Optional ``live`` mode fetches owned games from Steam's public
  ``IPlayerService/GetOwnedGames/v1`` endpoint over HTTPS using credentials resolved
  through ``SecretProvider``, enriches them with heuristic session/mood metadata,
  and falls back gracefully with guided error details if the upstream API fails.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import httpx

from steam_concierge.config import AppSettings, SteamDataMode
from steam_concierge.observability.logging import get_logger
from steam_concierge.observability.tracing import traced_span
from steam_concierge.schemas import BacklogPriorityTier, SteamGameRecord
from steam_concierge.secrets import SecretProvider
from steam_concierge.steam.catalog_data import SYNTHETIC_STEAM_CATALOG

STEAM_OWNED_GAMES_ENDPOINT = "https://api.steampowered.com/IPlayerService/GetOwnedGames/v1/"


class SteamApiError(RuntimeError):
    """Raised when live Steam Web API communication fails."""


class SteamLibraryRepository:
    """Persistent repository managing owned Steam games and backlog metadata."""

    def __init__(
        self,
        *,
        db_path: Path,
        settings: AppSettings,
        secret_provider: SecretProvider,
        http_client: httpx.Client | None = None,
    ) -> None:
        self._db_path = db_path
        self._settings = settings
        self._secret_provider = secret_provider
        self._http_client = http_client
        self._logger = get_logger("steam.repository")
        self._ensure_schema_and_seed()

    def _connect(self) -> sqlite3.Connection:
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self._db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _ensure_schema_and_seed(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS steam_games (
                    app_id INTEGER PRIMARY KEY,
                    title TEXT NOT NULL,
                    genres_json TEXT NOT NULL,
                    tags_json TEXT NOT NULL,
                    playtime_minutes INTEGER NOT NULL,
                    last_played_days_ago INTEGER,
                    typical_session_minutes INTEGER NOT NULL,
                    main_story_hours REAL NOT NULL,
                    energy_level TEXT NOT NULL,
                    mood_tags_json TEXT NOT NULL,
                    coop_supported INTEGER NOT NULL,
                    steam_deck_verified INTEGER NOT NULL,
                    metacritic_score INTEGER NOT NULL,
                    release_year INTEGER NOT NULL,
                    priority_tier TEXT NOT NULL,
                    archived INTEGER NOT NULL DEFAULT 0,
                    notes TEXT NOT NULL DEFAULT ''
                )
                """
            )
            row = conn.execute("SELECT COUNT(*) AS cnt FROM steam_games").fetchone()
            if row and row["cnt"] == 0:
                self._insert_games(conn, SYNTHETIC_STEAM_CATALOG)

    def _insert_games(
        self,
        conn: sqlite3.Connection,
        games: tuple[SteamGameRecord, ...] | list[SteamGameRecord],
    ) -> None:
        for game in games:
            conn.execute(
                """
                INSERT OR REPLACE INTO steam_games (
                    app_id, title, genres_json, tags_json, playtime_minutes,
                    last_played_days_ago, typical_session_minutes, main_story_hours,
                    energy_level, mood_tags_json, coop_supported, steam_deck_verified,
                    metacritic_score, release_year, priority_tier, archived, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    game.app_id,
                    game.title,
                    json.dumps(game.genres),
                    json.dumps(game.tags),
                    game.playtime_minutes,
                    game.last_played_days_ago,
                    game.typical_session_minutes,
                    game.main_story_hours,
                    game.energy_level,
                    json.dumps(game.mood_tags),
                    int(game.coop_supported),
                    int(game.steam_deck_verified),
                    game.metacritic_score,
                    game.release_year,
                    game.priority_tier,
                    int(game.archived),
                    game.notes,
                ),
            )

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> SteamGameRecord:
        return SteamGameRecord(
            app_id=row["app_id"],
            title=row["title"],
            genres=json.loads(row["genres_json"]),
            tags=json.loads(row["tags_json"]),
            playtime_minutes=row["playtime_minutes"],
            last_played_days_ago=row["last_played_days_ago"],
            typical_session_minutes=row["typical_session_minutes"],
            main_story_hours=row["main_story_hours"],
            energy_level=row["energy_level"],
            mood_tags=json.loads(row["mood_tags_json"]),
            coop_supported=bool(row["coop_supported"]),
            steam_deck_verified=bool(row["steam_deck_verified"]),
            metacritic_score=row["metacritic_score"],
            release_year=row["release_year"],
            priority_tier=row["priority_tier"],
            archived=bool(row["archived"]),
            notes=row["notes"],
        )

    def _fetch_live_steam_games(self) -> list[SteamGameRecord]:
        """Fetch owned games from Steam's public Web API over HTTPS."""
        api_key = self._secret_provider.get_steam_web_api_key(required=False)
        steam_id = self._secret_provider.get_steam_user_id()
        if not api_key or not steam_id:
            raise SteamApiError(
                "Live Steam mode requires STEAM_WEB_API_KEY (via Secret Manager or env) "
                "and STEAM_DEFAULT_USER_ID."
            )

        with traced_span("steam.api.get_owned_games", {"steam.mode": "live"}):
            # Pass API key via request params to Steam's HTTPS endpoint; never log params/URLs.
            params = {
                "key": api_key,
                "steamid": steam_id,
                "include_appinfo": "true",
                "include_played_free_games": "true",
                "format": "json",
            }
            try:
                if self._http_client is not None:
                    response = self._http_client.get(
                        STEAM_OWNED_GAMES_ENDPOINT,
                        params=params,
                        timeout=10.0,
                    )
                else:
                    with httpx.Client(timeout=10.0, verify=True) as client:
                        response = client.get(STEAM_OWNED_GAMES_ENDPOINT, params=params)
                response.raise_for_status()
                payload: dict[str, Any] = response.json()
            except Exception as exc:
                self._logger.warning("steam_live_fetch_failed", error_type=type(exc).__name__)
                raise SteamApiError("Failed to fetch owned games from Steam Web API.") from exc

        raw_games = payload.get("response", {}).get("games", [])
        synthetic_lookup = {g.app_id: g for g in SYNTHETIC_STEAM_CATALOG}
        records: list[SteamGameRecord] = []
        for entry in raw_games:
            app_id = int(entry.get("appid", 0))
            title = str(entry.get("name", "")).strip()
            if app_id <= 0 or not title:
                continue
            playtime = max(0, int(entry.get("playtime_forever", 0)))
            if app_id in synthetic_lookup:
                enriched = synthetic_lookup[app_id].model_copy(
                    update={"playtime_minutes": playtime, "title": title}
                )
                records.append(enriched)
            else:
                records.append(
                    SteamGameRecord(
                        app_id=app_id,
                        title=title,
                        genres=["Steam Backlog"],
                        tags=["imported-from-steam"],
                        playtime_minutes=playtime,
                        last_played_days_ago=None if playtime == 0 else 30,
                        typical_session_minutes=40,
                        main_story_hours=15.0,
                        energy_level="medium",
                        mood_tags=["story-rich"],
                        coop_supported=False,
                        steam_deck_verified=False,
                        metacritic_score=78,
                        release_year=2022,
                        priority_tier="someday",
                        notes="Imported dynamically from Steam Web API.",
                    )
                )
        return records

    def list_games(self, *, include_archived: bool = False) -> tuple[str, list[SteamGameRecord]]:
        """Return ``(data_source, games)`` from synthetic SQLite or live Steam Web API."""
        if self._settings.steam_data_mode == SteamDataMode.LIVE:
            live_games = self._fetch_live_steam_games()
            with self._connect() as conn:
                self._insert_games(conn, live_games)
            return "steam_web_api", live_games

        query = "SELECT * FROM steam_games"
        if not include_archived:
            query += " WHERE archived = 0"
        query += " ORDER BY priority_tier, title"
        with self._connect() as conn:
            rows = conn.execute(query).fetchall()
        return "synthetic", [self._row_to_record(row) for row in rows]

    def get_game(self, app_id: int) -> SteamGameRecord | None:
        """Look up a single owned Steam game by ``app_id`` using parameterized SQL."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM steam_games WHERE app_id = ?",
                (app_id,),
            ).fetchone()
        return self._row_to_record(row) if row else None

    def record_play_session(self, *, app_id: int, minutes_played: int) -> SteamGameRecord | None:
        """Increment playtime and mark the game as played today."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM steam_games WHERE app_id = ?",
                (app_id,),
            ).fetchone()
            if not row:
                return None
            new_playtime = int(row["playtime_minutes"]) + minutes_played
            conn.execute(
                """
                UPDATE steam_games
                SET playtime_minutes = ?, last_played_days_ago = 0, priority_tier = 'now_playing'
                WHERE app_id = ?
                """,
                (new_playtime, app_id),
            )
            updated = conn.execute(
                "SELECT * FROM steam_games WHERE app_id = ?",
                (app_id,),
            ).fetchone()
        return self._row_to_record(updated) if updated else None

    def update_priority_tier(
        self,
        *,
        app_id: int,
        new_tier: BacklogPriorityTier,
    ) -> tuple[SteamGameRecord, BacklogPriorityTier] | None:
        """Update the backlog priority tier for an owned game."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM steam_games WHERE app_id = ?",
                (app_id,),
            ).fetchone()
            if not row:
                return None
            previous_tier: BacklogPriorityTier = row["priority_tier"]
            archived_flag = 1 if new_tier == "archived" else 0
            conn.execute(
                """
                UPDATE steam_games
                SET priority_tier = ?, archived = ?
                WHERE app_id = ?
                """,
                (new_tier, archived_flag, app_id),
            )
            updated = conn.execute(
                "SELECT * FROM steam_games WHERE app_id = ?",
                (app_id,),
            ).fetchone()
        return (self._row_to_record(updated), previous_tier) if updated else None

    def bulk_archive_games(self, *, app_ids: list[int]) -> list[SteamGameRecord]:
        """Archive multiple owned games out of active recommendations."""
        archived_records: list[SteamGameRecord] = []
        with self._connect() as conn:
            for app_id in app_ids:
                row = conn.execute(
                    "SELECT * FROM steam_games WHERE app_id = ?",
                    (app_id,),
                ).fetchone()
                if not row:
                    continue
                conn.execute(
                    """
                    UPDATE steam_games
                    SET archived = 1, priority_tier = 'archived'
                    WHERE app_id = ?
                    """,
                    (app_id,),
                )
                updated = conn.execute(
                    "SELECT * FROM steam_games WHERE app_id = ?",
                    (app_id,),
                ).fetchone()
                if updated:
                    archived_records.append(self._row_to_record(updated))
        return archived_records
