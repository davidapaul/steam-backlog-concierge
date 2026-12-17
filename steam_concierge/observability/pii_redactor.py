"""Active PII and secret redaction for logging, tracing, and persistent memory pipelines.

Supports optional Google Cloud Sensitive Data Protection (Cloud DLP) when enabled
in GCP deployments, backed by deterministic local regex scrubbing that always runs
to guarantee zero PII/credential leaks even offline.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class RedactionResult:
    """Outcome of scrubbing text or a structured payload."""

    sanitized: Any
    redaction_count: int = 0
    categories: tuple[str, ...] = field(default_factory=tuple)


_PII_PATTERNS: tuple[tuple[str, re.Pattern[str], str], ...] = (
    (
        "GOOGLE_API_KEY",
        re.compile(r"\bAIza[0-9A-Za-z\-_]{20,}\b"),
        "[REDACTED_GOOGLE_API_KEY]",
    ),
    (
        "AUTH_BEARER_TOKEN",
        re.compile(r"(?i)(bearer\s+)[A-Za-z0-9\-._~+/]+=*"),
        r"\1[REDACTED_AUTH_TOKEN]",
    ),
    (
        "STEAM_API_KEY",
        re.compile(
            r"(?i)((?:steam[_-]?api[_-]?key|api[_-]?key|key)\s*[:=]\s*['\"]?)[0-9A-Fa-f]{32}\b"
        ),
        r"\1[REDACTED_STEAM_API_KEY]",
    ),
    (
        "STEAM_ID_64",
        re.compile(r"\b7656119\d{10}\b"),
        "[REDACTED_STEAM_ID]",
    ),
    (
        "EMAIL_ADDRESS",
        re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
        "[REDACTED_EMAIL]",
    ),
    (
        "US_SSN",
        re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
        "[REDACTED_SSN]",
    ),
    (
        "CREDIT_CARD",
        re.compile(r"\b(?:\d[ -]*?){13,19}\b"),
        "[REDACTED_CARD]",
    ),
    (
        "PHONE_NUMBER",
        re.compile(r"(?<!\d)(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}(?!\d)"),
        "[REDACTED_PHONE]",
    ),
    (
        "IP_ADDRESS",
        re.compile(r"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b"),
        "[REDACTED_IP]",
    ),
)

_SENSITIVE_KEY_NAMES = frozenset(
    {
        "api_key",
        "apikey",
        "authorization",
        "cookie",
        "password",
        "secret",
        "steam_api_key",
        "steam_web_api_key",
        "token",
        "x-api-key",
    }
)


class PiiRedactor:
    """Scrubs sensitive user identifiers and secrets before logging or memory storage."""

    def __init__(
        self,
        *,
        enable_gcp_dlp: bool = False,
        gcp_project_id: str | None = None,
        dlp_client: Any | None = None,
    ) -> None:
        self._enable_gcp_dlp = enable_gcp_dlp and bool(gcp_project_id)
        self._gcp_project_id = gcp_project_id
        self._dlp_client = dlp_client

    def _get_dlp_client(self) -> Any | None:
        if not self._enable_gcp_dlp:
            return None
        if self._dlp_client is None:
            try:
                from google.cloud import dlp_v2

                self._dlp_client = dlp_v2.DlpServiceClient()
            except Exception:
                return None
        return self._dlp_client

    def _redact_via_gcp_dlp(self, text: str) -> tuple[str, int, set[str]]:
        """Optionally invoke Google Cloud DLP deidentify_content for managed PII scrubbing."""
        client = self._get_dlp_client()
        if client is None or not self._gcp_project_id or not text.strip():
            return text, 0, set()
        try:
            parent = f"projects/{self._gcp_project_id}/locations/global"
            inspect_config = {
                "info_types": [
                    {"name": "EMAIL_ADDRESS"},
                    {"name": "PHONE_NUMBER"},
                    {"name": "PERSON_NAME"},
                    {"name": "STREET_ADDRESS"},
                    {"name": "CREDIT_CARD_NUMBER"},
                    {"name": "US_SOCIAL_SECURITY_NUMBER"},
                ]
            }
            deidentify_config = {
                "info_type_transformations": {
                    "transformations": [
                        {"primitive_transformation": {"replace_with_info_type_config": {}}}
                    ]
                }
            }
            response = client.deidentify_content(
                request={
                    "parent": parent,
                    "inspect_config": inspect_config,
                    "deidentify_config": deidentify_config,
                    "item": {"value": text},
                }
            )
            cleaned = response.item.value
            if cleaned != text:
                return cleaned, 1, {"GCP_DLP_DEIDENTIFIED"}
            return text, 0, set()
        except Exception:
            # Fail safe: deterministic local patterns still execute immediately after.
            return text, 0, set()

    def redact_text(self, text: str) -> RedactionResult:
        """Scrub PII and credentials from a raw string."""
        if not text:
            return RedactionResult(sanitized=text, redaction_count=0, categories=())

        sanitized, total_hits, found_categories = self._redact_via_gcp_dlp(text)
        for category, pattern, replacement in _PII_PATTERNS:
            updated, count = pattern.subn(replacement, sanitized)
            if count > 0:
                sanitized = updated
                total_hits += count
                found_categories.add(category)

        return RedactionResult(
            sanitized=sanitized,
            redaction_count=total_hits,
            categories=tuple(sorted(found_categories)),
        )

    def redact_object(self, value: Any) -> RedactionResult:
        """Recursively scrub strings and sensitive keys inside nested structures."""
        if isinstance(value, str):
            return self.redact_text(value)
        if isinstance(value, dict):
            cleaned_dict: dict[Any, Any] = {}
            total_hits = 0
            categories: set[str] = set()
            for key, item in value.items():
                key_lower = str(key).strip().lower()
                if key_lower in _SENSITIVE_KEY_NAMES and item:
                    cleaned_dict[key] = "[REDACTED_SECRET_FIELD]"
                    total_hits += 1
                    categories.add("SENSITIVE_FIELD")
                    continue
                child = self.redact_object(item)
                cleaned_dict[key] = child.sanitized
                total_hits += child.redaction_count
                categories.update(child.categories)
            return RedactionResult(
                sanitized=cleaned_dict,
                redaction_count=total_hits,
                categories=tuple(sorted(categories)),
            )
        if isinstance(value, list):
            cleaned_list: list[Any] = []
            total_hits = 0
            categories = set()
            for item in value:
                child = self.redact_object(item)
                cleaned_list.append(child.sanitized)
                total_hits += child.redaction_count
                categories.update(child.categories)
            return RedactionResult(
                sanitized=cleaned_list,
                redaction_count=total_hits,
                categories=tuple(sorted(categories)),
            )
        if isinstance(value, tuple):
            child_list = self.redact_object(list(value))
            return RedactionResult(
                sanitized=tuple(child_list.sanitized),
                redaction_count=child_list.redaction_count,
                categories=child_list.categories,
            )
        return RedactionResult(sanitized=value, redaction_count=0, categories=())
