"""Shared pytest fixtures providing isolated SQLite persistence and runtime containers."""

from __future__ import annotations

from pathlib import Path

import pytest

from steam_concierge.config import AppSettings, EnvironmentMode, SteamDataMode
from steam_concierge.tools.runtime_context import ConciergeRuntime, build_runtime, set_runtime


@pytest.fixture
def isolated_settings(tmp_path: Path) -> AppSettings:
    """Return AppSettings pointing at isolated temporary SQLite databases."""
    return AppSettings(
        app_env=EnvironmentMode.LOCAL,
        steam_data_mode=SteamDataMode.SYNTHETIC,
        session_db_url=f"sqlite+aiosqlite:///{tmp_path / 'sessions.db'}",
        taste_memory_db_path=tmp_path / "taste_memory.db",
        otel_exporter="none",
    )


@pytest.fixture
def runtime(isolated_settings: AppSettings) -> ConciergeRuntime:
    """Build and activate a fresh ConciergeRuntime for each test case."""
    rt = build_runtime(isolated_settings)
    set_runtime(rt)
    yield rt
    set_runtime(None)
