"""Tests for PII redaction (regex + GCP DLP hook) and Secret Manager fail-closed security."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from steam_concierge.config import AppSettings, EnvironmentMode
from steam_concierge.observability.pii_redactor import PiiRedactor
from steam_concierge.secrets import (
    SecretProvider,
    SecretResolutionError,
    mask_secret_fingerprint,
)


def test_pii_redactor_scrubs_steam_ids_emails_api_keys_and_tokens() -> None:
    """Active scrubbing must redact emails, SteamID64, API keys, phones, SSNs, and IPs."""
    redactor = PiiRedactor()
    fake_google_key = "AIzaSy" + "A1B2C3D4E5F6G7H8I9J0K1L2M3"
    fake_steam_key = "0123456789abcdef0123456789abcdef"
    payload = {
        "note": (
            f"Contact gamer@example.com or 555-867-5309; SteamID 76561198012345678 "
            f"from 192.168.1.42 with key={fake_steam_key} and {fake_google_key} "
            "and SSN 123-45-6789."
        ),
        "authorization": "Bearer super-secret-jwt-value",
        "steam_api_key": fake_steam_key,
    }

    result = redactor.redact_object(payload)
    sanitized_note = result.sanitized["note"]
    assert "gamer@example.com" not in sanitized_note
    assert "76561198012345678" not in sanitized_note
    assert fake_google_key not in sanitized_note
    assert fake_steam_key not in sanitized_note
    assert "123-45-6789" not in sanitized_note
    assert "192.168.1.42" not in sanitized_note
    assert "[REDACTED_EMAIL]" in sanitized_note
    assert "[REDACTED_STEAM_ID]" in sanitized_note
    assert result.sanitized["authorization"] == "[REDACTED_SECRET_FIELD]"
    assert result.sanitized["steam_api_key"] == "[REDACTED_SECRET_FIELD]"
    assert result.redaction_count >= 7


def test_pii_redactor_invokes_gcp_dlp_when_enabled() -> None:
    """When ENABLE_GCP_DLP is configured, Cloud DLP deidentification runs before local patterns."""

    class _FakeDlpClient:
        def __init__(self) -> None:
            self.called = False

        def deidentify_content(self, *, request: dict):
            self.called = True
            assert request["parent"] == "projects/demo-proj/locations/global"
            original = request["item"]["value"]
            return SimpleNamespace(
                item=SimpleNamespace(value=original.replace("Jane Doe", "[PERSON_NAME]"))
            )

    fake_dlp = _FakeDlpClient()
    redactor = PiiRedactor(
        enable_gcp_dlp=True,
        gcp_project_id="demo-proj",
        dlp_client=fake_dlp,
    )
    res = redactor.redact_text("Player Jane Doe wants a short puzzle game.")
    assert fake_dlp.called
    assert "Jane Doe" not in res.sanitized
    assert "GCP_DLP_DEIDENTIFIED" in res.categories


def test_secret_provider_uses_secret_manager_and_fails_closed_in_prod(monkeypatch) -> None:
    """Production must require Secret Manager and fail closed rather than falling back to defaults."""

    class _FakeSmBackend:
        def __init__(self, values: dict[str, str]) -> None:
            self.values = values
            self.calls: list[tuple[str, str]] = []

        def access_secret(self, project_id: str, secret_name: str, version: str = "latest") -> str:
            self.calls.append((project_id, secret_name))
            if secret_name not in self.values:
                raise RuntimeError("secret not found")
            return self.values[secret_name]

    prod_settings = AppSettings(
        app_env=EnvironmentMode.PRODUCTION,
        gcp_project_id="prod-concierge-project",
    )
    backend = _FakeSmBackend({"steam-concierge-gemini-api-key": "sm-injected-value-123"})
    provider = SecretProvider(prod_settings, backend=backend)

    # Even if env var is set, production resolves strictly through Secret Manager
    monkeypatch.setenv("GOOGLE_API_KEY", "local-env-should-not-override-prod")
    val = provider.get_gemini_api_key(required=True)
    assert val == "sm-injected-value-123"
    assert backend.calls == [("prod-concierge-project", "steam-concierge-gemini-api-key")]
    assert "sm-injected-value-123" not in mask_secret_fingerprint(val)

    # Missing required secret in production fails closed
    with pytest.raises(SecretResolutionError):
        provider.get_steam_web_api_key(required=True)
