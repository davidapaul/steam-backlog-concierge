"""Tests for Category 2: Persistent Session State, Vector Taste Memory, and Async Consolidation."""

from __future__ import annotations

from pathlib import Path

import pytest
from google.adk.events import Event
from google.genai import types

from steam_concierge.memory.persistence import (
    PersistentSqliteVectorMemoryService,
    create_session_service,
)
from steam_concierge.memory.vector_store import PersistentTasteVectorStore
from steam_concierge.tools import (
    record_completed_play_session_feedback,
    search_player_taste_and_fatigue_memory,
)


@pytest.mark.asyncio
async def test_database_session_service_persists_across_instances(isolated_settings) -> None:
    """ADK DatabaseSessionService must persist sessions to SQLite and reload them cleanly."""
    svc1 = create_session_service(isolated_settings)
    created = await svc1.create_session(
        app_name="steam_concierge",
        user_id="player_42",
        session_id="sess_persist_01",
        state={"preferred_slot_minutes": 35},
    )
    assert created.id == "sess_persist_01"

    # Re-open a fresh service instance against the same SQLite database
    svc2 = create_session_service(isolated_settings)
    reloaded = await svc2.get_session(
        app_name="steam_concierge",
        user_id="player_42",
        session_id="sess_persist_01",
    )
    assert reloaded is not None
    assert reloaded.state["preferred_slot_minutes"] == 35


def test_persistent_vector_store_survives_restart_and_redacts_pii(tmp_path: Path) -> None:
    """Taste memories persist on disk across store instances and scrub PII prior to write."""
    db_path = tmp_path / "vector_restart.db"
    store1 = PersistentTasteVectorStore(db_path=db_path)
    _, had_pii = store1.add_memory(
        summary="Loved detective puzzles with SteamID 76561198011112222 and alice@example.com.",
        category="preference",
        genres=["Detective", "Puzzle"],
    )
    assert had_pii is True

    store2 = PersistentTasteVectorStore(db_path=db_path)
    matches = store2.search(query="detective puzzle mysteries", top_k=3)
    assert matches
    top = matches[0]
    assert "detective puzzles" in top.summary.lower()
    assert "76561198011112222" not in top.summary
    assert "alice@example.com" not in top.summary


@pytest.mark.asyncio
async def test_async_background_memory_consolidation_does_not_block(runtime) -> None:
    """Play session feedback queues a background asyncio task and persists after drain()."""
    result = record_completed_play_session_feedback(
        app_id=1562430,
        minutes_played=35,
        outcome="loved",
        notes="Eerie fishing loop felt super fresh! Contact me at player@example.com.",
    )
    assert result["status"] == "success"
    assert result["updated_playtime_minutes"] == 35
    assert result["memory_consolidation_queued"] is True
    assert result["pii_redacted"] is True

    # Background task completes cleanly when drained
    await runtime.memory_consolidator.drain(timeout_seconds=5.0)
    assert runtime.memory_consolidator.completed_count >= 1

    memory_search = search_player_taste_and_fatigue_memory(query="eerie fishing loop DREDGE")
    assert memory_search["status"] == "success"
    combined = " ".join(m["summary"] for m in memory_search["matches"])
    assert "DREDGE" in combined
    assert "player@example.com" not in combined


@pytest.mark.asyncio
async def test_adk_base_memory_service_session_ingestion_and_search(
    isolated_settings, runtime
) -> None:
    """PersistentSqliteVectorMemoryService satisfies ADK BaseMemoryService add & search contracts."""
    session_service = create_session_service(isolated_settings)
    session = await session_service.create_session(
        app_name="steam_concierge",
        user_id="player_99",
        session_id="sess_mem_01",
    )
    event = Event(
        author="user",
        content=types.Content(
            role="user",
            parts=[
                types.Part(text="I really want a peaceful meditative tile-building game tonight.")
            ],
        ),
    )
    await session_service.append_event(session, event)
    updated_session = await session_service.get_session(
        app_name="steam_concierge",
        user_id="player_99",
        session_id="sess_mem_01",
    )

    mem_service = PersistentSqliteVectorMemoryService(
        vector_store=runtime.vector_store,
        redactor=runtime.redactor,
    )
    await mem_service.add_session_to_memory(updated_session)

    search_resp = await mem_service.search_memory(
        app_name="steam_concierge",
        user_id="player_99",
        query="peaceful meditative tile-building",
    )
    assert search_resp.memories
    assert any("tile-building" in m.content.parts[0].text for m in search_resp.memories)
