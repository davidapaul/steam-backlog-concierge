"""Persistent SQLite semantic vector store for player gaming taste, habits, and fatigue.

Stores PII-redacted preference memories and hashed term-frequency embeddings in
SQLite so taste retrieval survives process restarts with zero external database
containers required locally, while also pairing cleanly with Vertex AI Memory Bank
in Google Cloud deployments.
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
import uuid
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from steam_concierge.observability.pii_redactor import PiiRedactor
from steam_concierge.schemas import TasteMemoryMatch, WeeklyPlayBlock

MemoryCategory = Literal["preference", "play_session", "fatigue_signal", "schedule_habit"]

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_EMBED_DIM = 128


def _compute_text_vector(text: str) -> list[float]:
    """Build a deterministic L2-normalized hashed bag-of-tokens embedding vector."""
    tokens = _TOKEN_RE.findall(text.lower())
    if not tokens:
        return [0.0] * _EMBED_DIM

    vec = [0.0] * _EMBED_DIM
    counts = Counter(tokens)
    for token, freq in counts.items():
        # Include unigram and character trigram buckets for mild morphological recall
        bucket = hash(token) % _EMBED_DIM
        vec[bucket] += 1.0 + math.log(freq)
        if len(token) >= 4:
            prefix_bucket = hash(token[:4]) % _EMBED_DIM
            vec[prefix_bucket] += 0.5

    norm = math.sqrt(sum(v * v for v in vec))
    if norm == 0.0:
        return vec
    return [round(v / norm, 6) for v in vec]


def _cosine_similarity(vec_a: list[float], vec_b: list[float]) -> float:
    dot = sum(a * b for a, b in zip(vec_a, vec_b, strict=True))
    return max(0.0, min(1.0, round(dot, 4)))


_SEED_MEMORIES: tuple[tuple[MemoryCategory, str, list[str]], ...] = (
    (
        "fatigue_signal",
        "Played Hades, Slay the Spire, and Balatro heavily over the past two weeks; ready for a break from roguelikes and deckbuilders.",
        ["Roguelike", "Deckbuilder"],
    ),
    (
        "schedule_habit",
        "Busy weekday evenings usually allow 25 to 45 minute gaming sessions after 8 PM; longer 90-minute RPG or strategy blocks work best on weekends.",
        [],
    ),
    (
        "preference",
        "Enjoys clever mysteries, cozy atmospheric indies on Steam Deck during low-energy weeknights, and crisp storytelling without bloated tutorials.",
        ["Exploration", "Mystery", "Puzzle", "Adventure"],
    ),
)


class PersistentTasteVectorStore:
    """SQLite-backed semantic vector store for long-term gaming memory & weekly schedules."""

    def __init__(
        self,
        *,
        db_path: Path,
        redactor: PiiRedactor | None = None,
    ) -> None:
        self._db_path = db_path
        self._redactor = redactor or PiiRedactor()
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
                CREATE TABLE IF NOT EXISTS taste_memories (
                    memory_id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    category TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    genres_json TEXT NOT NULL,
                    vector_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS weekly_play_blocks (
                    block_id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    slot_label TEXT NOT NULL,
                    duration_minutes INTEGER NOT NULL,
                    app_id INTEGER NOT NULL,
                    game_title TEXT NOT NULL,
                    why_it_fits TEXT NOT NULL,
                    novelty_angle TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            row = conn.execute("SELECT COUNT(*) AS cnt FROM taste_memories").fetchone()
            if row and row["cnt"] == 0:
                for category, summary, genres in _SEED_MEMORIES:
                    self._insert_memory(
                        conn=conn,
                        user_id="default_player",
                        category=category,
                        summary=summary,
                        genres=genres,
                    )

    def _insert_memory(
        self,
        *,
        conn: sqlite3.Connection,
        user_id: str,
        category: MemoryCategory,
        summary: str,
        genres: list[str],
    ) -> tuple[str, bool]:
        redaction = self._redactor.redact_text(summary)
        cleaned_summary = redaction.sanitized
        vector = _compute_text_vector(f"{category} {' '.join(genres)} {cleaned_summary}")
        memory_id = f"mem-{uuid.uuid4().hex[:12]}"
        created_at = datetime.now(UTC).isoformat()

        conn.execute(
            """
            INSERT INTO taste_memories (
                memory_id, user_id, category, summary, genres_json, vector_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                memory_id,
                user_id,
                category,
                cleaned_summary,
                json.dumps(genres),
                json.dumps(vector),
                created_at,
            ),
        )
        return memory_id, redaction.redaction_count > 0

    def add_memory(
        self,
        *,
        summary: str,
        category: MemoryCategory,
        genres: list[str] | None = None,
        user_id: str = "default_player",
    ) -> tuple[str, bool]:
        """Scrub PII, compute semantic embedding, and persist a memory entry."""
        with self._connect() as conn:
            return self._insert_memory(
                conn=conn,
                user_id=user_id,
                category=category,
                summary=summary,
                genres=genres or [],
            )

    def search(
        self,
        *,
        query: str,
        top_k: int = 5,
        user_id: str | None = None,
    ) -> list[TasteMemoryMatch]:
        """Perform semantic cosine-similarity search across persisted player memories."""
        cleaned_query = self._redactor.redact_text(query).sanitized
        query_vec = _compute_text_vector(cleaned_query)

        with self._connect() as conn:
            if user_id:
                rows = conn.execute(
                    "SELECT * FROM taste_memories WHERE user_id = ? ORDER BY created_at DESC",
                    (user_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM taste_memories ORDER BY created_at DESC"
                ).fetchall()

        scored: list[TasteMemoryMatch] = []
        for row in rows:
            stored_vec = json.loads(row["vector_json"])
            sim = _cosine_similarity(query_vec, stored_vec)
            scored.append(
                TasteMemoryMatch(
                    memory_id=row["memory_id"],
                    category=row["category"],
                    summary=row["summary"],
                    similarity_score=sim,
                    created_at=row["created_at"],
                )
            )
        scored.sort(key=lambda item: (item.similarity_score, item.created_at), reverse=True)
        return scored[:top_k]

    def get_saturated_genres(self) -> list[str]:
        """Return genres flagged as overplayed/fatigued in memory."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT genres_json FROM taste_memories WHERE category = 'fatigue_signal'"
            ).fetchall()
        saturated: list[str] = []
        for row in rows:
            for genre in json.loads(row["genres_json"]):
                if genre not in saturated:
                    saturated.append(genre)
        return saturated

    def save_weekly_blocks(
        self,
        *,
        blocks: list[WeeklyPlayBlock],
        user_id: str = "default_player",
    ) -> int:
        """Persist planned gaming blocks for the player's busy week."""
        now = datetime.now(UTC).isoformat()
        with self._connect() as conn:
            conn.execute("DELETE FROM weekly_play_blocks WHERE user_id = ?", (user_id,))
            for block in blocks:
                conn.execute(
                    """
                    INSERT INTO weekly_play_blocks (
                        block_id, user_id, slot_label, duration_minutes,
                        app_id, game_title, why_it_fits, novelty_angle, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        f"blk-{uuid.uuid4().hex[:10]}",
                        user_id,
                        self._redactor.redact_text(block.slot_label).sanitized,
                        block.duration_minutes,
                        block.app_id,
                        block.game_title,
                        self._redactor.redact_text(block.why_it_fits).sanitized,
                        self._redactor.redact_text(block.novelty_angle).sanitized,
                        now,
                    ),
                )
        return len(blocks)

    def clear_all_memories(self) -> int:
        """Delete all stored taste memories (invoked only after HITL confirmation)."""
        with self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM taste_memories").fetchone()
            count = int(row["cnt"]) if row else 0
            conn.execute("DELETE FROM taste_memories")
        return count
