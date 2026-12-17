"""Dependency-injected runtime container shared by Steam Backlog Concierge tools."""

from __future__ import annotations

from dataclasses import dataclass

from steam_concierge.config import AppSettings
from steam_concierge.memory.async_consolidator import AsyncMemoryConsolidator
from steam_concierge.memory.vector_store import PersistentTasteVectorStore
from steam_concierge.observability.pii_redactor import PiiRedactor
from steam_concierge.secrets import SecretProvider
from steam_concierge.steam.repository import SteamLibraryRepository


@dataclass
class ConciergeRuntime:
    """Holds repositories, memory services, and observability helpers for tool execution."""

    settings: AppSettings
    secret_provider: SecretProvider
    redactor: PiiRedactor
    steam_repo: SteamLibraryRepository
    vector_store: PersistentTasteVectorStore
    memory_consolidator: AsyncMemoryConsolidator


_ACTIVE_RUNTIME: ConciergeRuntime | None = None


def build_runtime(settings: AppSettings | None = None) -> ConciergeRuntime:
    """Construct a complete ``ConciergeRuntime`` from validated settings."""
    cfg = settings or AppSettings.from_env()
    secret_provider = SecretProvider(cfg)
    redactor = PiiRedactor(
        enable_gcp_dlp=cfg.enable_gcp_dlp,
        gcp_project_id=cfg.gcp_project_id,
    )
    steam_db_path = cfg.taste_memory_db_path.parent / "steam_catalog.db"
    steam_repo = SteamLibraryRepository(
        db_path=steam_db_path,
        settings=cfg,
        secret_provider=secret_provider,
    )
    vector_store = PersistentTasteVectorStore(
        db_path=cfg.taste_memory_db_path,
        redactor=redactor,
    )
    memory_consolidator = AsyncMemoryConsolidator(
        vector_store=vector_store,
        redactor=redactor,
    )
    return ConciergeRuntime(
        settings=cfg,
        secret_provider=secret_provider,
        redactor=redactor,
        steam_repo=steam_repo,
        vector_store=vector_store,
        memory_consolidator=memory_consolidator,
    )


def get_runtime() -> ConciergeRuntime:
    """Return the active runtime container, initializing defaults lazily."""
    global _ACTIVE_RUNTIME
    if _ACTIVE_RUNTIME is None:
        _ACTIVE_RUNTIME = build_runtime()
    return _ACTIVE_RUNTIME


def set_runtime(runtime: ConciergeRuntime | None) -> None:
    """Replace the active runtime container (used by app bootstrap and test fixtures)."""
    global _ACTIVE_RUNTIME
    _ACTIVE_RUNTIME = runtime
