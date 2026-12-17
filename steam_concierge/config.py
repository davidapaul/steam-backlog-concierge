"""Application configuration and strategic Gemini model routing policy.

Centralizes environment settings, persistence paths, compaction knobs, and
explicit model routing rules so lightweight retrieval/guardrail/triage tasks
use Gemini Flash while multi-constraint schedule reasoning uses Gemini Pro.
"""

from __future__ import annotations

import os
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field


class EnvironmentMode(StrEnum):
    """Supported deployment environments."""

    LOCAL = "local"
    STAGING = "staging"
    PRODUCTION = "production"


class SteamDataMode(StrEnum):
    """Determines whether Steam catalog reads use synthetic data or Steam Web API."""

    SYNTHETIC = "synthetic"
    LIVE = "live"


class ModelTier(StrEnum):
    """Logical capability tiers for strategic Gemini model routing."""

    FAST_TRIAGE = "fast_triage"
    FAST_RETRIEVAL = "fast_retrieval"
    COMPLEX_PLANNING = "complex_planning"
    SELF_EVAL_CRITIC = "self_eval_critic"
    FAST_PRESENTATION = "fast_presentation"
    ACTION_EXECUTION = "action_execution"
    HISTORY_COMPACTION = "history_compaction"


class ModelRoutingDecision(BaseModel):
    """Auditable record describing why a specific Gemini model was selected."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    tier: ModelTier
    model_name: str
    rationale: str


class ModelRouter(BaseModel):
    """Strategic model router separating low-latency Flash and deep-reasoning Pro."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    fast_model: str = Field(
        default="gemini-2.5-flash",
        description="Low-latency, cost-efficient model for triage, tool calls, and critic checks.",
    )
    reasoning_model: str = Field(
        default="gemini-2.5-pro",
        description="Higher-reasoning model reserved for multi-constraint schedule & novelty planning.",
    )

    def resolve(self, tier: ModelTier) -> ModelRoutingDecision:
        """Resolve a capability tier into a concrete Gemini model and rationale."""
        if tier == ModelTier.COMPLEX_PLANNING:
            return ModelRoutingDecision(
                tier=tier,
                model_name=self.reasoning_model,
                rationale=(
                    "Multi-constraint weekly schedule optimization, energy balancing, and "
                    "novelty trade-off synthesis require deeper Pro-tier reasoning."
                ),
            )

        rationales: dict[ModelTier, str] = {
            ModelTier.FAST_TRIAGE: "Coordinator intent routing prioritizes minimal first-token latency.",
            ModelTier.FAST_RETRIEVAL: "Parallel Steam library and taste memory tool calls are I/O-bound.",
            ModelTier.SELF_EVAL_CRITIC: "Structured rubric verification against constraints runs fastest on Flash.",
            ModelTier.FAST_PRESENTATION: "Formatting validated JSON plans into concise prose needs Flash speed.",
            ModelTier.ACTION_EXECUTION: "Deterministic backlog mutations and HITL checks favor Flash.",
            ModelTier.HISTORY_COMPACTION: "Background sliding-window summarization optimizes token cost on Flash.",
        }
        return ModelRoutingDecision(
            tier=tier,
            model_name=self.fast_model,
            rationale=rationales[tier],
        )

    def model_for(self, tier: ModelTier) -> str:
        """Return only the Gemini model identifier for the given capability tier."""
        return self.resolve(tier).model_name


class AppSettings(BaseModel):
    """Validated runtime settings for Steam Backlog Concierge."""

    model_config = ConfigDict(extra="forbid")

    app_name: str = Field(default="steam_concierge")
    app_env: EnvironmentMode = Field(default=EnvironmentMode.LOCAL)
    steam_data_mode: SteamDataMode = Field(default=SteamDataMode.SYNTHETIC)

    # Google Cloud & Vertex AI
    gcp_project_id: str | None = Field(default=None)
    gcp_location: str = Field(default="us-central1")
    vertex_agent_engine_id: str | None = Field(default=None)
    use_vertex_ai: bool = Field(default=False)

    # Secret Manager
    use_gcp_secret_manager: bool = Field(default=False)
    gemini_api_key_secret_name: str = Field(default="steam-concierge-gemini-api-key")
    steam_api_key_secret_name: str = Field(default="steam-concierge-steam-api-key")

    # Model routing
    fast_model: str = Field(default="gemini-2.5-flash")
    reasoning_model: str = Field(default="gemini-2.5-pro")

    # Persistence & Context Compaction
    session_db_url: str = Field(default="sqlite+aiosqlite:///./data/adk_sessions.db")
    taste_memory_db_path: Path = Field(default=Path("./data/taste_memory.db"))
    compaction_interval: int = Field(default=4, ge=2, le=50)
    compaction_overlap_size: int = Field(default=1, ge=0, le=10)
    enable_context_caching: bool = Field(default=False)

    # Observability & Guardrails
    log_level: str = Field(default="INFO")
    otel_exporter: str = Field(default="none")
    enable_gcp_dlp: bool = Field(default=False)
    enable_model_armor: bool = Field(default=False)
    model_armor_template_id: str | None = Field(default=None)

    @property
    def model_router(self) -> ModelRouter:
        """Build the configured strategic model router."""
        return ModelRouter(
            fast_model=self.fast_model,
            reasoning_model=self.reasoning_model,
        )

    @classmethod
    def from_env(cls) -> AppSettings:
        """Load settings cleanly from environment variables without reading secrets directly."""

        def _bool(key: str, default: bool = False) -> bool:
            raw = os.getenv(key)
            if raw is None:
                return default
            return raw.strip().lower() in {"1", "true", "yes", "on"}

        env_raw = os.getenv("APP_ENV", "local").strip().lower()
        mode_raw = os.getenv("STEAM_DATA_MODE", "synthetic").strip().lower()
        return cls(
            app_env=EnvironmentMode(env_raw),
            steam_data_mode=SteamDataMode(mode_raw),
            gcp_project_id=os.getenv("GOOGLE_CLOUD_PROJECT") or None,
            gcp_location=os.getenv("GOOGLE_CLOUD_LOCATION", "us-central1"),
            vertex_agent_engine_id=os.getenv("VERTEX_AGENT_ENGINE_ID") or None,
            use_vertex_ai=_bool("GOOGLE_GENAI_USE_VERTEXAI", False),
            use_gcp_secret_manager=_bool("USE_GCP_SECRET_MANAGER", False),
            gemini_api_key_secret_name=os.getenv(
                "GEMINI_API_KEY_SECRET_NAME",
                "steam-concierge-gemini-api-key",
            ),
            steam_api_key_secret_name=os.getenv(
                "STEAM_API_KEY_SECRET_NAME",
                "steam-concierge-steam-api-key",
            ),
            fast_model=os.getenv("GEMINI_FAST_MODEL", "gemini-2.5-flash"),
            reasoning_model=os.getenv("GEMINI_REASONING_MODEL", "gemini-2.5-pro"),
            session_db_url=os.getenv(
                "SESSION_DB_URL",
                "sqlite+aiosqlite:///./data/adk_sessions.db",
            ),
            taste_memory_db_path=Path(os.getenv("TASTE_MEMORY_DB_PATH", "./data/taste_memory.db")),
            compaction_interval=int(os.getenv("COMPACTION_INTERVAL", "4")),
            compaction_overlap_size=int(os.getenv("COMPACTION_OVERLAP_SIZE", "1")),
            enable_context_caching=_bool("ENABLE_CONTEXT_CACHING", False),
            log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
            otel_exporter=os.getenv("OTEL_EXPORTER", "none").strip().lower(),
            enable_gcp_dlp=_bool("ENABLE_GCP_DLP", False),
            enable_model_armor=_bool("ENABLE_MODEL_ARMOR", False),
            model_armor_template_id=os.getenv("MODEL_ARMOR_TEMPLATE_ID") or None,
        )
