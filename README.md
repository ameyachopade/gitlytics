<div align="center">

<img src="https://raw.githubusercontent.com/ameyachopade/gitlytics/main/assets/logo.png" alt="Gitlytics Logo" width="140" />

# Gitlytics

### Git Intelligence for Teams & AI Agents

Pure-Git architecture audits, PR risk gates, 365+ day traffic vaults, local React dashboard, and stdio MCP server - plus hosted Code Guard, Security Deep Scan, Triage Inbox, and live SVG cards. Version 0.16.0.

[![Python](https://api.gitlytics.dev/api/badge/tech.svg?slug=python&style=icon_label_value&label=Python&value=3.11%2B&theme=gitlytics-dark&variant=clay)](https://www.python.org/)
[![FastAPI](https://api.gitlytics.dev/api/badge/tech.svg?slug=fastapi&style=icon_label_value&label=Backend&value=FastAPI&theme=gitlytics-dark&variant=clay)](https://fastapi.tiangolo.com/)
[![React](https://api.gitlytics.dev/api/badge/tech.svg?slug=react&style=icon_label_value&label=Frontend&value=React+19&theme=gitlytics-dark&variant=clay)](https://react.dev/)
[![GitHub Action](https://api.gitlytics.dev/api/badge/tech.svg?slug=githubactions&style=icon_label_value&label=Action&value=CI+Automation&theme=gitlytics-dark&variant=clay)](https://github.com/ameyachopade/gitlytics-github-traffic-automation)

<br/>

<!-- GITLYTICS:ECOSYSTEM_BADGES:START -->
[![PyPI](https://api.gitlytics.dev/api/badge/pypi/gitlytics.svg?label=PyPI&color=E25A1C&theme=gitlytics-dark&variant=clay)](https://pypi.org/project/gitlytics/)
[![npm](https://api.gitlytics.dev/api/badge/npm/@gitlytics/cli.svg?label=npm&color=E25A1C&theme=gitlytics-dark&variant=clay)](https://www.npmjs.com/package/@gitlytics/cli)
[![License](https://api.gitlytics.dev/api/badge/static.svg?label=License&message=Apache+2.0+%2B+CC&color=334155&theme=gitlytics-dark&variant=clay)](LICENSE)
[![Agent Skills](https://api.gitlytics.dev/api/badge/skills/ameyachopade/gitlytics-plugin.svg?label=skills.sh&color=334155&theme=gitlytics-dark&variant=clay)](https://skills.sh/ameyachopade/gitlytics-plugin)
[![MCP](https://api.gitlytics.dev/api/badge/static.svg?label=MCP&message=OAuth+2.1&color=E25A1C&theme=gitlytics-dark&variant=clay)](https://docs.gitlytics.dev/mcp)

<br/>

[![Home](https://api.gitlytics.dev/api/badge/static.svg?label=Site&message=gitlytics.dev&color=334155&theme=gitlytics-dark&variant=clay)](https://gitlytics.dev)
[![Dashboard](https://api.gitlytics.dev/api/badge/static.svg?label=App&message=dashboard.gitlytics.dev&color=334155&theme=gitlytics-dark&variant=clay)](https://dashboard.gitlytics.dev)
[![Portfolio](https://api.gitlytics.dev/api/badge/static.svg?label=Portfolio&message=portfolio.gitlytics.dev&color=334155&theme=gitlytics-dark&variant=clay)](https://portfolio.gitlytics.dev)
[![Widgets](https://api.gitlytics.dev/api/badge/static.svg?label=Widgets&message=widgets.gitlytics.dev&color=334155&theme=gitlytics-dark&variant=clay)](https://widgets.gitlytics.dev)
[![Docs](https://api.gitlytics.dev/api/badge/static.svg?label=Docs&message=docs.gitlytics.dev&color=334155&theme=gitlytics-dark&variant=clay)](https://docs.gitlytics.dev)
[![Blog](https://api.gitlytics.dev/api/badge/static.svg?label=Blog&message=blog.gitlytics.dev&color=334155&theme=gitlytics-dark&variant=clay)](https://blog.gitlytics.dev)
<!-- GITLYTICS:ECOSYSTEM_BADGES:END -->

<br/>

**[Quickstart](#-quickstart)** · **[Local vs. Cloud](#-local-package-vs-hosted-cloud)** · **[CLI Reference](#-cli-reference)** · **[CI & Hooks](#-github-action--pre-commit)** · **[Python SDK](#-python-sdk)** · **[MCP](#-mcp-server--ai-agents)** · **[Cards & Badges](#-hosted-profile-cards--widgets)** · **[Ecosystem](#-the-gitlytics-ecosystem)**

</div>

---

## ⚡ Quickstart

```bash
pip install gitlytics                # Core CLI, SDK, vault, and local stdio MCP (Python 3.11+)
pip install "gitlytics[dataframe]"   # pandas DataFrame helpers (`fetch_traffic`, `read_csv_df`)
pip install "gitlytics[dashboard]"   # Adds the local React + FastAPI web studio
pip install "gitlytics[terminal]"    # Plain terminal view marker (zero extra deps; no Textual)
pipx install gitlytics               # Isolated global CLI install (macOS / Linux / Windows)
uvx gitlytics analyze .              # Ephemeral zero-install offline run
```

The `[mcp]` extra is an empty compatibility marker (local stdio MCP ships in the core package), and `[terminal]` is a zero-extra compatibility marker for the plain terminal view (`gitlytics dashboard --terminal`, no Textual dependency).

Run your first three commands in under a minute:

```bash
# 1. Pure-Git + AST codebase audit (100% offline, zero token required)
gitlytics analyze .

# 2. Local PR / staged risk gate (advisory or blocking, JSON or SARIF 2.1.0)
gitlytics gate --staged --mode advisory

# 3. Archive repository traffic beyond GitHub's 14-day retention window
gitlytics sync --token "$GITHUB_TOKEN" --data-dir ./data
```

---

## 🧭 Architecture

```mermaid
%%{init: {'theme': 'base', 'themeVariables': { 'darkMode': true, 'background': 'transparent', 'primaryColor': '#221f1c', 'primaryTextColor': '#f5f1ec', 'primaryBorderColor': '#4a4139', 'lineColor': '#a89f96', 'secondaryColor': '#191614', 'tertiaryColor': '#191614', 'clusterBkg': '#1c1917', 'clusterBorder': '#3b342d', 'titleColor': '#f5f1ec', 'edgeLabelBackground': '#191614', 'fontSize': '14px' }}}%%
flowchart LR
    subgraph Local["Local / CI (pip install gitlytics)"]
        direction TB
        CLI["gitlytics CLI<br/>analyze · gate · release-check<br/>fetch · sync · vault · coverage"]
        SDK["Python SDK<br/>fetch_traffic · sync<br/>fetch_star_history"]
        DASH["Local Dashboard<br/>127.0.0.1 React + FastAPI"]
        STDIO["Stdio MCP Server<br/>gitlytics mcp"]
        VAULT[("CSV / JSON Vault<br/>24 daily metrics")]
        CLI --> VAULT
        SDK --> VAULT
        DASH --> VAULT
        STDIO --> VAULT
    end

    subgraph Cloud["Hosted Cloud (optional)"]
        direction TB
        APP["dashboard.gitlytics.dev<br/>Code Guard · Deep Scan<br/>Triage Inbox"]
        API["api.gitlytics.dev<br/>MCP OAuth 2.1 · 50 SVG Cards<br/>200 Tech Badges · Alerts"]
    end

    VAULT -. "optional OIDC / sync" .-> APP
    API -. "public or OAuth" .-> STDIO

    classDef nodeDark fill:#221f1c,stroke:#4a4139,color:#f5f1ec,stroke-width:1.2px
    classDef vaultStyle fill:#261f1a,stroke:#D94A1E,color:#f5f1ec,stroke-width:1.6px
    classDef cloudStyle fill:#1f1c1a,stroke:#D94A1E,color:#f5f1ec,stroke-width:1.2px
    class CLI,SDK,DASH,STDIO nodeDark
    class VAULT vaultStyle
    class APP,API cloudStyle
    style Local fill:#191614,stroke:#3b342d,color:#e7e0d8,stroke-width:1.2px
    style Cloud fill:#191614,stroke:#D94A1E,color:#ff9b66,stroke-width:1.2px
```

---

## 🧱 Local Package vs. Hosted Cloud

The PyPI wheel (`gitlytics` 0.16.0) is strictly focused on **local intelligence, telemetry archiving, the Python SDK, the local dashboard, and stdio MCP** - it does **not** bundle the cloud scanners or the hosted SVG card engine.

| Capability | Where It Runs | Token / Auth |
| :--- | :--- | :--- |
| `analyze`, `gate`, `release-check` (cycles, DORA, CODEOWNERS, Agent Readiness) | **Local (`gitlytics`)** | None - 100% offline |
| `fetch`, `sync`, `stars`, `doctor`, `report`, `vault` (traffic CSV vaults & cron sync) | **Local (`gitlytics`)** | GitHub PAT |
| `coverage upload` (compact LCOV / Cobertura ≤ 50 KB) | **Local CLI (`gitlytics`)** | `GITLYTICS_API_KEY` |
| Action coverage upload (`gate` with `coverage-file`) | **GitHub Actions** | Zero-secret OIDC |
| `dashboard` (local React + FastAPI studio on `127.0.0.1`) | **Local (`gitlytics[dashboard]`)** | User-supplied PAT |
| `mcp` (offline CSV vault + local SDK over stdio) | **Local (`gitlytics`)** | Optional PAT for live calls |
| **Code Guard** | **Cloud** (`dashboard.gitlytics.dev`) | GitHub / Google OAuth |
| **Security Deep Scan & Delta Scan** | **Cloud** (`dashboard.gitlytics.dev`) | GitHub / Google OAuth |
| **Triage Inbox** | **Cloud** (`dashboard.gitlytics.dev`) | GitHub / Google OAuth |
| **Remote MCP** (12 canonical tools, 5 toolsets, 1 unified MCP App with 4 views, OAuth 2.1 + PKCE) | **Cloud** (`api.gitlytics.dev/mcp-oauth`) | OAuth 2.1 or `Bearer glt_live_...` |
| **50 SVG/PNG Profile Cards, 200 Tech Badges, `used_by.svg`, `openssf.svg`** | **Cloud** (`api.gitlytics.dev`) | Public URLs |

---

## 💻 CLI Reference

Live command list: `gitlytics --help`. Version 0.16.0 ships **26 commands (plus `install-mcp` alias)**:

| Command | Purpose | Example |
| :--- | :--- | :--- |
| `gate` | Check local change risk without a token (JSON or SARIF 2.1.0) | `gitlytics gate --base-ref origin/main --mode blocking --sarif-out gitlytics.sarif` |
| `fetch` | Fetch traffic for one or all repositories | `gitlytics fetch --token "$GITHUB_TOKEN" --metrics views clones --print-table` |
| `sync` | Append traffic data to a local CSV database | `gitlytics sync --token "$GITHUB_TOKEN" --data-dir ./data --schedule-cron "0 23 * * *"` |
| `dashboard` | Serve the local React dashboard on `127.0.0.1` or render `--terminal` | `gitlytics dashboard --terminal` |
| `stars` | Fetch sampled star history for a repo | `gitlytics stars owner/repo --token "$GITHUB_TOKEN"` |
| `doctor` | Diagnose token scopes, coding-agent setup, and CSV vault health | `gitlytics doctor --offline --agents --mcp --hooks` |
| `report` | Generate a Markdown or JSON maintainer digest from local CSV archives | `gitlytics report --data-dir ./data` |
| `analyze` | Analyze a local Git checkout offline (velocity, bus factor, churn hotspots) | `gitlytics analyze .` |
| `audit` | Run a pure-Git repository audit (agent readiness, CODEOWNERS, architecture) | `gitlytics audit .` |
| `hook` | Install, remove, or run coding-agent pre-edit risk hooks | `gitlytics hook install --agent cursor` |
| `test-impact` | Map changed or specified source files to impacted tests | `gitlytics test-impact --staged` |
| `mcp` | Start the local stdio MCP server or run offline diagnostics | `gitlytics mcp check --json` |
| `release-check` | Pre-release readiness, `--expected-base-sha` guard, and Python plus JS/TS exported-symbol diffs | `gitlytics release-check --since-tag v1.0.0 --expected-base-sha <sha> --json` |
| `coverage` | Parse LCOV or Cobertura and upload a compact ≤ 50 KB summary (`GITLYTICS_API_KEY`) | `gitlytics coverage upload coverage.xml --repo owner/repo` |
| `setup` | Detect coding agents and configure Gitlytics MCP (alias `install-mcp`) | `gitlytics setup --uninstall` |
| `init` | Preview and apply reversible, digest-verified MCP setup (preview exits `2`, `--dry-run` exits `0`; `--apply` prints first-run summary) | `gitlytics init --agent cursor --scope project --mode local --dry-run` |
| `context` | Build a bounded offline context packet for changed or specified files | `gitlytics context --staged --budget 4000 --json` |
| `explain-risk` | Explain offline risk signals, blockers, and suggested tests | `gitlytics explain-risk --json` |
| `changes` | Summarize changed files and impacted tests offline | `gitlytics changes --json` |
| `hotspots` | List high-churn source hotspots offline | `gitlytics hotspots --days 30 --json` |
| `ownership` | Report bus factor and file ownership distribution offline | `gitlytics ownership --days 30 --json` |
| `coupling` | Report temporally coupled file pairs offline | `gitlytics coupling --days 30 --json` |
| `compare` | Compare revisions for release readiness and breaking symbols offline | `gitlytics compare --json` |
| `summary` | Render a concise offline repository intelligence summary | `gitlytics summary --json` |
| `workspace` | Register and analyze explicit local repository roots offline | `gitlytics workspace analyze --days 30 --json` |
| `vault` | Inspect, back up, restore, import, export, repair, or migrate local CSV vaults | `gitlytics vault status --data-dir ./data --json` |

### Offline Intelligence Modules

Every module under `gitlytics.intelligence` inspects your checked-out `.git` history and AST without network access:

- **AST Architecture (`architecture.py`)** - Tarjan SCC cyclic dependency detection, God Modules, monorepo import graphs, deterministic Mermaid `.mmd` exports, and `.gitlytics.yml` guardrails (`deny_new_cycles`, `forbidden_imports`).
- **AI Code Durability (`ai_durability.py`)** - 3-cohort rework and diff durability signals on recent edits to catch fragile code paths early.
- **Agent Readiness (`agent_readiness.py`)** - 0-100 score across `AGENTS.md`, instruction files, setup workflows, `.gitlytics.yml`, `llms.txt`, and cycle/CI hygiene.
- **CODEOWNERS & Ownership (`codeowners.py`)** - Ownership drift, bus-factor concentration, and active reviewer suggestions.
- **DORA Delivery Metrics (`dora.py`)** - Deployment frequency, lead time, rework rate, change-failure signals, and recovery cadence derived from history and releases.
- **Hotspot Review Signals** - Frequently changed files with contributor shares and review rationale *(signals, not defect claims)*.

> **Output contract:** data tables and success summaries write to **stdout**; all errors and warnings write to **stderr**. Exit codes: `0` success, `1` runtime/upstream error, `2` invalid input (or unapplied `gitlytics init` preview without `--dry-run`) - safe for piping (`gitlytics fetch ... > out.csv`).  
> **Git subprocess cache:** Offline intelligence uses a bounded in-memory HEAD/index-pure read-only Git cache (`128` entries, `4 MB` max entry, `16 MB` total) to avoid duplicate subprocess calls. Set `GITLYTICS_GIT_CACHE=0` to disable caching.  
> **Dashboard security:** binds to `127.0.0.1` by default, never auto-promotes ambient `GITHUB_TOKEN`, and requires explicit `--public-bind` for non-loopback interfaces (disabling pre-loaded tokens). See [`SECURITY.md`](SECURITY.md).

---

## 🛡️ GitHub Action & Pre-Commit

### Reusable PR Risk Gate (`gitlytics-gate`)

Run directly in GitHub Actions without installing a GitHub App. The Action supports sticky PR comments, SARIF 2.1.0 Code Scanning uploads, and zero-secret OIDC coverage uploads. Local `gitlytics coverage upload` uses `GITLYTICS_API_KEY` instead of OIDC.

```yaml
- uses: ameyachopade/gitlytics/gate@main
  with:
    mode: advisory        # or blocking
    upload-sarif: "true"  # requires permissions: security-events: write
    coverage-file: lcov.info
```

### Automated Traffic Archiving

Snapshot and archive repository views, clones, referrers, and stars on a weekly schedule:

👉 **[Deploy `gitlytics-github-traffic-automation`](https://github.com/ameyachopade/gitlytics-github-traffic-automation)**

### Pre-Commit Hooks

Add the local hooks to `.pre-commit-config.yaml`:

```yaml
repos:
  - repo: https://github.com/ameyachopade/gitlytics
    rev: main
    hooks:
      - id: gitlytics-risk-gate
      - id: gitlytics-gate
      - id: gitlytics-hook-check
      - id: gitlytics-pre-push-advisory
```

---

## 🐍 Python SDK

Embed Gitlytics directly in scripts, notebooks, or internal data pipelines (heavy dependencies are lazily imported on first access):

```python
import gitlytics

# 1. Fetch traffic as a pandas DataFrame, timeseries dict, or summary
# DataFrame output requires: pip install "gitlytics[dataframe]"
df = gitlytics.fetch_traffic(
    token="ghp_your_token",
    return_format="dataframe",  # "dataframe" | "timeseries" | "summary"
)

# 2. Sync snapshots and export consolidated JSON
gitlytics.sync(
    token="ghp_your_token",
    data_dir="./data",
    export_json="./data/export.json",
)

# 3. Query historical cumulative star trajectory
star_points = gitlytics.fetch_star_history(
    owner="ameyachopade",
    repo="gitlytics",
    token="ghp_your_token",
)

# 4. Serve the local dashboard programmatically on loopback
gitlytics.serve_dashboard(
    host="127.0.0.1",
    port=8080,
    token="ghp_your_token",
    data_dir="./data",
)

# 5. Offline Git intelligence (lazy; does not import requests)
report = gitlytics.analyze_local_repo(".", days=30, include_diff_maintainability=False)
context = gitlytics.build_local_context(".", budget=4000)
release = gitlytics.run_local_release_check(".", expected_base_sha=None)
```

Intelligence helpers are also available from their modules: `gitlytics.intelligence.local_git.analyze_local_repo`, `gitlytics.intelligence.context.build_local_context`, and `gitlytics.intelligence.release_readiness.run_local_release_check`. `import gitlytics` stays lazy and does not import `requests` until a traffic function is used.

<details>
<summary><b>Typed Exceptions Exported from <code>gitlytics</code></b></summary>

<br/>

- `GitlyticsError` - base exception for Gitlytics errors
- `GitHubAPIError` - upstream GitHub API error
- `GitHubRateLimitError` - rate-limit quota exhausted
- `NoTrafficDataError` - no traffic records available for the target window
- `StarHistoryFetchError` - failure while retrieving star history
- `StargazersRestrictedError` - stargazer endpoint restricted by repo/token permissions
- `TokenExpiredError` - invalid or expired GitHub token

</details>

---

## 🔌 MCP Server & AI Agents

Connect **Antigravity**, **Claude Code**, **Cursor**, **Windsurf**, **VS Code**, **Codex**, and **OpenCode** via hosted Streamable HTTP or local stdio. Local MCP newest protocol is `2026-07-28`; default is `2025-06-18`.

### Hosted Cloud MCP

| Endpoint | Auth Mode | Capabilities |
| :--- | :--- | :--- |
| **`https://api.gitlytics.dev/mcp-oauth`** | 1-click OAuth 2.1 + PKCE | 12 canonical tools, 5 toolsets, and 1 unified MCP App with 4 views |
| **`https://api.gitlytics.dev/mcp`** | Zero-login public *(or optional `Bearer glt_live_...`)* | Public tools immediately; full hosted MCP with a scoped API key from [Integrations](https://dashboard.gitlytics.dev/integrations) |

```json
{
  "mcpServers": {
    "gitlytics": {
      "type": "http",
      "url": "https://api.gitlytics.dev/mcp-oauth"
    }
  }
}
```

### Local Offline Stdio MCP & Agent Skills

```bash
# Python stdio MCP ships in core (CSV vault queries work offline without a token)
pip install gitlytics
gitlytics mcp --data-dir ./data
gitlytics mcp list-tools --json

# Or Node.js zero-dependency companion
npx -y @gitlytics/cli mcp --mode local --data-dir ./data

# Install the 7 official Agent Skills globally
npx skills add ameyachopade/gitlytics-plugin -g
```

Local stdio MCP exposes **11 tools** across toolsets `vault`, `git`, and `widgets`:

| Tool | Toolset | Purpose |
| :--- | :--- | :--- |
| `local_vault_summary` | `vault` | Summarize the local CSV traffic vault |
| `local_query_csv_vault` | `vault` | Query local CSV traffic archives offline |
| `local_fetch_traffic` | `vault` | Fetch live 14-day traffic via the local SDK |
| `local_sync_archive` | `vault` | Sync a traffic snapshot into the local CSV vault |
| `local_star_history` | `vault` | Fetch star history via the local SDK |
| `local_repo_analyze` | `git` | Analyze a local Git repository offline |
| `local_gate_check` | `git` | Run the local pure-Git change risk gate |
| `local_release_check` | `git` | Run the local pure-Git release readiness check |
| `local_repo_audit` | `git` | Run the local pure-Git repository audit |
| `local_test_impact` | `git` | Map changed files to impacted tests |
| `local_widget_embed` | `widgets` | Build Gitlytics widget embed markup |

**5 resources:** `gitlytics://local/vault-summary`, `gitlytics://local/files`, `gitlytics://local/policy`, `gitlytics://local/agent-readiness`, `gitlytics://local/codeowners`.

**10 prompts:** `audit_local_vault`, `create_badge_row`, `pre_commit_guard`, `release_readiness_audit`, `understand_repository`, `prepare_commit`, `explain_changes`, `recommend_tests`, `investigate_hotspot`, `prepare_release`.

Full client configs and tool schemas: **[docs.gitlytics.dev/mcp](https://docs.gitlytics.dev/mcp)**

---

## 🎨 Hosted Profile Cards & Widgets

> **Hosted at [`api.gitlytics.dev`](https://api.gitlytics.dev) - not part of the pip package.** Embed dynamic SVG/PNG cards and badges directly in your GitHub READMEs or explore all combinations in the **[Interactive Embed Studio](https://widgets.gitlytics.dev)**.

<table>
  <tr>
    <td align="center" width="50%">
      <img src="https://api.gitlytics.dev/api/cards/profile-card/demo.svg?theme=default&v=3" alt="Developer Profile Card" width="100%" /><br/>
      <sub><b>Profile Card</b> · <code>default</code></sub>
    </td>
    <td align="center" width="50%">
      <img src="https://api.gitlytics.dev/api/cards/account-highlights/demo.svg?theme=tokyonight&v=3" alt="Account Highlights" width="100%" /><br/>
      <sub><b>Account Highlights</b> · <code>tokyonight</code></sub>
    </td>
  </tr>
  <tr>
    <td align="center" width="50%">
      <img src="https://api.gitlytics.dev/api/cards/language-diversity/demo.svg?theme=dracula&v=3" alt="Language Diversity" width="100%" /><br/>
      <sub><b>Language Diversity</b> · <code>dracula</code></sub>
    </td>
    <td align="center" width="50%">
      <img src="https://api.gitlytics.dev/api/cards/combined-contributions/demo.svg?theme=nord&v=3" alt="Combined Contributions" width="100%" /><br/>
      <sub><b>All Contributions</b> · <code>nord</code></sub>
    </td>
  </tr>
</table>

```markdown
<!-- Profile Card (replace 'yourusername') -->
![Gitlytics Profile](https://api.gitlytics.dev/api/cards/profile-card/yourusername.svg?theme=obsidian-gold)

<!-- Official Tech Logo Capsule -->
![FastAPI](https://api.gitlytics.dev/api/badge/tech.svg?slug=fastapi&style=icon_label_value&label=Backend&value=FastAPI&color=009688)

<!-- Live Dependents (ecosyste.ms) & OpenSSF Scorecard (deps.dev) -->
![Used By](https://api.gitlytics.dev/api/badge/owner/repo/used_by.svg?theme=gitlytics-dark&variant=clay)
![OpenSSF Scorecard](https://api.gitlytics.dev/api/badge/owner/repo/openssf.svg?theme=gitlytics-dark&variant=clay)
```

<div align="center">
  <img src="https://api.gitlytics.dev/api/badge/tech.svg?slug=python&style=icon_label_value&label=Core&value=Python+3.11%2B&theme=gitlytics-dark&variant=clay" alt="Python" />
  <img src="https://api.gitlytics.dev/api/badge/tech.svg?slug=fastapi&style=icon_label_value&label=API&value=FastAPI&theme=gitlytics-dark&variant=clay" alt="FastAPI" />
  <img src="https://api.gitlytics.dev/api/badge/tech.svg?slug=react&style=icon_label_value&label=UI&value=React+19&theme=gitlytics-dark&variant=clay" alt="React" />
  <img src="https://api.gitlytics.dev/api/badge/tech.svg?slug=docker&style=icon_label_value&label=DevOps&value=Docker&theme=gitlytics-dark&variant=clay" alt="Docker" />
  <img src="https://api.gitlytics.dev/api/badge/tech.svg?slug=githubactions&style=icon_label_value&label=CI&value=Actions&theme=gitlytics-dark&variant=clay" alt="Actions" />
</div>

<details>
<summary><b>Browse Featured Card Slugs (50 total) & Unified Themes (50 total)</b></summary>

<br/>

| Category | Card Slug | Focus |
| :--- | :--- | :--- |
| **Flagship** | `profile-card` | Avatar, bio, followers, contributions & top languages |
| **Highlights** | `account-highlights` | Top repository, primary language & longevity milestones |
| **Languages** | `language-diversity` | Radial entropy gauge & byte volume breakdown |
| **Cadence** | `weekly-cadence` | 7-day cyclical radar heatmap of commits & reviews |
| **Productivity** | `productive-hours` | Circadian clock of peak coding hours |
| **Velocity** | `commit-velocity` | High-frequency commit trendlines & momentum |
| **Trajectory** | `star-journey` | Milestone progression toward star targets |
| **Reviews** | `review-stats` | PR reviews conducted, turnaround & acceptance rate |
| **Contributions** | `combined-contributions` | Commits, PRs, issues & code reviews combined |
| **Impact** | `open-source-impact` | Ecosystem reach, forks & public issue closure rate |

**Popular `?theme=<name>` values** *(plus 50 visual variants via `?variant=<name>`)*:  
`default` · `gitlytics-dark` · `dracula` · `tokyonight` · `nord` · `obsidian-gold` · `synthwave84` · `cyberpunk` · `catppuccin-mocha` · `gruvbox-dark` · `monokai` · `one-dark` · `solarized-dark` · `matrix` · `rose-pine` · `github-dark` · `github-light` · `material-ocean` · `emerald-dark` · `amber-minimal` · `slate-pro` · `ayu-dark` · `horizon` · `cobalt2` · `night-owl` *(+25 more at [widgets.gitlytics.dev](https://widgets.gitlytics.dev))*

</details>

---

## 📊 Database Schema (24 Daily Metrics)

<details>
<summary><b>View Full Daily CSV / JSON Vault Schema</b></summary>

<br/>

| Column | Type | Description |
| :--- | :--- | :--- |
| `date` | `str` | ISO 8601 date string (`YYYY-MM-DD`) |
| `repository` | `str` | Full GitHub repository name (`owner/repo`) |
| `is_private` | `bool` | Privacy state of the repository |
| `views` | `int` | Total page views recorded on this day |
| `unique_visitors` | `int` | Unique visitors browsing the repository |
| `clones` | `int` | Total git clone operations on this day |
| `unique_cloners` | `int` | Distinct IP / client clone operations |
| `stars` | `int` | Cumulative stargazer snapshot count |
| `forks` | `int` | Cumulative fork count |
| `releases` | `int` | Repository release count snapshot |
| `language` | `str` | Primary programming language |
| `topics` | `str` | JSON array of repository tags and topics |
| `watchers_count` | `int` | Total watcher count |
| `pushed_at` | `str` | Last code push timestamp |
| `created_at` | `str` | Repository creation timestamp |
| `open_issues_count` | `int` | Open issues snapshot |
| `top_referrer` | `str` | Highest-volume external referral domain |
| `top_referrer_views` | `int` | Views attributed to top referrer |
| `top_referrer_uniques` | `int` | Unique visitors attributed to top referrer |
| `_raw_referrers` | `str` | Full JSON breakdown of all referral channels |
| `top_path` | `str` | Most visited repository file/path |
| `top_path_views` | `int` | Views attributed to the top path |
| `top_path_uniques` | `int` | Unique visitors attributed to the top path |
| `_raw_paths` | `str` | Full JSON breakdown of all popular paths |

</details>

---

## 🔗 The Gitlytics Ecosystem

| Project | Role | Link |
| :--- | :--- | :--- |
| **[gitlytics](https://github.com/ameyachopade/gitlytics)** *(this repo)* | Core Python CLI, SDK, offline AST/Git engine, `gitlytics-gate` Action, pre-commit hook & local dashboard | [PyPI](https://pypi.org/project/gitlytics/) |
| **[gitlytics-npm](https://github.com/ameyachopade/gitlytics-npm)** | Zero-dependency Node.js CLI, JS/TS SDK, dual-mode MCP & local dashboard | [npm (`@gitlytics/cli`)](https://www.npmjs.com/package/@gitlytics/cli) |
| **[gitlytics-plugin](https://github.com/ameyachopade/gitlytics-plugin)** | Official Antigravity plugin, MCP configs & 7 Agent Skills | [skills.sh](https://skills.sh/ameyachopade/gitlytics-plugin) |
| **[gitlytics-github-traffic-automation](https://github.com/ameyachopade/gitlytics-github-traffic-automation)** | Composite GitHub Action for scheduled CSV traffic backups | [GitHub Action](https://github.com/ameyachopade/gitlytics-github-traffic-automation) |
| **Gitlytics Portfolio** | Verified developer proof-of-work dossiers across GitHub, 12 coding platforms & PDF export | [portfolio.gitlytics.dev](https://portfolio.gitlytics.dev) |
| **Gitlytics Cloud Workspace** | Code Guard, Security Deep Scan, Triage Inbox, and hosted workspace | [dashboard.gitlytics.dev](https://dashboard.gitlytics.dev) |
| **Gitlytics API & MCP** | 50-card / 200-logo SVG engine, `used_by.svg` & `openssf.svg`, Streamable HTTP MCP (`/mcp-oauth`, `/mcp`) | [api.gitlytics.dev](https://api.gitlytics.dev) |
| **Web, Docs & Blog** | Official Homepage, Documentation Hub, Engineering Blog & Changelog | [gitlytics.dev](https://gitlytics.dev) · [docs](https://docs.gitlytics.dev) · [blog](https://blog.gitlytics.dev) · [changelog](https://gitlytics.dev/changelog) |

---

## 🤝 Contributing, Security & License

- **Contributing** - [`CONTRIBUTING.md`](CONTRIBUTING.md) for local setup, test suites, and PR guidelines.
- **Security** - [`SECURITY.md`](SECURITY.md) for loopback defaults, token hygiene, and private disclosure.
- **License** - **Apache License 2.0 + Commons Clause v1.0**. See [`LICENSE`](LICENSE) for full details.

<div align="center">

<sub>If Gitlytics saves your traffic history or sharpens your code reviews, consider leaving a <b>⭐ Star on <a href="https://github.com/ameyachopade/gitlytics">GitHub</a></b>.</sub>

</div>
