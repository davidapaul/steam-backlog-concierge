"""Asynchronous background memory consolidation to avoid blocking user responses.

Uses ``asyncio.create_task`` so PII redaction, preference/fatigue extraction,
and ADK ``memory_service.add_session_to_memory`` run off the interactive critical path.
Tracks active tasks cleanly and supports ``drain()`` for graceful shutdown and tests.
"""

from __future__ import annotations

import asyncio
from typing import Any

from google.adk.memory.base_memory_service import BaseMemoryService
from google.adk.sessions import Session

from steam_concierge.memory.vector_store import MemoryCategory, PersistentTasteVectorStore
from steam_concierge.observability.logging import get_logger
from steam_concierge.observability.pii_redactor import PiiRedactor
from steam_concierge.observability.tracing import traced_span


class AsyncMemoryConsolidator:
    """Non-blocking background worker for session summarization and taste vector updates."""

    def __init__(
        self,
        *,
        vector_store: PersistentTasteVectorStore,
        redactor: PiiRedactor | None = None,
    ) -> None:
        self._vector_store = vector_store
        self._redactor = redactor or PiiRedactor()
        self._logger = get_logger("memory.async_consolidator")
        self._pending_tasks: set[asyncio.Task[Any]] = set()
        self._completed_count = 0

    @property
    def pending_task_count(self) -> int:
        """Number of background memory tasks currently in flight."""
        return len(self._pending_tasks)

    @property
    def completed_count(self) -> int:
        """Total number of background memory consolidations finished."""
        return self._completed_count

    def _track_task(self, task: asyncio.Task[Any]) -> None:
        self._pending_tasks.add(task)

        def _on_done(done_task: asyncio.Task[Any]) -> None:
            self._pending_tasks.discard(done_task)
            if done_task.cancelled():
                return
            exc = done_task.exception()
            if exc is not None:
                self._logger.error(
                    "async_memory_task_failed",
                    error_type=type(exc).__name__,
                    error_detail=self._redactor.redact_text(str(exc)).sanitized,
                )
            else:
                self._completed_count += 1

        task.add_done_callback(_on_done)

    async def _consolidate_session(
        self,
        *,
        session: Session,
        memory_service: BaseMemoryService | None,
    ) -> None:
        with traced_span(
            "memory.consolidate_session",
            {"adk.session_id": session.id, "adk.event_count": len(session.events or [])},
        ):
            if memory_service is not None:
                await memory_service.add_session_to_memory(session)
            self._logger.info(
                "async_session_memory_consolidated",
                session_id=session.id,
                event_count=len(session.events or []),
            )

    async def _consolidate_feedback(
        self,
        *,
        summary: str,
        category: MemoryCategory,
        genres: list[str],
        user_id: str,
    ) -> None:
        with traced_span(
            "memory.consolidate_feedback",
            {"memory.category": category, "memory.genre_count": len(genres)},
        ):
            # Offload SQLite write & vectorization so the event loop never stalls.
            memory_id, had_pii = await asyncio.to_thread(
                self._vector_store.add_memory,
                summary=summary,
                category=category,
                genres=genres,
                user_id=user_id,
            )
            self._logger.info(
                "async_feedback_memory_consolidated",
                memory_id=memory_id,
                category=category,
                pii_redacted=had_pii,
            )

    def schedule_session_consolidation(
        self,
        *,
        session: Session,
        memory_service: BaseMemoryService | None,
    ) -> bool:
        """Enqueue background ADK session memory consolidation without blocking."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return False

        task = loop.create_task(
            self._consolidate_session(session=session, memory_service=memory_service),
            name=f"consolidate-session-{session.id}",
        )
        self._track_task(task)
        return True

    def schedule_feedback_consolidation(
        self,
        *,
        summary: str,
        category: MemoryCategory,
        genres: list[str],
        user_id: str = "default_player",
    ) -> bool:
        """Enqueue PII-redacted taste/fatigue memory persistence in the background.

        Falls back to synchronous persistence if invoked outside a running event loop.
        """
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self._vector_store.add_memory(
                summary=summary,
                category=category,
                genres=genres,
                user_id=user_id,
            )
            self._completed_count += 1
            return False

        task = loop.create_task(
            self._consolidate_feedback(
                summary=summary,
                category=category,
                genres=genres,
                user_id=user_id,
            ),
            name=f"consolidate-feedback-{category}",
        )
        self._track_task(task)
        return True

    async def drain(self, timeout_seconds: float = 5.0) -> None:
        """Await all in-flight background memory consolidation tasks."""
        if not self._pending_tasks:
            return
        await asyncio.wait(list(self._pending_tasks), timeout=timeout_seconds)
