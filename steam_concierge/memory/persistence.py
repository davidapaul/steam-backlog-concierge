"""Persistent ADK session & long-term memory service factories.

- Sessions: Uses ADK's ``DatabaseSessionService`` backed by SQLite (``sqlite+aiosqlite``)
  locally or Cloud SQL PostgreSQL via ``SESSION_DB_URL``.
- Long-Term Memory: Implements a custom persistent ADK ``BaseMemoryService`` backed
  by ``PersistentTasteVectorStore`` for local/Cloud Run runs, and automatically
  switches to ``VertexAiMemoryBankService`` when ``VERTEX_AGENT_ENGINE_ID`` is set.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from google.adk.memory.base_memory_service import BaseMemoryService, SearchMemoryResponse
from google.adk.memory.memory_entry import MemoryEntry
from google.adk.sessions import BaseSessionService, DatabaseSessionService, Session
from google.genai import types

from steam_concierge.config import AppSettings
from steam_concierge.memory.vector_store import PersistentTasteVectorStore
from steam_concierge.observability.logging import get_logger
from steam_concierge.observability.pii_redactor import PiiRedactor


class PersistentSqliteVectorMemoryService(BaseMemoryService):
    """ADK ``BaseMemoryService`` adapter over ``PersistentTasteVectorStore`` with PII scrubbing."""

    def __init__(
        self,
        *,
        vector_store: PersistentTasteVectorStore,
        redactor: PiiRedactor | None = None,
    ) -> None:
        self._vector_store = vector_store
        self._redactor = redactor or PiiRedactor()
        self._logger = get_logger("memory.vector_service")

    async def add_session_to_memory(self, session: Session) -> None:
        """Extract key text from session events, redact PII, and persist into vector storage."""
        snippets: list[str] = []
        for event in session.events or []:
            content = getattr(event, "content", None)
            parts = getattr(content, "parts", None) or []
            for part in parts:
                text = getattr(part, "text", None)
                if text and text.strip():
                    snippets.append(text.strip())

        if not snippets:
            return

        # Keep the most recent turns compact to prevent memory bloat (sliding window)
        condensed = " | ".join(snippets[-4:])[:600]
        cleaned = self._redactor.redact_text(condensed).sanitized
        self._vector_store.add_memory(
            summary=f"Session insight: {cleaned}",
            category="preference",
            user_id=session.user_id,
        )
        self._logger.info(
            "session_persisted_to_vector_memory",
            session_id=session.id,
            user_id=session.user_id,
            event_count=len(session.events or []),
        )

    async def search_memory(
        self,
        *,
        app_name: str,
        user_id: str,
        query: str,
    ) -> SearchMemoryResponse:
        """Query persistent SQLite vector memory and return ADK ``MemoryEntry`` objects."""
        matches = self._vector_store.search(query=query, top_k=5)
        entries = [
            MemoryEntry(
                content=types.Content(
                    role="model",
                    parts=[types.Part(text=f"[{m.category}] {m.summary}")],
                ),
                id=m.memory_id,
                author="steam_concierge_memory",
                timestamp=m.created_at or datetime.now(UTC).isoformat(),
                custom_metadata={
                    "category": m.category,
                    "similarity_score": m.similarity_score,
                    "app_name": app_name,
                    "user_id": user_id,
                },
            )
            for m in matches
        ]
        return SearchMemoryResponse(memories=entries)


def create_session_service(settings: AppSettings) -> BaseSessionService:
    """Create a persistent ADK ``DatabaseSessionService`` (SQLite or Cloud SQL)."""
    db_url = settings.session_db_url
    if db_url.startswith("sqlite") and ":///" in db_url:
        raw_path = db_url.split(":///", 1)[1]
        if raw_path and raw_path != ":memory:":
            Path(raw_path).parent.mkdir(parents=True, exist_ok=True)
    return DatabaseSessionService(db_url=db_url)


def create_memory_service(
    settings: AppSettings,
    *,
    vector_store: PersistentTasteVectorStore,
    redactor: PiiRedactor | None = None,
) -> BaseMemoryService:
    """Create Vertex AI Memory Bank when configured on GCP, else persistent SQLite vector memory."""
    if settings.vertex_agent_engine_id and settings.gcp_project_id:
        from google.adk.memory.vertex_ai_memory_bank_service import VertexAiMemoryBankService

        return VertexAiMemoryBankService(
            project=settings.gcp_project_id,
            location=settings.gcp_location,
            agent_engine_id=settings.vertex_agent_engine_id,
        )
    return PersistentSqliteVectorMemoryService(
        vector_store=vector_store,
        redactor=redactor,
    )
