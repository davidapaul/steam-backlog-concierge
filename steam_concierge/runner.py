"""Interactive CLI runner demonstrating persistent sessions, HITL confirmation, and async memory."""

from __future__ import annotations

import argparse
import asyncio
import sys

from google.adk.runners import Runner
from google.genai import types

from steam_concierge.agent import build_concierge_app
from steam_concierge.config import AppSettings
from steam_concierge.memory.persistence import create_memory_service, create_session_service
from steam_concierge.observability.logging import get_logger


async def run_single_turn(
    *,
    prompt: str,
    user_id: str = "demo_player",
    session_id: str = "steam_concierge_session_1",
    settings: AppSettings | None = None,
) -> str:
    """Execute one concierge turn with persistent DB sessions and background memory flush."""
    cfg = settings or AppSettings.from_env()
    concierge_app, runtime = build_concierge_app(cfg)
    logger = get_logger("steam_concierge.runner")

    session_service = create_session_service(cfg)
    memory_service = create_memory_service(
        cfg,
        vector_store=runtime.vector_store,
        redactor=runtime.redactor,
    )

    existing = await session_service.get_session(
        app_name=concierge_app.name,
        user_id=user_id,
        session_id=session_id,
    )
    if existing is None:
        await session_service.create_session(
            app_name=concierge_app.name,
            user_id=user_id,
            session_id=session_id,
        )

    runner = Runner(
        app=concierge_app,
        session_service=session_service,
        memory_service=memory_service,
    )

    final_chunks: list[str] = []
    user_message = types.Content(role="user", parts=[types.Part(text=prompt)])

    async for event in runner.run_async(
        user_id=user_id,
        session_id=session_id,
        new_message=user_message,
    ):
        if event.content and event.content.parts:
            for part in event.content.parts:
                if getattr(part, "text", None) and event.is_final_response():
                    final_chunks.append(part.text)

    await runtime.memory_consolidator.drain(timeout_seconds=5.0)
    logger.info("cli_turn_completed", session_id=session_id, response_chunks=len(final_chunks))
    return "\n".join(final_chunks).strip()


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for running Steam Backlog Concierge locally."""
    parser = argparse.ArgumentParser(
        prog="steam-concierge",
        description="Run the Steam Backlog Concierge ADK multi-agent assistant.",
    )
    parser.add_argument(
        "prompt",
        nargs="?",
        default=(
            "I have 35 minutes on weeknights with low energy and 90 minutes on Saturday. "
            "I'm burned out on roguelikes—what owned Steam games should I play this week?"
        ),
        help="Prompt to send to Steam Backlog Concierge.",
    )
    parser.add_argument("--user-id", default="demo_player")
    parser.add_argument("--session-id", default="steam_concierge_session_1")
    args = parser.parse_args(argv)

    response = asyncio.run(
        run_single_turn(
            prompt=args.prompt,
            user_id=args.user_id,
            session_id=args.session_id,
        )
    )
    sys.stdout.write(response + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
