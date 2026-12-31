"""Offline contracts for the open-core boundary, pruned static bundle, and cross-OS CI."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC_ROOT = ROOT / "src" / "gitlytics"
STATIC_DIR = SRC_ROOT / "static"
STATIC_INDEX = STATIC_DIR / "index.html"
STATIC_HEADERS = STATIC_DIR / "_headers"
STATIC_ASSETS = STATIC_DIR / "assets"
CI_WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"

EXPECTED_STATIC_VERSION = "0.15.0"

FORBIDDEN_CLOUD_CHUNK_PREFIXES = (
    "McpWorkspaceView",
    "SecurityWorkspaceView",
    "CodeGuardWorkspace",
    "TriageWorkspaceView",
    "ApiKeysSection",
    "OAuthConsentPage",
    "SupplyChainImpactTab",
)

FORBIDDEN_CLOUD_ENGINE_PATTERNS = (
    "app.security_scanner",
    "app.code_guard",
    "tree_sitter",
    "ast_sast",
    "sbom_store",
    "patch_generator",
    "pr_walkthrough",
    "pre_merge_checks",
)

ALLOWED_PUBLIC_DOMAINS = {
    "gitlytics.dev",
    "dashboard.gitlytics.dev",
    "portfolio.gitlytics.dev",
    "widgets.gitlytics.dev",
    "docs.gitlytics.dev",
    "blog.gitlytics.dev",
    "api.gitlytics.dev",
}

GITLYTICS_DOMAIN_RE = re.compile(r"\b(?:[a-z0-9-]+\.)*gitlytics\.dev\b", re.IGNORECASE)
USES_RE = re.compile(r"^\s*(?:-\s*)?uses:\s*([^\s#]+)", re.MULTILINE)
SHA_RE = re.compile(r"^[0-9a-f]{40}$")


def test_static_index_html_declares_version_and_strips_hosted_tags() -> None:
    raw = STATIC_INDEX.read_bytes()
    assert b"\r" not in raw, "static/index.html must use pure LF line endings"
    html = raw.decode("utf-8")

    match = re.search(r'"softwareVersion":\s*"([^"]+)"', html)
    assert match is not None, "static/index.html must preserve softwareVersion metadata"
    assert match.group(1) == EXPECTED_STATIC_VERSION

    # Ensure the embedded JSON-LD block parses cleanly and carries the version.
    ld_blocks = re.findall(
        r'<script\s+type="application/ld\+json"[^>]*>(.*?)</script>',
        html,
        re.IGNORECASE | re.DOTALL,
    )
    assert ld_blocks, "static/index.html must include a minimal offline JSON-LD block"
    parsed = json.loads(ld_blocks[0])
    assert EXPECTED_STATIC_VERSION in json.dumps(parsed)

    # Local dashboard HTML must stay self-contained without hosted font or social tags.
    assert "fonts.googleapis.com" not in html
    assert "fonts.gstatic.com" not in html
    assert 'property="og:image"' not in html
    assert 'property="og:title"' not in html
    assert 'name="twitter:card"' not in html
    assert 'name="twitter:image"' not in html
    assert 'rel="canonical"' not in html
    assert "llms.txt" not in html
    assert "llms-full.txt" not in html


def test_static_headers_match_all_inline_scripts_in_pruned_index_html() -> None:
    normalized = STATIC_INDEX.read_text(encoding="utf-8").replace("\r\n", "\n")
    raw_headers = STATIC_HEADERS.read_bytes()
    assert b"\r" not in raw_headers, "static/_headers must use pure LF line endings"
    headers = raw_headers.decode("utf-8")

    inline_bodies = re.findall(
        r"<script\b(?![^>]*\bsrc=)[^>]*>(.*?)</script>", normalized, re.S
    )
    assert inline_bodies, "expected inline theme bootstrap script in static/index.html"
    for body in inline_bodies:
        if not body.strip():
            continue
        digest = base64.b64encode(
            hashlib.sha256(body.encode("utf-8")).digest()
        ).decode()
        assert f"'sha256-{digest}'" in headers, (
            "static/_headers CSP is missing the SHA-256 hash for an inline script"
        )

    # Local _headers must enforce a tight offline CSP with no third-party telemetry or hosted routes.
    for forbidden in (
        "googletagmanager.com",
        "google-analytics.com",
        "clarity.ms",
        "cloudflareinsights.com",
        "fonts.googleapis.com",
        "fonts.gstatic.com",
        "/robots.txt",
        "/sitemap.xml",
        "/llms.txt",
        "/llms-full.txt",
    ):
        assert forbidden not in headers, (
            f"local static/_headers must not include hosted entry {forbidden!r}"
        )


def test_static_assets_exclude_forbidden_cloud_chunks() -> None:
    assert STATIC_ASSETS.is_dir(), "expected packaged static/assets directory"
    asset_names = sorted(p.name for p in STATIC_ASSETS.iterdir() if p.is_file())
    assert any(name.startswith("index-") and name.endswith(".js") for name in asset_names)

    leaked = [
        name
        for name in asset_names
        if any(
            name.lower().startswith(prefix.lower())
            for prefix in FORBIDDEN_CLOUD_CHUNK_PREFIXES
        )
    ]
    assert not leaked, f"forbidden cloud-only chunks present in static/assets: {leaked}"


def test_public_source_respects_open_core_boundary() -> None:
    py_files = sorted(SRC_ROOT.rglob("*.py"))
    assert py_files, "expected Python source files under src/gitlytics"

    forbidden_hits: list[str] = []
    unauthorized_domains: list[str] = []

    for path in py_files:
        text = path.read_text(encoding="utf-8")
        rel = path.relative_to(ROOT).as_posix()
        for pattern in FORBIDDEN_CLOUD_ENGINE_PATTERNS:
            if pattern in text:
                forbidden_hits.append(f"{rel}: {pattern}")
        for domain in GITLYTICS_DOMAIN_RE.findall(text):
            lowered = domain.lower()
            if lowered not in ALLOWED_PUBLIC_DOMAINS:
                unauthorized_domains.append(f"{rel}: {lowered}")

    assert not forbidden_hits, (
        f"cloud-only scanner/patcher references found in public source: {forbidden_hits}"
    )
    assert not unauthorized_domains, (
        f"unauthorized domains found in public source: {unauthorized_domains}"
    )


PRIVATE_REPO_NAMES = (
    "gitlytics-backend",
    "gitlytics-frontend",
    "gitlytics-portfolio",
    "gitlytics-metadata-pages",
    "gitlytics-widgets",
    "gitlytics-docs",
    "gitlytics-test-sandbox",
)


def test_public_source_and_integrations_contain_no_private_repo_names() -> None:
    candidate_files = sorted(
        list(SRC_ROOT.rglob("*.py")) + list(SRC_ROOT.rglob("*.ts"))
    )
    assert candidate_files
    leaked: list[str] = []
    for path in candidate_files:
        text = path.read_text(encoding="utf-8", errors="replace").lower()
        rel = path.relative_to(ROOT).as_posix()
        for priv in PRIVATE_REPO_NAMES:
            if priv in text:
                leaked.append(f"{rel}: {priv}")
    assert leaked == [], f"Private repository name leaked into public package: {leaked}"


def test_forbidden_chunks_empty_in_static_assets() -> None:
    assert STATIC_ASSETS.is_dir()
    asset_names = sorted(p.name for p in STATIC_ASSETS.iterdir() if p.is_file())
    forbidden_chunks = [
        name
        for name in asset_names
        if any(name.lower().startswith(p.lower()) for p in FORBIDDEN_CLOUD_CHUNK_PREFIXES)
    ]
    assert forbidden_chunks == []


def test_cross_os_ci_workflow_is_hardened_and_complete() -> None:
    assert CI_WORKFLOW.is_file(), "expected .github/workflows/ci.yml"
    text = CI_WORKFLOW.read_text(encoding="utf-8")

    # Trigger and least-privilege permissions checks.
    assert "pull_request:" in text
    assert re.search(r"branches:\s*\[.*main.*\]", text)
    assert re.search(r"permissions:\s*\r?\n\s+contents:\s*read", text)
    assert ": write" not in text

    # Cross-OS and Python matrix coverage.
    assert "fail-fast: false" in text
    for runner in ("ubuntu-latest", "macos-latest", "windows-latest"):
        assert runner in text, f"ci.yml missing runner {runner}"
    for py_ver in ("3.11", "3.12"):
        assert f'"{py_ver}"' in text or f"'{py_ver}'" in text, (
            f"ci.yml missing Python {py_ver}"
        )

    # Required installation and quality checks.
    assert 'python -m pip install --no-cache-dir -e ".[dev,dashboard]"' in text
    assert "pip install --no-cache-dir ruff mypy" not in text
    assert "python -m ruff check --select E9,F63,F7,F82 src tests" in text
    assert "python -m mypy --ignore-missing-imports --follow-imports=silent" in text
    assert "python -m pytest -q" in text

    # All GitHub Actions references must be pinned to a 40-character commit SHA.
    uses = USES_RE.findall(text)
    assert any(ref.startswith("actions/checkout@") for ref in uses)
    assert any(ref.startswith("actions/setup-python@") for ref in uses)
    for ref in uses:
        if ref.startswith("./"):
            continue
        assert "@" in ref, ref
        _, rev = ref.rsplit("@", 1)
        assert SHA_RE.fullmatch(rev), f"ci.yml action not SHA-pinned: {ref}"
