"""Secure secret resolution backed by Google Cloud Secret Manager.

Enforces zero hardcoded credentials across the repository:
- In staging/production, secrets MUST be resolved from Google Cloud Secret Manager
  and fail closed if unavailable.
- In local development, Secret Manager is used when ``USE_GCP_SECRET_MANAGER=true``;
  otherwise secrets are loaded from environment variables (never hardcoded defaults).
- Secret values are cached in memory only and never logged.
"""

from __future__ import annotations

import hashlib
import os
from typing import Protocol

from steam_concierge.config import AppSettings, EnvironmentMode


class SecretResolutionError(RuntimeError):
    """Raised when a required secret cannot be securely resolved."""


class SecretManagerBackend(Protocol):
    """Minimal protocol matching Google Cloud Secret Manager access calls."""

    def access_secret(self, project_id: str, secret_name: str, version: str = "latest") -> str:
        """Fetch the UTF-8 secret payload from Secret Manager."""


class GoogleCloudSecretManagerBackend:
    """Thin wrapper around ``google.cloud.secretmanager.SecretManagerServiceClient``."""

    def __init__(self) -> None:
        self._client = None

    def _get_client(self):
        if self._client is None:
            from google.cloud import secretmanager

            self._client = secretmanager.SecretManagerServiceClient()
        return self._client

    def access_secret(self, project_id: str, secret_name: str, version: str = "latest") -> str:
        """Retrieve a secret version payload from Google Cloud Secret Manager."""
        resource_name = f"projects/{project_id}/secrets/{secret_name}/versions/{version}"
        response = self._get_client().access_secret_version(request={"name": resource_name})
        return response.payload.data.decode("utf-8").strip()


def mask_secret_fingerprint(secret_value: str) -> str:
    """Return a non-reversible fingerprint suitable for safe audit logs."""
    digest = hashlib.sha256(secret_value.encode("utf-8")).hexdigest()[:8]
    return f"sha256:{digest} (len={len(secret_value)})"


class SecretProvider:
    """Environment-aware secret loader with fail-closed production enforcement."""

    def __init__(
        self,
        settings: AppSettings,
        backend: SecretManagerBackend | None = None,
    ) -> None:
        self._settings = settings
        self._backend = backend or GoogleCloudSecretManagerBackend()
        self._cache: dict[str, str] = {}

    @property
    def _must_use_secret_manager(self) -> bool:
        return (
            self._settings.app_env in {EnvironmentMode.STAGING, EnvironmentMode.PRODUCTION}
            or self._settings.use_gcp_secret_manager
        )

    def get_secret(
        self,
        *,
        secret_name: str,
        env_var: str,
        required: bool = True,
    ) -> str | None:
        """Resolve a secret without exposing or hardcoding credentials.

        Args:
            secret_name: Secret ID in Google Cloud Secret Manager.
            env_var: Local development environment variable fallback name.
            required: If True, raises ``SecretResolutionError`` when missing.

        Returns:
            The resolved secret string, or ``None`` if optional and absent.
        """
        cache_key = f"{secret_name}:{env_var}"
        if cache_key in self._cache:
            return self._cache[cache_key]

        value: str | None = None
        if self._must_use_secret_manager:
            project_id = self._settings.gcp_project_id
            if not project_id:
                if required:
                    raise SecretResolutionError(
                        "GOOGLE_CLOUD_PROJECT must be configured to access Secret Manager "
                        f"for secret '{secret_name}'."
                    )
                return None
            try:
                value = self._backend.access_secret(project_id=project_id, secret_name=secret_name)
            except Exception as exc:
                if self._settings.app_env in {EnvironmentMode.STAGING, EnvironmentMode.PRODUCTION}:
                    raise SecretResolutionError(
                        f"Fail-closed: unable to fetch required secret '{secret_name}' from "
                        "Google Cloud Secret Manager."
                    ) from exc
                if required:
                    raise SecretResolutionError(
                        f"Unable to fetch secret '{secret_name}' from Secret Manager."
                    ) from exc
                return None
        else:
            raw_env = os.getenv(env_var)
            value = raw_env.strip() if raw_env and raw_env.strip() else None

        if not value:
            if required:
                raise SecretResolutionError(
                    f"Required secret '{secret_name}' is not configured. "
                    f"Provide it via Secret Manager or set {env_var} in local development."
                )
            return None

        self._cache[cache_key] = value
        return value

    def get_gemini_api_key(self, *, required: bool = False) -> str | None:
        """Fetch the Gemini API key (optional when authenticating via Vertex AI IAM)."""
        return self.get_secret(
            secret_name=self._settings.gemini_api_key_secret_name,
            env_var="GOOGLE_API_KEY",
            required=required,
        )

    def get_steam_web_api_key(self, *, required: bool = False) -> str | None:
        """Fetch the optional Steam Web API key used exclusively in live Steam mode."""
        return self.get_secret(
            secret_name=self._settings.steam_api_key_secret_name,
            env_var="STEAM_WEB_API_KEY",
            required=required,
        )

    def get_steam_user_id(self) -> str | None:
        """Read optional default SteamID64 from environment for live mode."""
        raw = os.getenv("STEAM_DEFAULT_USER_ID", "").strip()
        return raw or None
