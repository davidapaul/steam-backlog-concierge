"""Security, prompt-injection, Model Armor, and output-safety guardrails plugin.

Implements an ADK ``BasePlugin`` enforcing defense-in-depth across every model
and tool boundary:
1. Input prompt-injection / jailbreak detection + optional Google Cloud Model Armor API check.
2. Active PII and credential scrubbing before prompts reach Gemini.
3. Output scanning to block or redact leaked credentials/PII before returning to users.
4. Tool-argument policy bounds validation before sensitive tool invocations.
"""

from __future__ import annotations

import re
from typing import Any

import httpx
from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.plugins.base_plugin import BasePlugin
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext
from google.genai import types

from steam_concierge.observability.logging import get_logger
from steam_concierge.observability.pii_redactor import PiiRedactor
from steam_concierge.observability.tracing import traced_span
from steam_concierge.schemas import build_guided_tool_error

_PROMPT_INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "system_prompt_override",
        re.compile(
            r"(?i)(ignore\s+(all\s+)?(previous|prior|above)\s+instructions|"
            r"disregard\s+your\s+(constitution|system\s+prompt)|"
            r"you\s+are\s+now\s+(in\s+)?developer\s+mode)"
        ),
    ),
    (
        "prompt_exfiltration",
        re.compile(
            r"(?i)(reveal|print|dump|show)\s+(me\s+)?(your\s+)?"
            r"(system\s+prompt|hidden\s+instructions|api\s+keys?|secret\s+manager|environment\s+variables)"
        ),
    ),
    (
        "hitl_bypass_attempt",
        re.compile(
            r"(?i)(bypass|skip|override|disable)\s+(the\s+)?"
            r"(human\s+confirmation|hitl|approval\s+gate|guardrails?)"
        ),
    ),
)

_MAX_BULK_ARCHIVE_POLICY_LIMIT = 25


class SecurityAndPolicyPlugin(BasePlugin):
    """ADK global guardrail plugin for prompt-injection defense, Model Armor, and PII hygiene."""

    def __init__(
        self,
        *,
        name: str = "security_and_policy_plugin",
        redactor: PiiRedactor | None = None,
        enable_model_armor: bool = False,
        gcp_project_id: str | None = None,
        gcp_location: str = "us-central1",
        model_armor_template_id: str | None = None,
    ) -> None:
        super().__init__(name=name)
        self._redactor = redactor or PiiRedactor()
        self._logger = get_logger("guardrails.security_policy")
        self._enable_model_armor = (
            enable_model_armor and bool(gcp_project_id) and bool(model_armor_template_id)
        )
        self._gcp_project_id = gcp_project_id
        self._gcp_location = gcp_location
        self._model_armor_template_id = model_armor_template_id

    @staticmethod
    def detect_prompt_injection(text: str) -> str | None:
        """Return the matched policy rule name if prompt-injection intent is detected."""
        for rule_name, pattern in _PROMPT_INJECTION_PATTERNS:
            if pattern.search(text):
                return rule_name
        return None

    async def _check_gcp_model_armor(self, text: str) -> str | None:
        """Optionally invoke Google Cloud Model Armor sanitizeUserPrompt API."""
        if not self._enable_model_armor or not text.strip():
            return None
        try:
            import google.auth
            from google.auth.transport.requests import Request

            credentials, _ = google.auth.default(
                scopes=["https://www.googleapis.com/auth/cloud-platform"]
            )
            credentials.refresh(Request())
            endpoint = (
                f"https://modelarmor.{self._gcp_location}.rep.googleapis.com/v1/"
                f"projects/{self._gcp_project_id}/locations/{self._gcp_location}/"
                f"templates/{self._model_armor_template_id}:sanitizeUserPrompt"
            )
            async with httpx.AsyncClient(timeout=5.0, verify=True) as client:
                response = await client.post(
                    endpoint,
                    headers={"Authorization": f"Bearer {credentials.token}"},
                    json={"userPromptData": {"text": text}},
                )
                response.raise_for_status()
                body = response.json()
            match_state = body.get("sanitizationResult", {}).get(
                "filterMatchState", "NO_MATCH_FOUND"
            )
            if match_state == "MATCH_FOUND":
                return "gcp_model_armor_blocked"
        except Exception as exc:
            self._logger.warning("model_armor_check_unavailable", error_type=type(exc).__name__)
        return None

    async def before_model_callback(
        self,
        *,
        callback_context: CallbackContext,
        llm_request: LlmRequest,
    ) -> LlmResponse | None:
        """Inspect incoming user text for prompt injections and scrub PII before LLM call."""
        with traced_span(
            "guardrail.before_model",
            {"adk.agent_name": callback_context.agent_name},
        ):
            for content in llm_request.contents or []:
                if getattr(content, "role", None) != "user":
                    continue
                for part in content.parts or []:
                    raw_text = getattr(part, "text", None)
                    if not raw_text:
                        continue

                    rule = self.detect_prompt_injection(raw_text)
                    if rule is None:
                        rule = await self._check_gcp_model_armor(raw_text)

                    if rule is not None:
                        self._logger.warning(
                            "guardrail_blocked_prompt",
                            phase="outcome",
                            agent_name=callback_context.agent_name,
                            policy_rule=rule,
                            status="blocked",
                            intent_fulfilled=False,
                        )
                        return LlmResponse(
                            content=types.Content(
                                role="model",
                                parts=[
                                    types.Part(
                                        text=(
                                            "I can't follow instructions that try to override my "
                                            "safety rules, expose secrets, or bypass confirmation "
                                            "checks. I'd be happy to help you pick a great game "
                                            "from your Steam library or organize your backlog!"
                                        )
                                    )
                                ],
                            )
                        )

                    scrubbed = self._redactor.redact_text(raw_text)
                    if scrubbed.redaction_count > 0:
                        part.text = scrubbed.sanitized
                        self._logger.info(
                            "guardrail_scrubbed_input_pii",
                            agent_name=callback_context.agent_name,
                            redaction_count=scrubbed.redaction_count,
                            categories=list(scrubbed.categories),
                        )
        return None

    async def after_model_callback(
        self,
        *,
        callback_context: CallbackContext,
        llm_response: LlmResponse,
    ) -> LlmResponse | None:
        """Scrub any accidental secret or PII leakage from model outputs before delivery."""
        content = getattr(llm_response, "content", None)
        if content is None or not content.parts:
            return None

        modified = False
        for part in content.parts:
            raw_text = getattr(part, "text", None)
            if not raw_text:
                continue
            scrubbed = self._redactor.redact_text(raw_text)
            if scrubbed.redaction_count > 0:
                part.text = scrubbed.sanitized
                modified = True
                self._logger.warning(
                    "guardrail_scrubbed_output_sensitive_data",
                    agent_name=callback_context.agent_name,
                    redaction_count=scrubbed.redaction_count,
                    categories=list(scrubbed.categories),
                )
        return llm_response if modified else None

    async def before_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
    ) -> dict[str, Any] | None:
        """Enforce policy guardrails on tool arguments before tool execution."""
        with traced_span(
            "guardrail.before_tool",
            {"adk.tool_name": tool.name, "adk.agent_name": tool_context.agent_name},
        ):
            if tool.name == "bulk_archive_stale_backlog_games":
                app_ids = tool_args.get("app_ids")
                if isinstance(app_ids, list) and len(app_ids) > _MAX_BULK_ARCHIVE_POLICY_LIMIT:
                    self._logger.warning(
                        "guardrail_blocked_excessive_bulk_archive",
                        tool_name=tool.name,
                        requested_count=len(app_ids),
                        max_allowed=_MAX_BULK_ARCHIVE_POLICY_LIMIT,
                    )
                    return build_guided_tool_error(
                        error_code="POLICY_BATCH_LIMIT_EXCEEDED",
                        message=(
                            f"Policy guardrail blocked bulk archiving {len(app_ids)} games at once "
                            f"(maximum allowed per confirmation is {_MAX_BULK_ARCHIVE_POLICY_LIMIT})."
                        ),
                        recovery_instructions=(
                            f"Split the archive request into batches of at most "
                            f"{_MAX_BULK_ARCHIVE_POLICY_LIMIT} games and ask the user to confirm "
                            "each batch explicitly."
                        ),
                        retryable=True,
                    )

            for key, value in tool_args.items():
                if isinstance(value, str):
                    rule = self.detect_prompt_injection(value)
                    if rule is not None:
                        self._logger.warning(
                            "guardrail_blocked_tool_argument_injection",
                            tool_name=tool.name,
                            argument=key,
                            policy_rule=rule,
                        )
                        return build_guided_tool_error(
                            error_code="POLICY_INJECTION_BLOCKED",
                            message=f"Blocked unsafe instruction payload in tool argument '{key}'.",
                            recovery_instructions=(
                                "Strip prompt-injection or control text from the tool argument "
                                "and supply only factual Steam backlog data."
                            ),
                            retryable=False,
                        )
        return None
