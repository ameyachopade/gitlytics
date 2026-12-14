# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Unit tests for deterministic AI-agent readiness scoring and checklist proofs."""

from __future__ import annotations

from gitlytics.intelligence.agent_readiness import MAX_CONCISE_LINES, evaluate_agent_readiness


def _full_repo_files() -> dict[str, str]:
    return {
        "AGENTS.md": "# Agents\nRun pytest before committing.\n",
        ".github/copilot-instructions.md": "# Copilot\nKeep edits focused.\n",
        ".github/instructions/api.instructions.md": "---\napplyTo: 'app/**'\n---\nValidate inputs.\n",
        "CLAUDE.md": "# Claude\nFollow AGENTS.md.\n",
        ".github/workflows/copilot-setup-steps.yml": "name: Copilot Setup\njobs:\n  copilot-setup-steps:\n    runs-on: ubuntu-latest\n",
        ".gitlytics.yml": "deny_new_cycles: true\nrules:\n  - id: auth\n    pattern: auth/**\n    severity: high\n",
        "llms.txt": "# Project\n- docs/architecture.md\n",
    }


def _check_map(result: dict) -> dict[str, dict]:
    return {item["id"]: item for item in result["checklist"]}


def test_full_agent_ready_repo_scores_100_with_and_without_ci_flake_data():
    files = _full_repo_files()

    with_ci = evaluate_agent_readiness(files, cycle_count=0, flake_rate_pct=1.5)
    assert with_ci["score"] == 100
    assert with_ci["grade"] == "A"
    assert with_ci["label"] == "Agent-Ready"
    assert with_ci["passed_checks"] == 10
    assert with_ci["total_checks"] == 10
    assert with_ci["fix_prompts"] == []
    checks = _check_map(with_ci)
    assert checks["ci_reliability"]["status"] == "pass"
    assert "deny_new_cycles=true" in checks["gitlytics_policy"]["proof"]
    assert all(c["proof"] for c in with_ci["checklist"])

    without_ci = evaluate_agent_readiness(files, cycle_count=0, flake_rate_pct=None)
    assert without_ci["score"] == 100
    assert without_ci["total_checks"] == 9
    assert _check_map(without_ci)["ci_reliability"]["status"] == "unavailable"
    assert without_ci["fix_prompts"] == []


def test_empty_repo_emits_low_score_and_actionable_fix_prompts():
    result = evaluate_agent_readiness({}, cycle_count=3, flake_rate_pct=14.0)
    assert result["score"] == 0
    assert result["grade"] == "D"
    assert result["label"] == "Not Ready"
    assert result["passed_checks"] == 0
    checks = _check_map(result)
    assert checks["agents_md"]["status"] == "fail"
    assert checks["instruction_conciseness"]["status"] == "fail"
    assert checks["cycle_hygiene"]["status"] == "fail"
    assert checks["ci_reliability"]["status"] == "fail"
    prompt_ids = {p["id"] for p in result["fix_prompts"]}
    assert {
        "agents_md",
        "copilot_instructions",
        "scoped_instructions",
        "claude_md",
        "copilot_setup_steps",
        "gitlytics_policy",
        "llms_txt",
        "instruction_conciseness",
        "cycle_hygiene",
        "ci_reliability",
    } <= prompt_ids


def test_instruction_conciseness_enforces_strict_under_150_line_limit():
    files = _full_repo_files()
    files["AGENTS.md"] = "\n".join(f"rule {i}" for i in range(MAX_CONCISE_LINES - 1))
    at_149 = evaluate_agent_readiness(files)
    assert _check_map(at_149)["instruction_conciseness"]["status"] == "pass"
    assert at_149["score"] == 100

    # Exactly 150 lines violates `<150` and yields a warning when other instruction files stay concise.
    files["AGENTS.md"] = "\n".join(f"rule {i}" for i in range(MAX_CONCISE_LINES))
    at_150 = evaluate_agent_readiness(files)
    concise_check = _check_map(at_150)["instruction_conciseness"]
    assert concise_check["status"] == "warn"
    assert concise_check["files"] == ["AGENTS.md"]
    assert "150 lines" in concise_check["proof"]
    assert concise_check["fix_prompt"] and "AGENTS.md" in concise_check["fix_prompt"]
    assert at_150["score"] < 100

    # If the only instruction file is bloated, conciseness fails with 0 points.
    only_bloated = evaluate_agent_readiness(
        {"AGENTS.md": "\n".join(f"line {i}" for i in range(200))}
    )
    assert _check_map(only_bloated)["instruction_conciseness"]["status"] == "fail"
    assert _check_map(only_bloated)["instruction_conciseness"]["points"] == 0


def test_cycle_hygiene_and_flake_rate_tier_thresholds():
    files = _full_repo_files()

    warn_run = evaluate_agent_readiness(files, cycle_count=2, flake_rate_pct=6.5)
    warn_checks = _check_map(warn_run)
    assert warn_checks["cycle_hygiene"]["status"] == "warn"
    assert warn_checks["ci_reliability"]["status"] == "warn"
    assert {p["id"] for p in warn_run["fix_prompts"]} == {"cycle_hygiene", "ci_reliability"}

    fail_run = evaluate_agent_readiness(files, cycle_count=4, flake_rate_pct=15.0)
    fail_checks = _check_map(fail_run)
    assert fail_checks["cycle_hygiene"]["status"] == "fail"
    assert fail_checks["ci_reliability"]["status"] == "fail"
    assert fail_run["score"] < warn_run["score"] < 100


def test_path_normalization_whitespace_filtering_and_order_independence():
    variant_a = {
        "./AGENTS.md": "   \n\t\n",
        r".github\copilot-instructions.md": "Use strict types.\n",
        ".claude/CLAUDE.md": "Read copilot instructions.\n",
        ".github/workflows/copilot-setup-steps.yaml": "jobs: {}\n",
        ".gitlytics.yaml": "deny_new_cycles: false\n",
        "docs/llms.txt": "# Docs\n",
    }
    variant_b = dict(reversed(list(variant_a.items())))

    res_a = evaluate_agent_readiness(variant_a)
    res_b = evaluate_agent_readiness(variant_b)
    assert res_a == res_b

    checks = _check_map(res_a)
    # Whitespace-only AGENTS.md must not pass.
    assert checks["agents_md"]["status"] == "fail"
    assert checks["copilot_instructions"]["status"] == "pass"
    assert checks["claude_md"]["status"] == "pass"
    assert checks["copilot_setup_steps"]["status"] == "pass"
    assert checks["gitlytics_policy"]["status"] == "pass"
    assert checks["llms_txt"]["status"] == "pass"
