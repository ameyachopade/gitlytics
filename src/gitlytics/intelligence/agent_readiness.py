# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Deterministic AI-agent readiness audit for repository instruction and hygiene files."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Optional

from .risk_gate import parse_repo_config

MAX_CONCISE_LINES = 150


def _normalize_path(path: str) -> str:
    cleaned = (path or "").replace("\\", "/").strip()
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.lstrip("/")


def _count_lines(text: str) -> int:
    if not text or not text.strip():
        return 0
    return len(text.splitlines())


def _find_first(
    normalized: Mapping[str, tuple[str, str]],
    candidates: tuple[str, ...],
) -> tuple[str, str] | None:
    """Return `(original_norm_path, content)` for the first non-empty matching candidate."""
    for cand in candidates:
        entry = normalized.get(cand.casefold())
        if entry is not None and entry[1].strip():
            return entry
    return None


def _grade_and_label(score: int) -> tuple[str, str]:
    if score >= 80:
        return "A", "Agent-Ready"
    if score >= 65:
        return "B", "Mostly Ready"
    if score >= 45:
        return "C", "Needs Setup"
    return "D", "Not Ready"


def evaluate_agent_readiness(
    repo_files: Mapping[str, str],
    *,
    cycle_count: int = 0,
    flake_rate_pct: Optional[float] = None,
) -> dict[str, Any]:
    """Grade repository readiness for AI coding agents on a deterministic 0-100 scale.

    Evaluates:
    - `AGENTS.md`
    - `.github/copilot-instructions.md`
    - `.github/instructions/*.instructions.md`
    - `CLAUDE.md` (or `.claude/CLAUDE.md`)
    - `.github/workflows/copilot-setup-steps.yml` (or `.yaml`)
    - `.gitlytics.yml` (or `.gitlytics.yaml`)
    - `llms.txt` (or `docs/llms.txt` / `public/llms.txt`)
    - `<150`-line conciseness across present agent instruction files
    - Import cycle hygiene (`cycle_count`)
    - CI flakiness (`flake_rate_pct`, optional)
    """
    normalized: dict[str, tuple[str, str]] = {}
    for raw_path in sorted(repo_files.keys(), key=lambda p: _normalize_path(str(p)).casefold()):
        norm = _normalize_path(str(raw_path))
        if not norm:
            continue
        content = str(repo_files[raw_path] or "")
        key = norm.casefold()
        if key not in normalized or (not normalized[key][1].strip() and content.strip()):
            normalized[key] = (norm, content)

    agents_entry = _find_first(normalized, ("AGENTS.md",))
    copilot_entry = _find_first(normalized, (".github/copilot-instructions.md",))
    claude_entry = _find_first(normalized, ("CLAUDE.md", ".claude/CLAUDE.md"))
    setup_entry = _find_first(
        normalized,
        (
            ".github/workflows/copilot-setup-steps.yml",
            ".github/workflows/copilot-setup-steps.yaml",
        ),
    )
    policy_entry = _find_first(normalized, (".gitlytics.yml", ".gitlytics.yaml"))
    llms_entry = _find_first(normalized, ("llms.txt", "docs/llms.txt", "public/llms.txt"))

    scoped_entries: list[tuple[str, str]] = []
    for key, (norm_path, content) in sorted(normalized.items()):
        if (
            key.startswith(".github/instructions/")
            and key.endswith(".instructions.md")
            and content.strip()
        ):
            scoped_entries.append((norm_path, content))

    checklist: list[dict[str, Any]] = []

    def add_check(
        *,
        check_id: str,
        label: str,
        status: str,
        points: int,
        max_points: int,
        proof: str,
        files: list[str],
        fix_prompt: str | None,
    ) -> None:
        checklist.append(
            {
                "id": check_id,
                "label": label,
                "status": status,
                "points": points,
                "max_points": max_points,
                "proof": proof,
                "files": files,
                "fix_prompt": fix_prompt,
            }
        )

    # 1. AGENTS.md (20 pts)
    if agents_entry is not None:
        path, text = agents_entry
        lines = _count_lines(text)
        add_check(
            check_id="agents_md",
            label="AGENTS.md root instructions",
            status="pass",
            points=20,
            max_points=20,
            proof=f"Found {path} ({lines} lines).",
            files=[path],
            fix_prompt=None,
        )
    else:
        add_check(
            check_id="agents_md",
            label="AGENTS.md root instructions",
            status="fail",
            points=0,
            max_points=20,
            proof="Missing AGENTS.md at repository root.",
            files=[],
            fix_prompt=(
                "Create a concise AGENTS.md (<150 lines) at the repository root covering "
                "build/test commands, directory layout, coding conventions, and safety invariants."
            ),
        )

    # 2. .github/copilot-instructions.md (15 pts)
    if copilot_entry is not None:
        path, text = copilot_entry
        lines = _count_lines(text)
        add_check(
            check_id="copilot_instructions",
            label="Copilot repository instructions",
            status="pass",
            points=15,
            max_points=15,
            proof=f"Found {path} ({lines} lines).",
            files=[path],
            fix_prompt=None,
        )
    else:
        add_check(
            check_id="copilot_instructions",
            label="Copilot repository instructions",
            status="fail",
            points=0,
            max_points=15,
            proof="Missing .github/copilot-instructions.md.",
            files=[],
            fix_prompt=(
                "Create .github/copilot-instructions.md (<150 lines) summarizing repository "
                "architecture, test commands, and review standards for GitHub Copilot."
            ),
        )

    # 3. .github/instructions/*.instructions.md (10 pts)
    if scoped_entries:
        scoped_paths = [p for p, _ in scoped_entries]
        preview = ", ".join(scoped_paths[:3])
        extra = f" (+{len(scoped_paths) - 3} more)" if len(scoped_paths) > 3 else ""
        add_check(
            check_id="scoped_instructions",
            label="Path-scoped agent instructions",
            status="pass",
            points=10,
            max_points=10,
            proof=f"Found {len(scoped_paths)} scoped file(s): {preview}{extra}.",
            files=scoped_paths,
            fix_prompt=None,
        )
    else:
        add_check(
            check_id="scoped_instructions",
            label="Path-scoped agent instructions",
            status="fail",
            points=0,
            max_points=10,
            proof="No .github/instructions/*.instructions.md files found.",
            files=[],
            fix_prompt=(
                "Add path-scoped .github/instructions/<area>.instructions.md files with "
                "applyTo frontmatter for high-risk subsystems (API routes, migrations, UI)."
            ),
        )

    # 4. CLAUDE.md (10 pts)
    if claude_entry is not None:
        path, text = claude_entry
        lines = _count_lines(text)
        add_check(
            check_id="claude_md",
            label="CLAUDE.md agent guide",
            status="pass",
            points=10,
            max_points=10,
            proof=f"Found {path} ({lines} lines).",
            files=[path],
            fix_prompt=None,
        )
    else:
        add_check(
            check_id="claude_md",
            label="CLAUDE.md agent guide",
            status="fail",
            points=0,
            max_points=10,
            proof="Missing CLAUDE.md.",
            files=[],
            fix_prompt=(
                "Add a concise CLAUDE.md (<150 lines) or pointer to AGENTS.md with exact "
                "verification commands and repository constraints."
            ),
        )

    # 5. .github/workflows/copilot-setup-steps.yml (10 pts)
    if setup_entry is not None:
        path, text = setup_entry
        lines = _count_lines(text)
        add_check(
            check_id="copilot_setup_steps",
            label="Copilot coding-agent setup workflow",
            status="pass",
            points=10,
            max_points=10,
            proof=f"Found {path} ({lines} lines).",
            files=[path],
            fix_prompt=None,
        )
    else:
        add_check(
            check_id="copilot_setup_steps",
            label="Copilot coding-agent setup workflow",
            status="fail",
            points=0,
            max_points=10,
            proof="Missing .github/workflows/copilot-setup-steps.yml.",
            files=[],
            fix_prompt=(
                "Create .github/workflows/copilot-setup-steps.yml with a `copilot-setup-steps` "
                "job that installs language runtimes and project dependencies offline."
            ),
        )

    # 6. .gitlytics.yml (10 pts)
    if policy_entry is not None:
        path, text = policy_entry
        parsed_cfg = parse_repo_config(text)
        rule_count = len(parsed_cfg["repo_rules"])
        forbid_count = len(parsed_cfg["forbidden_imports"])
        deny_cycles = bool(parsed_cfg["deny_new_cycles"])
        add_check(
            check_id="gitlytics_policy",
            label="Gitlytics guardrail policy (.gitlytics.yml)",
            status="pass",
            points=10,
            max_points=10,
            proof=(
                f"Found {path} ({rule_count} rule(s), deny_new_cycles="
                f"{str(deny_cycles).lower()}, {forbid_count} forbidden import(s))."
            ),
            files=[path],
            fix_prompt=None,
        )
    else:
        add_check(
            check_id="gitlytics_policy",
            label="Gitlytics guardrail policy (.gitlytics.yml)",
            status="fail",
            points=0,
            max_points=10,
            proof="Missing .gitlytics.yml.",
            files=[],
            fix_prompt=(
                "Create .gitlytics.yml declaring `deny_new_cycles: true`, any architectural "
                "`forbidden_imports`, and path-scoped `rules` for sensitive code paths."
            ),
        )

    # 7. llms.txt (5 pts)
    if llms_entry is not None:
        path, text = llms_entry
        lines = _count_lines(text)
        add_check(
            check_id="llms_txt",
            label="llms.txt machine-readable index",
            status="pass",
            points=5,
            max_points=5,
            proof=f"Found {path} ({lines} lines).",
            files=[path],
            fix_prompt=None,
        )
    else:
        add_check(
            check_id="llms_txt",
            label="llms.txt machine-readable index",
            status="fail",
            points=0,
            max_points=5,
            proof="Missing llms.txt.",
            files=[],
            fix_prompt=(
                "Add llms.txt summarizing primary docs, entrypoints, and API references "
                "so AI agents can locate authoritative files without guessing."
            ),
        )

    # 8. Instruction file conciseness (<150 lines) (10 pts)
    instruction_entries: list[tuple[str, str]] = []
    for maybe in (agents_entry, copilot_entry, claude_entry):
        if maybe is not None:
            instruction_entries.append(maybe)
    instruction_entries.extend(scoped_entries)

    instruction_files: list[dict[str, Any]] = []
    bloated_files: list[tuple[str, int]] = []
    for path, text in instruction_entries:
        line_count = _count_lines(text)
        is_concise = line_count < MAX_CONCISE_LINES
        instruction_files.append(
            {
                "path": path,
                "lines": line_count,
                "concise": is_concise,
            }
        )
        if not is_concise:
            bloated_files.append((path, line_count))

    if not instruction_files:
        add_check(
            check_id="instruction_conciseness",
            label="Instruction conciseness (<150 lines)",
            status="fail",
            points=0,
            max_points=10,
            proof="No agent instruction files present to verify <150-line conciseness.",
            files=[],
            fix_prompt=(
                "Keep AGENTS.md, CLAUDE.md, and Copilot instruction files concise (<150 lines "
                "each) so agents retain full rules inside small prompt budgets."
            ),
        )
    elif not bloated_files:
        max_len = max(item["lines"] for item in instruction_files)
        add_check(
            check_id="instruction_conciseness",
            label="Instruction conciseness (<150 lines)",
            status="pass",
            points=10,
            max_points=10,
            proof=(
                f"All {len(instruction_files)} instruction file(s) stay under "
                f"{MAX_CONCISE_LINES} lines (max {max_len} lines)."
            ),
            files=[item["path"] for item in instruction_files],
            fix_prompt=None,
        )
    else:
        concise_count = len(instruction_files) - len(bloated_files)
        points = round(10 * concise_count / len(instruction_files))
        status = "fail" if concise_count == 0 else "warn"
        over_desc = ", ".join(f"{p} ({n} lines)" for p, n in bloated_files[:5])
        add_check(
            check_id="instruction_conciseness",
            label="Instruction conciseness (<150 lines)",
            status=status,
            points=points,
            max_points=10,
            proof=(
                f"{len(bloated_files)} of {len(instruction_files)} instruction file(s) exceed "
                f"the <{MAX_CONCISE_LINES}-line limit: {over_desc}."
            ),
            files=[p for p, _ in bloated_files],
            fix_prompt=(
                f"Trim {over_desc} to under {MAX_CONCISE_LINES} lines each by moving deep "
                "reference details into linked docs and keeping only high-signal rules."
            ),
        )

    # 9. Import cycle hygiene (5 pts)
    safe_cycles = max(0, int(cycle_count))
    if safe_cycles == 0:
        add_check(
            check_id="cycle_hygiene",
            label="Import cycle hygiene",
            status="pass",
            points=5,
            max_points=5,
            proof="0 import cycles detected.",
            files=[],
            fix_prompt=None,
        )
    elif safe_cycles <= 2:
        add_check(
            check_id="cycle_hygiene",
            label="Import cycle hygiene",
            status="warn",
            points=2,
            max_points=5,
            proof=f"{safe_cycles} import cycle(s) detected.",
            files=[],
            fix_prompt=(
                f"Break the {safe_cycles} circular import cycle(s) by extracting shared types "
                "or interfaces into a leaf module and enabling `deny_new_cycles: true` in .gitlytics.yml."
            ),
        )
    else:
        add_check(
            check_id="cycle_hygiene",
            label="Import cycle hygiene",
            status="fail",
            points=0,
            max_points=5,
            proof=f"{safe_cycles} import cycles detected.",
            files=[],
            fix_prompt=(
                f"Eliminate the {safe_cycles} circular import cycles so AI agents can edit "
                "modules safely without hidden cascading blast radius, and enforce `deny_new_cycles: true`."
            ),
        )

    # 10. CI flakiness rate (5 pts when observed)
    safe_flake: float | None = None
    if flake_rate_pct is None:
        add_check(
            check_id="ci_reliability",
            label="CI flake rate hygiene",
            status="unavailable",
            points=0,
            max_points=5,
            proof="CI flake rate not observed.",
            files=[],
            fix_prompt=None,
        )
    else:
        safe_flake = max(0.0, min(100.0, round(float(flake_rate_pct), 2)))
        if safe_flake <= 2.0:
            add_check(
                check_id="ci_reliability",
                label="CI flake rate hygiene",
                status="pass",
                points=5,
                max_points=5,
                proof=f"CI flake rate is {safe_flake:.1f}% (within <= 2.0% target).",
                files=[],
                fix_prompt=None,
            )
        elif safe_flake <= 10.0:
            add_check(
                check_id="ci_reliability",
                label="CI flake rate hygiene",
                status="warn",
                points=2,
                max_points=5,
                proof=f"CI flake rate is {safe_flake:.1f}% (above 2.0% target).",
                files=[],
                fix_prompt=(
                    f"Stabilize flaky CI tests (current flake rate {safe_flake:.1f}%) by removing "
                    "non-deterministic sleeps, shared state, and network dependencies so agent retries stay reliable."
                ),
            )
        else:
            add_check(
                check_id="ci_reliability",
                label="CI flake rate hygiene",
                status="fail",
                points=0,
                max_points=5,
                proof=f"CI flake rate is {safe_flake:.1f}% (exceeds 10.0% critical threshold).",
                files=[],
                fix_prompt=(
                    f"Quarantine and fix the highest-flake CI tests (current flake rate {safe_flake:.1f}%) "
                    "so automated verification signals are trustworthy for AI coding agents."
                ),
            )

    observed_checks = [c for c in checklist if c["status"] != "unavailable"]
    earned_points = sum(c["points"] for c in observed_checks)
    observed_max = sum(c["max_points"] for c in observed_checks)
    passed_checks = sum(1 for c in observed_checks if c["status"] == "pass")
    score = max(0, min(100, round((earned_points / observed_max) * 100))) if observed_max > 0 else 0
    grade, label = _grade_and_label(score)

    fix_prompts = [
        {
            "id": c["id"],
            "title": c["label"],
            "prompt": c["fix_prompt"],
        }
        for c in checklist
        if c["fix_prompt"]
    ]

    return {
        "score": score,
        "grade": grade,
        "label": label,
        "passed_checks": passed_checks,
        "total_checks": len(observed_checks),
        "earned_points": earned_points,
        "max_points": observed_max,
        "cycle_count": safe_cycles,
        "flake_rate_pct": safe_flake,
        "instruction_files": instruction_files,
        "checklist": checklist,
        "fix_prompts": fix_prompts,
    }


__all__ = [
    "MAX_CONCISE_LINES",
    "evaluate_agent_readiness",
]
