"""Automated evaluation runner supporting offline golden contract checks and live ADK evals.

Usage:
    python evals/run_evals.py --mode offline
    python evals/run_evals.py --mode live
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

from google.adk.evaluation.agent_evaluator import AgentEvaluator
from google.adk.evaluation.eval_config import EvalConfig
from google.adk.evaluation.eval_set import EvalSet

from steam_concierge.tools import export_tool_json_schemas

EVALS_DIR = Path(__file__).resolve().parent
EVALSET_PATH = EVALS_DIR / "steam_concierge.evalset.json"
CONFIG_PATH = EVALS_DIR / "test_config.json"


def run_offline_golden_validation() -> dict[str, int]:
    """Validate golden ADK evalset, eval config, and tool trajectory contracts offline."""
    eval_set = EvalSet.model_validate(json.loads(EVALSET_PATH.read_text(encoding="utf-8")))
    eval_config = EvalConfig.model_validate(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
    known_tools = set(export_tool_json_schemas().keys())

    assert len(eval_set.eval_cases) >= 5, "Golden evalset must contain at least 5 regression cases."
    assert "tool_trajectory_avg_score" in eval_config.criteria

    verified_tool_calls = 0
    for case in eval_set.eval_cases:
        assert case.conversation, f"Eval case {case.eval_id} has empty conversation."
        for turn in case.conversation:
            assert turn.user_content is not None
            assert turn.final_response is not None
            intermediate = turn.intermediate_data
            if intermediate and intermediate.tool_uses:
                for tool_use in intermediate.tool_uses:
                    assert tool_use.name in known_tools, (
                        f"Golden eval case {case.eval_id} references unknown tool '{tool_use.name}'."
                    )
                    verified_tool_calls += 1

    return {
        "eval_cases": len(eval_set.eval_cases),
        "verified_tool_calls": verified_tool_calls,
    }


async def run_live_adk_evaluation() -> None:
    """Execute ADK's ``AgentEvaluator.evaluate`` against live Gemini endpoints."""
    has_creds = bool(os.getenv("GOOGLE_API_KEY")) or (
        os.getenv("GOOGLE_GENAI_USE_VERTEXAI", "").lower() == "true"
        and bool(os.getenv("GOOGLE_CLOUD_PROJECT"))
    )
    if not has_creds:
        raise RuntimeError(
            "Live ADK evaluation requires GOOGLE_API_KEY or "
            "GOOGLE_GENAI_USE_VERTEXAI=TRUE + GOOGLE_CLOUD_PROJECT."
        )

    await AgentEvaluator.evaluate(
        agent_module="steam_concierge",
        eval_dataset_file_path_or_dir=str(EVALSET_PATH),
        num_runs=1,
        print_detailed_results=True,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Steam Backlog Concierge evaluation suite.")
    parser.add_argument(
        "--mode",
        choices=["offline", "live"],
        default="offline",
        help="offline validates golden contracts without paid API keys; live runs ADK AgentEvaluator.",
    )
    args = parser.parse_args(argv)

    summary = run_offline_golden_validation()
    sys.stdout.write(
        f"Offline golden evaluation contract passed: "
        f"{summary['eval_cases']} cases, {summary['verified_tool_calls']} verified tool trajectories.\n"
    )
    if args.mode == "live":
        asyncio.run(run_live_adk_evaluation())
        sys.stdout.write("Live ADK AgentEvaluator suite passed.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
