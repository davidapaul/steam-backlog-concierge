"""Tests for Category 5: Golden ADK Evaluation Suite validation."""

from __future__ import annotations

from evals.run_evals import run_offline_golden_validation


def test_golden_adk_evalset_and_config_contracts() -> None:
    """Golden ADK EvalSet and EvalConfig must validate cleanly and match registered tools."""
    summary = run_offline_golden_validation()
    assert summary["eval_cases"] >= 5
    assert summary["verified_tool_calls"] >= 8
