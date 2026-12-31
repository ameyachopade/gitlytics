# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Unit and CLI tests for offline SemVer suggestions and release note templates."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from gitlytics.intelligence.release_notes import build_release_notes, suggest_version
from gitlytics.mcp.intelligence_tools import local_release_check

ROOT = Path(__file__).resolve().parents[1]


def _git(cwd: Path, *args: str, data: str | None = None) -> str:
    return (
        subprocess.run(
            ["git", "-C", str(cwd), *args],
            check=True,
            input=data.encode("utf-8") if data is not None else None,
            capture_output=True,
        )
        .stdout.decode("utf-8")
        .strip()
    )


def _commit(cwd: Path, message: str, parent: str | None = None) -> str:
    _git(cwd, "add", "-A")
    tree = _git(cwd, "write-tree")
    parents = f"parent {parent}\n" if parent else ""
    who = "Maintainer <dev@example.org> 1700000000 +0000\n"
    raw = f"tree {tree}\n{parents}author {who}committer {who}\n{message}\n"
    sha = _git(cwd, "hash-object", "-w", "-t", "commit", "--stdin", data=raw)
    _git(cwd, "update-ref", "HEAD", sha)
    return sha


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            "-I",
            "-S",
            "-c",
            f"import sys; sys.path.insert(0, {str(ROOT / 'src')!r}); from gitlytics.cli import main; main()",
            *args,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def test_suggest_version_semver_major_minor_patch_and_no_bump():
    major = suggest_version(
        "1.4.2",
        [{"file": "src/api.py", "name": "old_fn", "change_type": "removed"}],
    )
    assert major["version"] == "2.0.0"
    assert major["bump"] == "major"
    assert major["ambiguous"] is False

    minor = suggest_version("1.4.2", [{"subject": "feat: add release comparison"}])
    assert minor["version"] == "1.5.0"
    assert minor["bump"] == "minor"

    patch = suggest_version("1.4.2", [{"subject": "fix: handle empty tag list"}])
    assert patch["version"] == "1.4.3"
    assert patch["bump"] == "patch"

    none_bump = suggest_version("1.4.2", [{"subject": "docs: update usage examples"}])
    assert none_bump["version"] == "1.4.2"
    assert none_bump["bump"] == "none"

    breaking_commit = suggest_version("1.4.2", [{"subject": "feat!: rename config key"}])
    assert breaking_commit["version"] == "2.0.0"
    assert breaking_commit["bump"] == "major"


def test_suggest_version_zero_x_policy_prerelease_channels_and_overrides():
    zero_break = suggest_version(
        "0.15.0",
        [{"file": "src/api.py", "name": "old_fn", "change_type": "removed"}],
    )
    assert zero_break["version"] == "0.16.0"
    assert zero_break["bump"] == "minor"
    assert "0.x" in zero_break["reason"]

    zero_fix = suggest_version("0.15.0", [{"subject": "fix: stabilize parser"}])
    assert zero_fix["version"] == "0.15.1"
    assert zero_fix["bump"] == "patch"

    rc = suggest_version(
        "1.4.2",
        [{"subject": "feat: add template engine"}],
        channel="rc",
    )
    assert rc["version"] == "1.5.0-rc.1"

    beta_next = suggest_version(
        "1.5.0-beta.1",
        [{"subject": "fix: tweak beta output"}],
        channel="beta",
    )
    assert beta_next["version"] == "1.5.0-beta.2"

    alpha = suggest_version(
        "1.4.2",
        [{"subject": "feat: preview workflow"}],
        channel="alpha",
    )
    assert alpha["version"] == "1.5.0-alpha.1"

    overridden = suggest_version(
        "1.4.2",
        [{"subject": "fix: small tweak"}],
        component="core",
        component_overrides={"core": "minor"},
    )
    assert overridden["version"] == "1.5.0"
    assert overridden["bump"] == "minor"


def test_suggest_version_ambiguous_or_missing_returns_none():
    for raw in ("", "latest", "1.x", "TBD", "1.2"):
        result = suggest_version(raw, [{"subject": "feat: add option"}])
        assert result["version"] is None
        assert result["ambiguous"] is True
        assert result["reason"]


def test_build_release_notes_supports_all_six_templates():
    changes = [
        {
            "file": "src/client.py",
            "name": "legacy_sync",
            "kind": "function",
            "change_type": "removed",
            "message": "Public function `legacy_sync` was removed from `src/client.py`.",
        },
        {"sha": "abc1234", "subject": "feat: add immutable tag comparison"},
        {"sha": "def5678", "subject": "fix(auth): enforce strict token parsing"},
        {"sha": "999aaaa", "subject": "chore: bump internal lint rules"},
    ]

    templates = ("developer", "end_user", "github", "security", "engineering", "migration")
    rendered_map = {}
    for tmpl in templates:
        rendered = build_release_notes(changes, template=tmpl)
        assert rendered.strip()
        assert "\u2014" not in rendered
        assert "\u2013" not in rendered
        rendered_map[tmpl] = rendered

    assert "legacy_sync" in rendered_map["developer"]
    assert "abc1234" in rendered_map["developer"]
    assert "abc1234" not in rendered_map["end_user"]
    assert "bump internal lint rules" not in rendered_map["end_user"]
    assert "Migration" in rendered_map["migration"]
    assert "Security" in rendered_map["security"]
    assert "Engineering" in rendered_map["engineering"]
    assert "Breaking Changes" in rendered_map["github"]

    with pytest.raises(ValueError):
        build_release_notes(changes, template="unknown_template")


def test_build_release_notes_redacts_secrets_and_filters_exclusions():
    changes = [
        {
            "sha": "1111111",
            "subject": "fix: drop secret=secret-value and token=ghp_1234567890abcdef",
            "secret": "secret-value",
            "password": "secret-value",
        },
        {
            "sha": "2222222",
            "subject": "fix: rotate sk-1234567890abcdef1234 and AKIAIOSFODNN7EXAMPLE",
        },
        {
            "sha": "3333333",
            "subject": "chore: internal metadata entry",
            "internal": True,
        },
        {
            "sha": "4444444",
            "subject": "feat: exclude-me diagnostic flag",
        },
        {
            "sha": "5555555",
            "subject": "feat: public release summary",
        },
    ]

    rendered = build_release_notes(
        changes,
        template="github",
        exclusions=["exclude-me"],
    )
    assert "secret-value" not in rendered
    assert "ghp_1234567890abcdef" not in rendered
    assert "sk-1234567890abcdef1234" not in rendered
    assert "AKIAIOSFODNN7EXAMPLE" not in rendered
    assert "[REDACTED]" in rendered
    assert "internal metadata entry" not in rendered
    assert "exclude-me" not in rendered
    assert "public release summary" in rendered


def test_build_release_notes_unsupported_language_emits_coverage_caveat():
    rendered = build_release_notes(
        [
            {"sha": "aaa1111", "subject": "feat: update backend handler", "file": "main.go"},
        ],
        template="github",
        coverage={
            "status": "partial",
            "reasons": ["unsupported_language"],
            "unsupported_languages": ["go"],
        },
    )
    assert "Coverage Caveat" in rendered
    assert "go" in rendered.lower()
    assert "no breaking changes" not in rendered.lower()


def test_cli_suggest_version_changelog_and_mcp_integration(tmp_path):
    _git(tmp_path, "init", "--template=")
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text('[project]\nname = "demo"\nversion = "1.4.2"\n', encoding="utf-8")
    (tmp_path / "api.py").write_text(
        "def old_api() -> None:\n    pass\n",
        encoding="utf-8",
    )
    c1 = _commit(tmp_path, "feat: v1.4.2")
    _git(tmp_path, "tag", "v1.4.2", c1)

    (tmp_path / "api.py").write_text(
        "def new_api() -> str:\n    return 'ok'\n",
        encoding="utf-8",
    )
    _commit(tmp_path, "feat: replace old_api with new_api", parent=c1)

    proc_json = _run_cli(
        "release-check",
        "--base",
        "v1.4.2",
        "--head",
        "HEAD",
        "--suggest-version",
        "--current-version",
        "1.4.2",
        "--changelog",
        "json",
        "--template",
        "migration",
        "--path",
        str(tmp_path),
    )
    assert proc_json.returncode == 0, proc_json.stderr
    payload = json.loads(proc_json.stdout)
    assert payload["version_suggestion"]["version"] == "2.0.0"
    assert payload["changelog_template"] == "migration"
    assert isinstance(payload["changelog"], dict)
    assert payload["changelog"]["template"] == "migration"
    assert any(
        entry.get("name") == "old_api" for entry in payload["changelog"]["breaking"]
    )
    # Version file must remain untouched.
    assert 'version = "1.4.2"' in pyproject.read_text(encoding="utf-8")

    proc_md = _run_cli(
        "release-check",
        "--base",
        "v1.4.2",
        "--head",
        "HEAD",
        "--changelog",
        "markdown",
        "--template",
        "github",
        "--path",
        str(tmp_path),
    )
    assert proc_md.returncode == 0, proc_md.stderr
    assert "## Release Notes" in proc_md.stdout
    assert "old_api" in proc_md.stdout

    mcp_out = local_release_check(
        path=str(tmp_path),
        base="v1.4.2",
        head="HEAD",
        current_version="1.4.2",
        suggest_version=True,
        changelog_template="migration",
        allowed_root=tmp_path,
    )
    assert mcp_out["version_suggestion"]["version"] == "2.0.0"
    assert mcp_out["changelog_template"] == "migration"
    assert mcp_out["verdict"] == payload["verdict"]
    assert mcp_out["head_sha"] == payload["head_sha"]


def test_redact_secrets_handles_prefixed_env_keys_and_url_credentials():
    from gitlytics.intelligence import release_notes, release_readiness

    raw_secrets = [
        "supersecretvalue",
        "svctoken123456",
        "mydbpass999",
        "acc987654",
        "auth123456",
        "credxyz789",
        "pgpass123",
        "pgpass456",
        "mysqlpass",
        "mongopass",
        "srvpass",
        "vkpass",
        "rdpass",
        "amqppass",
    ]
    changes = [
        {
            "sha": "1111111",
            "subject": (
                "fix: scrub MY_API_SECRET=supersecretvalue SERVICE_TOKEN=svctoken123456 "
                'DB_PASSWORD="mydbpass999" CUSTOM_ACCESS_TOKEN=acc987654 '
                "APP_AUTH_TOKEN=auth123456 SERVICE_CREDENTIAL=credxyz789"
            ),
            "access_token": "field-access-leak",
            "auth_token": "field-auth-leak",
            "credential": "field-cred-leak",
            "before_value": "field-before-leak",
            "after_value": "field-after-leak",
        },
        {
            "sha": "2222222",
            "subject": (
                "fix: scrub postgres://admin:pgpass123@db.internal:5432/app "
                "postgresql://admin:pgpass456@db.internal:5432/app "
                "mysql://root:mysqlpass@db.internal:3306/app "
                "mongodb://user:mongopass@cluster.internal:27017/db "
                "mongodb+srv://user:srvpass@cluster.internal/db "
                "valkey://default:vkpass@cache.internal:6379/0 "
                "redis://default:rdpass@cache.internal:6379/0 "
                "amqp://guest:amqppass@mq.internal:5672/"
            ),
        },
    ]

    rendered = build_release_notes(changes, template="github")
    for leak in raw_secrets:
        assert leak not in rendered, f"Secret leaked in release notes: {leak}"
    assert "postgres://admin:[REDACTED]@" in rendered
    assert "postgresql://admin:[REDACTED]@" in rendered
    assert "mysql://root:[REDACTED]@" in rendered
    assert "mongodb://user:[REDACTED]@" in rendered
    assert "mongodb+srv://user:[REDACTED]@" in rendered
    assert "valkey://default:[REDACTED]@" in rendered
    assert "redis://default:[REDACTED]@" in rendered
    assert "amqp://guest:[REDACTED]@" in rendered
    assert "MY_API_SECRET=[REDACTED]" in rendered
    assert "SERVICE_TOKEN=[REDACTED]" in rendered
    assert "DB_PASSWORD=[REDACTED]" in rendered

    sanitized = release_notes._sanitize_mapping(changes[0])
    for key in ("access_token", "auth_token", "credential", "before_value", "after_value"):
        assert key not in sanitized

    # Verify unused helper was removed and extension list is reused from release_readiness.
    assert not hasattr(release_notes, "_bump_rank")
    assert release_notes._UNSUPPORTED_CODE_EXTS is release_readiness._UNSUPPORTED_CODE_EXTS
