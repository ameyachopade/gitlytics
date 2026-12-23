# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""5-bucket file classification, bot/AI-coauthor normalization, and profile detection."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from .models import FileBucket, NormalizedAuthor, NormalizedCommit, ProfileMode

_GENERATED_VENDOR_DIRS = frozenset(
    {
        "node_modules",
        "vendor",
        "dist",
        "build",
        "out",
        ".next",
        ".nuxt",
        ".svelte-kit",
        ".parcel-cache",
        "__pycache__",
        ".venv",
        "venv",
        "target",
        "coverage",
        "storybook-static",
        "ui_dist",
        "third_party",
        "third-party",
        "generated",
        "gen",
    }
)

_LOCKFILE_NAMES = frozenset(
    {
        "package-lock.json",
        "pnpm-lock.yaml",
        "yarn.lock",
        "poetry.lock",
        "uv.lock",
        "pdm.lock",
        "pipfile.lock",
        "cargo.lock",
        "composer.lock",
        "gemfile.lock",
        "go.sum",
        "flake.lock",
        "bun.lockb",
        "bun.lock",
        "requirements.lock",
        "mix.lock",
        "pubspec.lock",
        "paket.lock",
        "shrinkwrap.json",
        "npm-shrinkwrap.json",
    }
)

_GENERATED_SUFFIXES = (
    ".min.js",
    ".min.mjs",
    ".min.cjs",
    ".min.css",
    ".bundle.js",
    ".bundle.css",
    ".chunk.js",
    ".js.map",
    ".css.map",
    ".pb.go",
    ".pb.ts",
    ".pb.js",
    "_pb2.py",
    ".generated.ts",
    ".generated.tsx",
    ".generated.py",
    ".generated.go",
    ".g.dart",
    ".snap",
    ".wasm",
    ".woff",
    ".woff2",
    ".ttf",
    ".eot",
    ".pyc",
)

_CI_AND_TOOL_DIRS = frozenset(
    {
        ".github",
        ".gitlab",
        ".circleci",
        ".vscode",
        ".devcontainer",
        ".husky",
        ".changeset",
    }
)

_TEST_DIRS = frozenset(
    {
        "tests",
        "test",
        "__tests__",
        "spec",
        "specs",
        "e2e",
        "fixtures",
        "__mocks__",
        "playwright",
        "cypress",
    }
)

_DOC_DIRS = frozenset({"docs", "doc", "documentation", "adr", "adrs", "rfcs"})

_DOC_BASENAME_PREFIXES = (
    "readme",
    "changelog",
    "history",
    "license",
    "copying",
    "notice",
    "contributing",
    "security",
    "code_of_conduct",
    "authors",
    "maintainers",
)

_DOC_EXTENSIONS = (".md", ".mdx", ".rst", ".adoc")

_CONFIG_BASENAMES = frozenset(
    {
        "pyproject.toml",
        "setup.py",
        "setup.cfg",
        "package.json",
        "tsconfig.json",
        "jsconfig.json",
        "cargo.toml",
        "go.mod",
        "gemfile",
        "composer.json",
        "pom.xml",
        "build.gradle",
        "build.gradle.kts",
        "settings.gradle",
        "settings.gradle.kts",
        "cmakelists.txt",
        "makefile",
        "justfile",
        "procfile",
        "dockerfile",
        "docker-compose.yml",
        "docker-compose.yaml",
        "compose.yml",
        "compose.yaml",
        "requirements.txt",
        "requirements-dev.txt",
        "constraints.txt",
        "pipfile",
        "vercel.json",
        "netlify.toml",
        "wrangler.toml",
        "fly.toml",
        "render.yaml",
        "renovate.json",
        "dependabot.yml",
        "codecov.yml",
        "sonar-project.properties",
        ".gitignore",
        ".gitattributes",
        ".editorconfig",
        ".dockerignore",
        ".npmignore",
        ".eslintignore",
        ".prettierignore",
        ".nvmrc",
        ".node-version",
        ".python-version",
        ".tool-versions",
        ".gitlytics.yml",
        ".gitlytics.yaml",
        "pytest.ini",
        "tox.ini",
        "mypy.ini",
        "ruff.toml",
        ".ruff.toml",
        "biome.json",
        "caddyfile",
        "nginx.conf",
        "manifest.json",
    }
)

_CONFIG_EXTENSIONS = (
    ".yml",
    ".yaml",
    ".toml",
    ".ini",
    ".cfg",
    ".conf",
    ".env",
    ".properties",
    ".tf",
    ".tfvars",
    ".hcl",
    ".plist",
)

def _is_config_filename(basename: str) -> bool:
    """Linear-time matcher for build, linter, and environment config filenames."""
    if basename == "dockerfile" or (basename.startswith("dockerfile.") and len(basename) > 11):
        return True
    if basename.endswith(".dockerfile") and len(basename) > 11:
        return True
    if basename.startswith("requirements") and basename.endswith(".txt"):
        return True
    if basename.startswith("tsconfig") and basename.endswith(".json"):
        return True
    if basename.startswith((".eslintrc", ".prettierrc", ".babelrc")):
        return True
    if basename.endswith((".config.js", ".config.cjs", ".config.mjs", ".config.ts")):
        prefix = basename.rsplit(".config.", 1)[0]
        if prefix:
            return True
    if basename == ".env" or (basename.startswith(".env.") and len(basename) > 5):
        return True
    return False


def _is_test_filename(basename: str) -> bool:
    """Linear-time matcher for common test filenames without regex backtracking."""
    if basename in ("conftest.py", "test.py", "tests.py"):
        return True
    if basename.startswith("test_") and "." in basename[6:] and not basename.endswith("."):
        return True
    if "_test." in basename and not basename.startswith("_test.") and not basename.endswith("_test."):
        return True
    for marker in (".test.", ".spec."):
        if marker in basename and not basename.startswith(marker) and not basename.endswith(marker):
            return True
    return False

_COAUTHOR_RE = re.compile(
    r"^[ \t]*co-authored-by:[ \t]*(?P<raw>[^\r\n]+)$",
    re.IGNORECASE | re.MULTILINE,
)
_NAME_EMAIL_RE = re.compile(r"^(?P<name>[^<]*)<(?P<email>[^>]+)>[ \t]*$")

_BOT_TOKENS = (
    "dependabot",
    "renovate",
    "github-actions",
    "coderabbit",
    "copilot-swe-agent",
    "copilot[bot]",
    "devin-ai",
    "pre-commit-ci",
    "release-please",
    "snyk-bot",
    "greenkeeper",
    "imgbot",
    "allcontributors",
    "mergify",
    "semantic-release-bot",
    "pyup-bot",
    "codecov",
    "sonarcloud",
    "deepsource",
    "netlify[bot]",
    "vercel[bot]",
)

_EXACT_OR_PREFIX_BOT_NAMES = ("bors",)

_BOT_EMAIL_MARKERS = (
    "[bot]@users.noreply.github.com",
    "actions@github.com",
    "bot@renovateapp.com",
    "dependabot@github.com",
    "support@dependabot.com",
    "noreply@github.com",
)

# Maps canonical AI tool identifier to substrings checked in trailer name/email/login.
_AI_TOOL_PATTERNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("claude", ("claude", "anthropic")),
    ("copilot", ("copilot", "github-copilot")),
    ("cursor", ("cursor", "cursoragent")),
    ("codex", ("codex", "openai", "chatgpt")),
    ("gemini", ("gemini", "antigravity", "jules", "google-labs-jules")),
    ("devin", ("devin-ai", "devin", "cognition")),
    ("coderabbit", ("coderabbit",)),
    ("aider", ("aider",)),
    ("windsurf", ("windsurf", "codeium")),
    ("sweep", ("sweep-ai", "sweep[bot]")),
    ("sourcery", ("sourcery",)),
)


def classify_file_bucket(path: str) -> FileBucket:
    """Classify a repository file path into one of 5 deterministic buckets.

    Precedence keeps noisy generated bundles and lockfiles out of source_code
    hotspots while routing CI workflows (even when named test.yml) to
    config_manifest.
    """
    normalized = (path or "").replace("\\", "/").strip()
    while normalized.startswith("./"):
        normalized = normalized[2:]
    normalized = normalized.lstrip("/")
    if not normalized:
        return "source_code"

    lower = normalized.lower()
    parts = [part for part in lower.split("/") if part]
    dirs = parts[:-1]
    basename = parts[-1]

    # 1. Generated, vendored, minified, and static UI bundle artifacts.
    if any(segment in _GENERATED_VENDOR_DIRS for segment in dirs):
        return "generated_vendor"
    if basename in _LOCKFILE_NAMES or basename.endswith(_GENERATED_SUFFIXES):
        return "generated_vendor"
    if (
        lower == "static/index.html"
        or lower.endswith("/static/index.html")
        or "/static/assets/" in lower
        or lower.startswith("static/assets/")
    ):
        return "generated_vendor"

    # 2. CI workflows and dot-config directories take precedence over test naming.
    if dirs and dirs[0] in _CI_AND_TOOL_DIRS:
        return "config_manifest"

    # 3. Test suites and fixtures.
    if any(segment in _TEST_DIRS for segment in dirs) or _is_test_filename(basename):
        return "tests"

    # 4. Config and package manifests checked before docs for requirements.txt / CMakeLists.txt.
    if basename in _CONFIG_BASENAMES or _is_config_filename(basename):
        return "config_manifest"

    # 5. Documentation files (prefix-matched docs only when extensionless or doc-typed).
    is_doc_basename = basename.startswith(_DOC_BASENAME_PREFIXES) and (
        "." not in basename
        or basename.endswith(_DOC_EXTENSIONS)
        or basename.endswith(".txt")
    )
    if (
        any(segment in _DOC_DIRS for segment in dirs)
        or basename.endswith(_DOC_EXTENSIONS)
        or is_doc_basename
        or basename.endswith(".txt")
    ):
        return "docs"

    # 6. Remaining config extensions (.yml, .toml, .ini, etc.).
    if basename.endswith(_CONFIG_EXTENSIONS):
        return "config_manifest"

    return "source_code"


def _detect_ai_tools(text: str) -> tuple[str, ...]:
    lower = (text or "").lower()
    if not lower:
        return ()
    found: list[str] = []
    for tool_name, markers in _AI_TOOL_PATTERNS:
        if any(marker in lower for marker in markers):
            found.append(tool_name)
    return tuple(found)


def _is_bot_identity(login: str, email: str = "") -> bool:
    clean_login = (login or "").strip().lower()
    clean_email = (email or "").strip().lower()
    if not clean_login and not clean_email:
        return False
    if clean_login.endswith("[bot]") or clean_login.endswith("-bot") or clean_login.endswith("_bot"):
        return True
    if any(token in clean_login for token in _BOT_TOKENS):
        return True
    if any(
        clean_login == name or clean_login.startswith((f"{name}[", f"{name}-", f"{name}_"))
        for name in _EXACT_OR_PREFIX_BOT_NAMES
    ):
        return True
    if any(marker in clean_email for marker in _BOT_EMAIL_MARKERS):
        # Plain GitHub noreply addresses belong to humans unless the username itself is a bot.
        if clean_email == "noreply@github.com":
            return clean_login in ("", "github", "web-flow")
        return True
    if clean_login == "web-flow":
        return True
    return False


def extract_coauthors(message: str) -> list[dict[str, Any]]:
    """Parse Co-authored-by trailers and tag AI coding assistant entries."""
    if not message:
        return []
    results: list[dict[str, Any]] = []
    for match in _COAUTHOR_RE.finditer(message):
        raw = match.group("raw").strip()
        if not raw:
            continue
        parsed = _NAME_EMAIL_RE.match(raw)
        if parsed:
            name = parsed.group("name").strip()
            email = parsed.group("email").strip()
        else:
            name = raw
            email = ""
        ai_tools = _detect_ai_tools(f"{name} {email}")
        is_bot = _is_bot_identity(name, email)
        results.append(
            {
                "name": name,
                "email": email,
                "raw": raw,
                "is_ai": bool(ai_tools),
                "ai_tool": ai_tools[0] if ai_tools else None,
                "ai_tools": list(ai_tools),
                "is_bot": is_bot,
            }
        )
    return results


def classify_author(
    login: str,
    email: str = "",
    message: str = "",
) -> NormalizedAuthor:
    """Normalize a commit/PR author, flagging bots and AI-assisted co-authors."""
    clean_login = (login or "").strip() or "Unknown"
    clean_email = (email or "").strip()
    is_bot = _is_bot_identity(clean_login, clean_email)

    coauthors = extract_coauthors(message)
    coauthor_raws = tuple(item["raw"] for item in coauthors)

    tool_set: list[str] = []
    for tool in _detect_ai_tools(f"{clean_login} {clean_email}"):
        if tool not in tool_set:
            tool_set.append(tool)
    for item in coauthors:
        for tool in item["ai_tools"]:
            if tool not in tool_set:
                tool_set.append(tool)

    return NormalizedAuthor(
        login=clean_login,
        name=clean_login,
        email=clean_email,
        is_bot=is_bot,
        ai_assisted=bool(tool_set),
        ai_tools=tuple(tool_set),
        coauthors=coauthor_raws,
    )


def _author_from_commit(commit: NormalizedCommit | Mapping[str, Any]) -> NormalizedAuthor:
    if isinstance(commit, NormalizedCommit):
        return commit.author
    raw_author = commit.get("author")
    if isinstance(raw_author, NormalizedAuthor):
        return raw_author
    email = commit.get("author_email") or commit.get("email") or ""
    message = commit.get("message") or commit.get("subject") or ""
    if isinstance(raw_author, Mapping):
        login = str(raw_author.get("login") or raw_author.get("name") or "")
        email = str(raw_author.get("email") or email)
        return classify_author(login, email=email, message=str(message))
    return classify_author(str(raw_author or ""), email=str(email), message=str(message))


def _canonical_human_key(author: NormalizedAuthor) -> str:
    login_key = author.login.strip().casefold()
    if login_key and login_key != "unknown":
        return login_key
    email_key = author.email.strip().casefold()
    if email_key:
        return email_key
    return "unknown"


def detect_profile_mode(
    commits: Sequence[NormalizedCommit | Mapping[str, Any]],
    override: ProfileMode | None = None,
) -> ProfileMode:
    """Detect solo_oss vs team mode from active human contributors unless overridden."""
    if override in ("solo_oss", "team"):
        return override

    humans: set[str] = set()
    for commit in commits:
        author = _author_from_commit(commit)
        if author.is_bot:
            continue
        key = _canonical_human_key(author)
        if key != "unknown":
            humans.add(key)

    return "solo_oss" if len(humans) <= 1 else "team"


__all__ = [
    "classify_author",
    "classify_file_bucket",
    "detect_profile_mode",
    "extract_coauthors",
]
