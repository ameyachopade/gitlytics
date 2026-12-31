<div align="center">

<img src="https://raw.githubusercontent.com/ameyachopade/gitlytics/main/assets/logo.png" alt="Gitlytics Logo" width="140" />

# Gitlytics

### Git Intelligence for Teams & AI Agents

Pure-Git AST architecture audits, PR risk gates, 365+ day traffic vaults, local React dashboard, and stdio MCP server - plus hosted Code Guard, Security Deep Scan, Triage Inbox, and live SVG cards.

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
pip install gitlytics                # Core CLI, AST intelligence & Python SDK
pip install "gitlytics[dashboard]"   # Adds the local React + FastAPI web studio
pip install "gitlytics[mcp]"         # Optional extra marker for local stdio MCP
pipx install gitlytics               # Isolated global CLI install (macOS / Linux / Windows)
uvx gitlytics analyze .              # Ephemeral zero-install offline run
```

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
        CLI["gitlytics CLI<br/>analyze · gate · release-check<br/>fetch · sync · stars · coverage"]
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
        APP["dashboard.gitlytics.dev<br/>Code Guard · Deep Scan<br/>Triage Inbox · Cloud AST"]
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

The PyPI wheel (`gitlytics`) is strictly focused on **local intelligence, telemetry archiving, the Python SDK, the local dashboard, and stdio MCP** - it does **not** bundle the cloud scanners or the SVG card renderer.

| Capability | Where It Runs | Token / Auth |
| :--- | :--- | :--- |
| `analyze`, `gate`, `release-check` (AST, cycles, DORA, CODEOWNERS, Agent Readiness) | **Local (`gitlytics`)** | None - 100% offline |
| `fetch`, `sync`, `stars`, `doctor`, `report` (traffic CSV vaults & cron sync) | **Local (`gitlytics`)** | GitHub PAT |
| `coverage upload` (compact LCOV / Cobertura ≤ 50 KB) | **Local / CI (`gitlytics`)** | Zero-secret GitHub Actions OIDC |
| `dashboard` (local React + FastAPI studio on `127.0.0.1`) | **Local (`gitlytics[dashboard]`)** | User-supplied PAT |
| `mcp` (offline CSV vault + local SDK over stdio) | **Local (`gitlytics[mcp]`)** | Optional PAT for live calls |
| **Code Guard** (PR reviewer, blast radius, live traces, Fix PRs / direct commits) | **Cloud** (`dashboard.gitlytics.dev`) | GitHub / Google OAuth |
| **Security Deep Scan & Delta Scan** (91-CWE SAST, secrets, OSV.dev, OpenSSF gates) | **Cloud** (`dashboard.gitlytics.dev`) | GitHub / Google OAuth |
| **Triage Inbox** (high-risk PR filter, 1-click assignment, DORA metrics) | **Cloud** (`dashboard.gitlytics.dev`) | GitHub / Google OAuth |
| **Remote MCP** (12 canonical tools, 5 toolsets, 4 MCP Apps, OAuth 2.1 + PKCE) | **Cloud** (`api.gitlytics.dev/mcp-oauth`) | OAuth 2.1 or `Bearer glt_live_...` |
| **50 SVG/PNG Profile Cards, 200 Tech Badges, `used_by.svg`, `openssf.svg`** | **Cloud** (`api.gitlytics.dev`) | Public URLs |

---

## 💻 CLI Reference

| Command | Purpose | Example |
| :--- | :--- | :--- |
| `analyze` | Offline Git & AST audit (Tarjan SCC cycles, God Modules, AI Durability, Agent Readiness, CODEOWNERS, DORA) | `gitlytics analyze .` |
| `audit` | Pure-Git repository audit (supports `--baseline` and `--workspace` rollups) | `gitlytics audit .` |
| `hook` | Install, remove, or run opt-in local coding-agent hooks (`install`, `remove`, `check`) | `gitlytics hook install` |
| `test-impact` | Deterministic local test-impact suggestions for staged or changed files | `gitlytics test-impact --staged` |
| `gate` | Behavioral + architectural PR risk gate with JSON or SARIF 2.1.0 output | `gitlytics gate --base-ref origin/main --mode blocking --sarif-out gitlytics.sarif` |
| `release-check` | Pre-release readiness & 5-language AST exported-symbol breaking change check | `gitlytics release-check --since-tag v1.0.0 --json` |
| `coverage upload` | Upload compact LCOV / Cobertura coverage summary (≤ 50 KB) via OIDC | `gitlytics coverage upload coverage.xml --repo owner/repo` |
| `fetch` | Pull live GitHub traffic and render ASCII tables (filter with `--metrics`) | `gitlytics fetch --token "$GITHUB_TOKEN" --metrics views clones --print-table` |
| `sync` | Deduplicate and archive daily snapshots to local CSV / JSON (supports `--schedule-cron`) | `gitlytics sync --token "$GITHUB_TOKEN" --data-dir ./data --schedule-cron "0 23 * * *"` |
| `stars` | Retrieve cumulative stargazer trajectory for any repository | `gitlytics stars owner/repo --token "$GITHUB_TOKEN"` |
| `report` | Generate consolidated summary reports from local vaults | `gitlytics report --data-dir ./data` |
| `doctor` | Validate environment, token scopes, coding-agent setup (`--agents --mcp --hooks --offline`), and local vault health | `gitlytics doctor --offline --agents --mcp --hooks` |
| `init` | Reversible, digest-verified coding-agent MCP setup (`--dry-run`, `--apply`, `--uninstall`) | `gitlytics init --agent cursor --scope project --mode local --dry-run` |
| `context` | Build a bounded offline context packet (`explain-risk`, `changes`, `hotspots`, `ownership`, `coupling`, `compare`, `summary`) | `gitlytics context --staged --budget 4000 --json` |
| `workspace` | Register and analyze explicit local repository roots offline (`init`, `list`, `analyze`, `report`) | `gitlytics workspace analyze --days 30 --json` |
| `vault` | Inspect, back up, restore, import, export, repair, or migrate local CSV vaults (preview by default) | `gitlytics vault status --data-dir ./data --json` |
| `dashboard` | Serve the local React + FastAPI web studio (`127.0.0.1` by default) or offline `--terminal` view | `gitlytics dashboard --terminal` |
| `mcp` | Launch the local stdio MCP server or run offline diagnostics (`check`, `list-tools`, `capabilities`, `diagnose`) | `gitlytics mcp check --json` |
| `setup` | Detect coding agents and configure Gitlytics MCP safely (alias `install-mcp`, supports `--uninstall`) | `gitlytics setup --uninstall` |

### Offline Intelligence Modules

Every module under `gitlytics.intelligence` inspects your checked-out `.git` history and AST without network access:

- **AST Architecture (`architecture.py`)** - Tarjan SCC cyclic dependency detection, God Modules, monorepo import graphs, deterministic Mermaid `.mmd` exports, and `.gitlytics.yml` guardrails (`deny_new_cycles`, `forbidden_imports`).
- **AI Code Durability (`ai_durability.py`)** - 3-cohort rework and diff durability signals on recent edits to catch fragile code paths early.
- **Agent Readiness (`agent_readiness.py`)** - 0-100 score across `AGENTS.md`, instruction files, setup workflows, `.gitlytics.yml`, `llms.txt`, and cycle/CI hygiene.
- **CODEOWNERS & Ownership (`codeowners.py`)** - Ownership drift, bus-factor concentration, and active reviewer suggestions.
- **DORA Delivery Metrics (`dora.py`)** - Deployment frequency, lead time, rework rate, change-failure signals, and recovery cadence derived from history and releases.
- **Hotspot Review Signals** - Frequently changed files with contributor shares and review rationale *(signals, not defect claims)*.

> **Output contract:** data tables and success summaries write to **stdout**; all errors and warnings write to **stderr**. Exit codes: `0` success, `1` runtime/upstream error, `2` invalid input - safe for piping (`gitlytics fetch ... > out.csv`).  
> **Dashboard security:** binds to `127.0.0.1` by default, never auto-promotes ambient `GITHUB_TOKEN`, and requires explicit `--public-bind` for non-loopback interfaces (disabling pre-loaded tokens). See [`SECURITY.md`](SECURITY.md).

---

## 🛡️ GitHub Action & Pre-Commit

### Reusable PR Risk Gate (`gitlytics-gate`)

Run directly in GitHub Actions without installing a GitHub App or storing extra secrets - supports sticky PR comments, SARIF 2.1.0 Code Scanning uploads, and zero-secret OIDC coverage uploads:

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

### Pre-Commit Hook

Add the local staged risk gate to `.pre-commit-config.yaml`:

```yaml
repos:
  - repo: https://github.com/ameyachopade/gitlytics
    rev: main
    hooks:
      - id: gitlytics-risk-gate
```

---

## 🐍 Python SDK

Embed Gitlytics directly in scripts, notebooks, or internal data pipelines (heavy dependencies are lazily imported on first access):

```python
import gitlytics

# 1. Fetch traffic as a pandas DataFrame, timeseries dict, or summary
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
```

<details>
<summary><b>Typed Exceptions Exported from <code>gitlytics</code></b></summary>

<br/>

- `GitHubAPIError` - upstream GitHub API error
- `GitHubRateLimitError` - rate-limit quota exhausted
- `NoTrafficDataError` - no traffic records available for the target window
- `StarHistoryFetchError` - failure while retrieving star history
- `StargazersRestrictedError` - stargazer endpoint restricted by repo/token permissions
- `TokenExpiredError` - invalid or expired GitHub token

</details>

---

## 🔌 MCP Server & AI Agents

Connect **Antigravity**, **Claude Code**, **Cursor**, **Windsurf**, **VS Code**, **Codex**, and **OpenCode** via Streamable HTTP (`2025-03-26`) or local stdio.

### Hosted Cloud MCP

| Endpoint | Auth Mode | Capabilities |
| :--- | :--- | :--- |
| **`https://api.gitlytics.dev/mcp-oauth`** | 1-click OAuth 2.1 + PKCE | All 12 canonical forge-agnostic tools, 5 toolsets, 4 MCP Apps, 4 `gitlytics:*` prompts & 3 repo resource templates |
| **`https://api.gitlytics.dev/mcp`** | Zero-login public *(or optional `Bearer glt_live_...`)* | 5 public tools immediately; all 12 tools + 4 MCP Apps with a scoped API key from [Integrations](https://dashboard.gitlytics.dev/integrations) |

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
# Python stdio MCP (CSV vault queries work offline without a token)
pip install "gitlytics[mcp]"
gitlytics mcp --data-dir ./data

# Or Node.js zero-dependency companion
npx -y @gitlytics/cli mcp --mode local --data-dir ./data

# Install the 4 official Vercel Agent Skills globally
npx skills add ameyachopade/gitlytics-plugin -g
```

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
  <img src="https://api.gitlytics.dev/api/badge/tech.svg?slug=python&style=icon_label_value&label=Core&value=Python+3.12&color=3776AB" alt="Python" />
  <img src="https://api.gitlytics.dev/api/badge/tech.svg?slug=fastapi&style=icon_label_value&label=API&value=FastAPI&color=009688" alt="FastAPI" />
  <img src="https://api.gitlytics.dev/api/badge/tech.svg?slug=react&style=icon_label_value&label=UI&value=React+19&color=61DAFB" alt="React" />
  <img src="https://api.gitlytics.dev/api/badge/tech.svg?slug=docker&style=icon_label_value&label=DevOps&value=Docker&color=2496ED" alt="Docker" />
  <img src="https://api.gitlytics.dev/api/badge/tech.svg?slug=githubactions&style=icon_label_value&label=CI&value=Actions&color=2088FF" alt="Actions" />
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
| **[gitlytics-plugin](https://github.com/ameyachopade/gitlytics-plugin)** | Official Antigravity plugin, MCP configs & 4 Vercel Agent Skills | [skills.sh](https://skills.sh/ameyachopade/gitlytics-plugin) |
| **[gitlytics-github-traffic-automation](https://github.com/ameyachopade/gitlytics-github-traffic-automation)** | Composite GitHub Action for scheduled CSV traffic backups | [GitHub Action](https://github.com/ameyachopade/gitlytics-github-traffic-automation) |
| **Gitlytics Portfolio** | Verified developer proof-of-work dossiers across GitHub, 12 coding platforms & PDF export | [portfolio.gitlytics.dev](https://portfolio.gitlytics.dev) |
| **Gitlytics Cloud Workspace** | Code Guard, Security Deep Scan, Triage Inbox, Alerts (Discord / Email / HMAC Webhooks) & Org Command Center | [dashboard.gitlytics.dev](https://dashboard.gitlytics.dev) |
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
