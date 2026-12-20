<div align="center">

<img src="https://raw.githubusercontent.com/ameyachopade/gitlytics/main/assets/logo.png" alt="Gitlytics Logo" width="140" />

# Gitlytics
### Code Intelligence, Security Scanning, Code Guard, AST Architecture, MCP & Developer Analytics

[![Python](https://api.gitlytics.dev/api/badge/tech.svg?slug=python&style=icon_label_value&label=Python&value=3.11%2B&theme=gitlytics-dark&variant=clay)](https://www.python.org/) <!-- Python-3.11+ -->
[![FastAPI](https://api.gitlytics.dev/api/badge/tech.svg?slug=fastapi&style=icon_label_value&label=Backend&value=FastAPI&theme=gitlytics-dark&variant=clay)](https://fastapi.tiangolo.com/)
[![React](https://api.gitlytics.dev/api/badge/tech.svg?slug=react&style=icon_label_value&label=Frontend&value=React+19&theme=gitlytics-dark&variant=clay)](https://react.dev/)
[![GitHub Action](https://api.gitlytics.dev/api/badge/tech.svg?slug=githubactions&style=icon_label_value&label=Action&value=CI+Automation&theme=gitlytics-dark&variant=clay)](https://github.com/ameyachopade/gitlytics-github-traffic-automation)

<br/>

**Code Intelligence & Engineering Platform for Teams & AI Agents.**  
Run 100% offline pure-Git audits and multi-language AST risk gates (`gitlytics analyze .`, `gitlytics gate`), review and auto-fix PRs with **Code Guard**, scan for 91-CWE SAST & supply-chain vulnerabilities with **Security Deep Scan**, triage PRs and issues in **Triage Inbox**, serve live engineering context over **MCP**, and archive long-term repository telemetry.

> **What ships in the `pip install gitlytics` wheel:** the CLI (`analyze`, `gate`, `release-check`, `coverage`, `fetch`, `sync`, `doctor`, `report`, `stars`, `dashboard`, `mcp`), the Python SDK, and the unified local React dashboard. Cloud workspace features (**Code Guard**, **Security Deep Scan & Delta Scan**, **Triage Inbox**, **Cloud AST**) and the **hosted SVG and 2x PNG profile cards, charts, and tech-badge renderer** run as hosted services at [`dashboard.gitlytics.dev`](https://dashboard.gitlytics.dev) and [`api.gitlytics.dev`](https://api.gitlytics.dev) - the wheel does not contain a card generator. See [The Gitlytics Ecosystem](#-the-gitlytics-ecosystem).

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

</div>

---

## ⚡ Highlights at a Glance

| Feature | Description |
| :--- | :--- |
| **🔐 Code Guard, Deep Scan & Triage (Cloud)** | In the hosted workspace at [`dashboard.gitlytics.dev`](https://dashboard.gitlytics.dev): **Code Guard** AI reviewer with blast radius & 1-click Fix PRs, **Security Deep Scan & Delta Scan** (91-CWE SAST, secrets, OSV.dev + Dependabot, AST reachability, SARIF export, Save Learning, optional BYOK AI review), and **Triage Inbox** with DORA metrics. |
| **🛡️ PR Risk Gate & Release Check** | Run `gitlytics gate` (SARIF 2.1.0 + sticky PR comments), `gitlytics release-check` (5-language AST breaking changes), and `gitlytics coverage upload` (zero-secret OIDC <= 50 KB) locally or in CI. |
| **🧩 Offline AST & Engineering Intelligence** | Pure-Git offline analysis for cyclic dependencies (Tarjan SCC), God Modules, Mermaid `.mmd` graphs, AI Code Durability, Agent Readiness, CODEOWNERS drift, and DORA metrics. |
| **🤖 AI Health Scorecards & Alerts** | 4-pillar health diagnostics with Measured vs AI Synthesis provenance, plus Discord, Email Weekly Monday Brief, and Signed Outbound Webhooks (`X-Gitlytics-Signature-256`). |
| **🔌 MCP Server & Agent Skills** | Connect AI agents via 1-click OAuth ([`api.gitlytics.dev/mcp-oauth`](https://api.gitlytics.dev/mcp-oauth)), zero-login public mode ([`api.gitlytics.dev/mcp`](https://api.gitlytics.dev/mcp)), offline stdio (`gitlytics mcp`), or 4 skills via `npx skills add ameyachopade/gitlytics-plugin -g`. |
| **📈 Long-Term Telemetry & CSV Vaults** | Automatically snapshot, deduplicate, and archive repository views, clones, referrers, paths, stars, and releases into portable CSV vaults or cloud storage indefinitely. |
| **🎨 Hosted SVG Cards & Ecosystem Badges** | The hosted service at [`api.gitlytics.dev`](https://api.gitlytics.dev) renders 50 profile-card slugs in 50 unified themes across 50 visual styles, 200 tech-logo capsules, plus live `used_by.svg` (ecosyste.ms) and `openssf.svg` (deps.dev) repo badges. Not part of the pip package. |

---

## 🎨 Hosted Profile Cards & Widgets

> **Hosted service, not the pip package.** The card and logo renderer below is served by the Gitlytics cloud API at [`api.gitlytics.dev`](https://api.gitlytics.dev). The `gitlytics` wheel you install from PyPI contains the traffic CLI, the Python SDK and the local dashboard - it does **not** contain an SVG card generator. Install the package for traffic analytics; embed the hosted URLs for cards.

Elevate your GitHub profile README with the Gitlytics hosted native, dynamic vector SVG rendering engine. All cards feature crisp typography, custom vector squircle icons, subtle gradient accents, and real-time GitHub GraphQL data.

### 🖼️ Featured Card Previews

<div align="center">

**👤 Flagship Developer Profile Card** (`default` - Obsidian Slate)  
<sub>Avatar, bio, verified status, 4 metric squircles & top languages bar</sub>

<img src="https://api.gitlytics.dev/api/cards/profile-card/demo.svg?theme=default&v=3" alt="Developer Profile Card" width="720" />

<br/>

**⭐ Account Highlights** (`tokyonight` - Tokyo Night)  
<sub>Top repository, primary language share, peak year & longevity badge</sub>

<img src="https://api.gitlytics.dev/api/cards/account-highlights/demo.svg?theme=tokyonight&v=3" alt="Account Highlights" width="720" />

<br/>

**📊 Language Diversity Index** (`dracula` - Dracula)  
<sub>Language diversity score, primary share, byte volume & stack breadth</sub>

<img src="https://api.gitlytics.dev/api/cards/language-diversity/demo.svg?theme=dracula&v=3" alt="Language Diversity" width="720" />

<br/>

**📈 All Contributions** (`nord` - Nord)  
<sub>Commits, pull requests, issues & code reviews combined</sub>

<img src="https://api.gitlytics.dev/api/cards/combined-contributions/demo.svg?theme=nord&v=3" alt="All Contributions" width="720" />

</div>

### 🚀 Instant Markdown Embed

Add any card to your GitHub `README.md` with a single line of Markdown:

```markdown
<!-- Replace 'yourusername' and choose your preferred theme -->
![Gitlytics Profile](https://api.gitlytics.dev/api/cards/profile-card/yourusername.svg?theme=obsidian-gold)
```

<details>
<summary><b>🔍 View All 50 Card Slugs (hosted service)</b></summary>

<br/>

| Category | Card Slug | Focus & Visual Hierarchy |
| :--- | :--- | :--- |
| **Flagship** | `profile-card` | Complete overview: Avatar, bio, followers, contributions, languages. |
| **Highlights** | `account-highlights` | Most active repo, primary language, account longevity milestones. |
| **Languages** | `language-diversity` | Radial language entropy score gauge + byte volume breakdowns. |
| **Cadence** | `weekly-cadence` | 7-day cyclical radar heatmap of commit & review activity. |
| **Productivity** | `productive-hours` | Circadian clock visualization showing peak coding hours. |
| **Velocity** | `commit-velocity` | High-frequency commit trendlines, averages, and momentum. |
| **Trajectory** | `star-journey` | Milestone progression towards star milestones. |
| **Reviews** | `review-stats` | PR reviews conducted, turnaround latency, and acceptance rate. |
| **Contributions** | `combined-contributions` | Commits, pull requests, issues & code reviews combined. |
| **Impact** | `open-source-impact` | Ecosystem reach, community forks, and public issue closure rate. |

*...and 40 more specialized cards available in the [Interactive Embed Studio](https://widgets.gitlytics.dev).*

</details>

<details>
<summary><b>🎨 Explore 50 Unified Color Themes</b></summary>

<br/>

Supported theme values via `?theme=<name>` (plus 50 visual variants via `?variant=<name>`):

`default` • `gitlytics-dark` • `dracula` • `tokyonight` • `nord` • `obsidian-gold` • `synthwave84` • `cyberpunk` • `catppuccin-mocha` • `gruvbox-dark` • `monokai` • `one-dark` • `solarized-dark` • `matrix` • `rose-pine` • `github-dark` • `github-light` • `material-ocean` • `emerald-dark` • `amber-minimal` • `slate-pro` • `ayu-dark` • `horizon` • `shades-of-purple` • `cobalt2` • `night-owl` • `palenight` • `laserwave` • `oceanic-next` • `dimmed` • `high-contrast` *(and 19 more in the [Embed Studio](https://widgets.gitlytics.dev))*

</details>

---

### 🏷️ Hosted Multi-Source Tech Badges & Concept Capsules

> Served by the hosted service at [`api.gitlytics.dev`](https://api.gitlytics.dev) - 200 verified tech logos plus custom text-only capsules. Not part of the pip package.

Generate clean capsule badges for your tech stack. Supports official brand logos plus **custom text-only capsules** for advanced concepts:

```markdown
<!-- Official brand logo capsule -->
![FastAPI](https://api.gitlytics.dev/api/badge/tech.svg?slug=fastapi&style=icon_label_value&label=Backend&value=FastAPI&color=009688)

<!-- Custom text-only concept capsule -->
![LLM Arch](https://api.gitlytics.dev/api/badge/tech.svg?slug=rag&style=icon_label_value&label=Arch&value=RAG%2BGraph&label_color=7c3aed&value_color=7c3aed)

<!-- Live ecosystem badges: ecosyste.ms dependents & deps.dev OpenSSF Scorecard -->
![Used By](https://api.gitlytics.dev/api/badge/owner/repo/used_by.svg?theme=gitlytics-dark&variant=clay)
![OpenSSF Scorecard](https://api.gitlytics.dev/api/badge/owner/repo/openssf.svg?theme=gitlytics-dark&variant=clay)
```

<div align="center">
  <img src="https://api.gitlytics.dev/api/badge/tech.svg?slug=python&style=icon_label_value&label=Core&value=Python+3.12&color=3776AB" alt="Python Badge" />
  <img src="https://api.gitlytics.dev/api/badge/tech.svg?slug=fastapi&style=icon_label_value&label=API&value=FastAPI&color=009688" alt="FastAPI Badge" />
  <img src="https://api.gitlytics.dev/api/badge/tech.svg?slug=react&style=icon_label_value&label=UI&value=React+19&color=61DAFB" alt="React Badge" />
  <img src="https://api.gitlytics.dev/api/badge/tech.svg?slug=docker&style=icon_label_value&label=DevOps&value=Docker&color=2496ED" alt="Docker Badge" />
  <img src="https://api.gitlytics.dev/api/badge/tech.svg?slug=githubactions&style=icon_label_value&label=CI&value=Actions&color=2088FF" alt="Actions Badge" />
</div>

---

## 🔄 How the Platform & Sync Engine Work

Gitlytics combines local offline `.git` / AST intelligence (`gitlytics analyze .`, `gitlytics gate`, `gitlytics release-check`) with automated repository telemetry archiving (`gitlytics sync`) and hosted cloud workflows (**Code Guard**, **Security Deep Scan & Delta Scan**, **Triage Inbox**, **MCP Server**, **Embed Studio**, and **Developer Portfolio**).

### ⚡ Automated Telemetry Archiving:
Use our companion GitHub Action to continuously snapshot and archive repository metrics on a weekly schedule:

👉 **[Deploy the Gitlytics GitHub Traffic Automation Action](https://github.com/ameyachopade/gitlytics-github-traffic-automation)**

---

## 📦 Installation

```bash
# Core CLI and Python Analytics Engine
pip install gitlytics

# Full Package (Includes React Dashboard Web Server)
pip install "gitlytics[dashboard]"

# Optional Local Stdio MCP Extra (for offline CSV vaults + SDK access from AI agents)
pip install "gitlytics[mcp]"
```

---

## 💻 CLI Quick Reference

```bash
# 1. Fetch live repository traffic and display formatted ASCII tables
gitlytics fetch --token "ghp_your_token" --print-table

# 2. Filter specific metrics (e.g., views, clones, referrers)
gitlytics fetch --token "ghp_your_token" --metrics views clones

# 3. Synchronize snapshots into local database
gitlytics sync --token "ghp_your_token" --data-dir "./data"

# 4. Schedule automatic sync as a background cron job (e.g. daily at 11 PM)
gitlytics sync --token "ghp_your_token" --data-dir "./data" --schedule-cron "0 23 * * *"

# 5. Launch the React + FastAPI web analytics studio (loopback 127.0.0.1 by default)
gitlytics dashboard

# 5b. Bind to a non-loopback interface (requires explicit --public-bind; disables pre-loaded tokens)
gitlytics dashboard --host 0.0.0.0 --public-bind

# 6. Retrieve cumulative stargazer trajectory for a repository
gitlytics stars owner/repo --token "ghp_your_token"

# 7. Start the local stdio MCP server (reads GITLYTICS_TOKEN from env; CSV vault works offline)
gitlytics mcp --data-dir "./data"

# 8. Run local or CI PR behavioral + architecture risk gate (zero token required)
gitlytics gate --staged --mode advisory --json
gitlytics gate --base-ref origin/main --mode blocking --sarif-out gitlytics.sarif

# 9. Check pre-release readiness & 5-language AST exported-symbol breaking changes
gitlytics release-check --since-tag v1.0.0 --json

# 10. Upload compact LCOV / Cobertura coverage summary (<= 50 KB) via zero-secret GitHub Actions OIDC
gitlytics coverage upload coverage.xml --repo owner/repo
```

### Offline Local Git Intelligence & AST Architecture

The local CLI (`gitlytics analyze .`, `gitlytics gate`, `gitlytics release-check`), `analyze_local_repo` MCP tool, and dashboard Git tab inspect the checked-out repository without a GitHub token or network calls:

- **AST Architecture (`architecture.py`)**: Detects cyclic dependencies via Tarjan SCC, identifies God Modules, builds monorepo import graphs, exports deterministic Mermaid `.mmd` diagrams, and enforces declarative `.gitlytics.yml` guardrails including `deny_new_cycles` and `forbidden_imports`.
- **AI Code Durability (`ai_durability.py`)**: Tracks short-term rework and churn durability on recent edits to flag fragile code paths early.
- **Agent Readiness (`agent_readiness.py`)**: Scores repository readiness (0-100) for AI coding agents across `AGENTS.md`, instruction files, setup workflows, `.gitlytics.yml`, `llms.txt`, and cycle/CI hygiene.
- **CODEOWNERS & Ownership (`codeowners.py`)**: Detects CODEOWNERS drift, bus-factor concentration, and suggests active human reviewers.
- **DORA Delivery Metrics (`dora.py`)**: Computes deployment frequency, lead time, change failure signals, and recovery cadence from repository history and releases.
- **Hotspot Review Signals**: Returns frequently changed files with contributor shares, recent commits per file, and a short explanation of why a file may deserve review (review signals, not claims that a file is defective).

### Reusable GitHub Action (`gitlytics-gate`) & Pre-Commit Hook

Run the zero-write-app PR Risk Gate directly in GitHub Actions without installing a GitHub App or storing extra secrets (supports sticky PR comments, SARIF 2.1.0 Code Scanning upload, and zero-secret OIDC coverage upload):

```yaml
- uses: ameyachopade/gitlytics/gate@main
  with:
    mode: advisory        # or blocking
    upload-sarif: "true"  # requires permissions: security-events: write
    coverage-file: lcov.info
```

Or add the local staged risk gate to `.pre-commit-config.yaml` (backed by `.pre-commit-hooks.yaml`):

```yaml
repos:
  - repo: https://github.com/ameyachopade/gitlytics
    rev: main
    hooks:
      - id: gitlytics-risk-gate
```

> **CLI output contract:** the traffic table and the success summary go to **stdout**; every error and warning goes to **stderr**. Exit codes are meaningful - `0` success, `1` runtime/upstream failure, `2` bad input - so `gitlytics fetch ... > out.csv` never mixes diagnostics into your data.
> **Dashboard security:** `gitlytics dashboard` binds to `127.0.0.1` by default, does not promote ambient `GITHUB_TOKEN` automatically, and disables `--token`/`GITLYTICS_TOKEN` on `--public-bind` so remote users must authenticate with their own token. See [`SECURITY.md`](SECURITY.md) for details.

---

## 🐍 Native Python SDK

Incorporate Gitlytics directly into custom pipelines, Jupyter notebooks, or scheduled scripts:

```python
import gitlytics

# 1. Fetch traffic data as a pandas DataFrame or timeseries dict
df = gitlytics.fetch_traffic(
    token="ghp_your_token",
    return_format="dataframe"  # Options: "dataframe", "timeseries", "summary"
)

# 2. Sync snapshots and export consolidated dashboard JSON
gitlytics.sync(
    token="ghp_your_token",
    data_dir="./data",
    export_json="./data/export.json"
)

# 3. Query historical cumulative star trajectory
star_points = gitlytics.fetch_star_history(
    owner="ameyachopade",
    repo="gitlytics",
    token="ghp_your_token"
)

# 4. Programmatically serve the web studio on loopback with a pre-loaded token
gitlytics.serve_dashboard(
    host="127.0.0.1",
    port=8080,
    token="ghp_your_token",
    data_dir="./data"
)
```

---

## 🔌 MCP Server & AI Agents

Connect **Antigravity**, **Claude Code**, **Cursor**, **Windsurf**, **VS Code**, **Codex**, and **OpenCode** directly to Gitlytics via the Model Context Protocol (`2025-03-26` Streamable HTTP) or local offline stdio.

### 1. Hosted Cloud MCP (Zero Local Install)

| Endpoint | Auth Mode | Tools Unlocked |
| :--- | :--- | :--- |
| **`https://api.gitlytics.dev/mcp-oauth`** | 1-click OAuth 2.1 + PKCE sign-in in IDEs | All 10 canonical forge-agnostic tools (5 public + 5 authenticated workspace, risk gate, health & portfolio tools), 4 MCP Apps, 4 `gitlytics:*` workflow prompts, and 3 repo resource templates |
| **`https://api.gitlytics.dev/mcp`** | Zero-login public mode (or optional `Bearer glt_live_...` API key for CI/CD) | 5 public tools immediately with zero login; all 10 canonical tools + 4 MCP Apps when signed in via scoped API key from [dashboard.gitlytics.dev/integrations](https://dashboard.gitlytics.dev/integrations) |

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

### 2. Local Offline Stdio MCP (Ships in This Package)

Query local `traffic_*.csv` archives and run `fetch`/`sync`/`stars`/`build_widget_embed` without touching Gitlytics Cloud:

```bash
pip install "gitlytics[mcp]"
export GITLYTICS_TOKEN="ghp_your_token"   # optional for offline CSV queries
gitlytics mcp --data-dir ./data
```

Using Node.js instead? Run the zero-dependency companion: `npx -y @gitlytics/cli mcp --mode local --data-dir ./data`.

### 3. Install Official Agent Skills (`skills.sh`)

```bash
npx skills add ameyachopade/gitlytics-plugin -g
```

See the [MCP & AI Agents Docs](https://docs.gitlytics.dev/mcp) for full client configs and tool schemas.

---

## 📊 Database Schema (24 Daily Metrics)

Gitlytics stores normalized daily records in local CSV files or cloud storage:

| Column | Type | Description |
| :--- | :--- | :--- |
| `date` | `str` | ISO 8601 date string (`YYYY-MM-DD`). |
| `repository` | `str` | Full GitHub repository name (`owner/repo`). |
| `is_private` | `bool` | Privacy state of the repository. |
| `views` | `int` | Total page views recorded on this day. |
| `unique_visitors` | `int` | Unique visitors browsing the repository. |
| `clones` | `int` | Total git clone operations on this day. |
| `unique_cloners` | `int` | Distinct IP / client clone operations. |
| `stars` | `int` | Total cumulative stargazer snapshot count. |
| `forks` | `int` | Total cumulative fork count. |
| `releases` | `int` | Total repository release count snapshot. |
| `language` | `str` | Primary programming language. |
| `topics` | `str` | JSON array of repository tags and topics. |
| `watchers_count` | `int` | Total watcher count. |
| `pushed_at` | `str` | Last code push timestamp. |
| `created_at` | `str` | Repository creation timestamp. |
| `open_issues_count` | `int` | Total open issues snapshot. |
| `top_referrer` | `str` | Highest-volume external referral domain. |
| `top_referrer_views` | `int` | Total views attributed to top referrer. |
| `top_referrer_uniques` | `int` | Unique visitors attributed to top referrer. |
| `_raw_referrers` | `str` | Complete JSON breakdown of all referral channels. |
| `top_path` | `str` | Most frequently visited repository file/path. |
| `top_path_views` | `int` | Views attributed to the top path. |
| `top_path_uniques` | `int` | Unique visitors attributed to the top path. |
| `_raw_paths` | `str` | Complete JSON breakdown of all popular paths. |

---

## 🔗 The Gitlytics Ecosystem

| Project | Role | Link |
| :--- | :--- | :--- |
| **[gitlytics](https://github.com/ameyachopade/gitlytics)** *(this repo)* | Core Python library, CLI (`fetch`, `sync`, `doctor`, `report`, `analyze`, `gate`, `release-check`, `coverage`, `stars`, `dashboard`, `mcp`), reusable `gitlytics-gate` Action, `.pre-commit-hooks.yaml`, and self-hosted local dashboard | [PyPI](https://pypi.org/project/gitlytics/) |
| **[gitlytics-npm](https://github.com/ameyachopade/gitlytics-npm)** | Zero-dependency Node.js CLI, JS/TS SDK, dual-mode MCP & local dashboard | [npm (`@gitlytics/cli`)](https://www.npmjs.com/package/@gitlytics/cli) |
| **[gitlytics-plugin](https://github.com/ameyachopade/gitlytics-plugin)** | Official Antigravity plugin, MCP configs & 4 Vercel Agent Skills | [skills.sh](https://skills.sh/ameyachopade/gitlytics-plugin) |
| **[gitlytics-github-traffic-automation](https://github.com/ameyachopade/gitlytics-github-traffic-automation)** | Composite GitHub Action for automated CSV traffic backups | [GitHub Action](https://github.com/ameyachopade/gitlytics-github-traffic-automation) |
| **Gitlytics Instant Dossier & Collections** | Instant URL-swap repository dossier (`gitlytics.dev/{owner}/{repo}`), 30 live curated OSS collections, and Repo Wrapped | [gitlytics.dev](https://gitlytics.dev) / [Collections](https://dashboard.gitlytics.dev/collections) |
| **Gitlytics Portfolio** | One-stop verified recruiter portfolio across GitHub, 12 coding & AI platforms, packages & Visual PDF export | [portfolio.gitlytics.dev](https://portfolio.gitlytics.dev) |
| **Gitlytics Web & Docs** | Official Homepage, Docs Hub & Engineering Blog | [gitlytics.dev](https://gitlytics.dev) / [docs.gitlytics.dev](https://docs.gitlytics.dev) / [blog.gitlytics.dev](https://blog.gitlytics.dev) |
| **Gitlytics Cloud Dashboard** | Hosted Analytics Dashboard, Org Command Center, Discord / Email Weekly Monday Brief / Signed Outbound Webhooks, Embed Studio & MCP OAuth Consent UI | [dashboard.gitlytics.dev](https://dashboard.gitlytics.dev) |
| **Gitlytics Hosted API & MCP** | 50-card / 200-logo SVG engine, `used_by.svg` & `openssf.svg` badges, & Streamable HTTP MCP server (`/mcp-oauth` & `/mcp`) | [api.gitlytics.dev](https://api.gitlytics.dev) |

---

## 🤝 Contributing, Security & License

- **Contributing**: See [`CONTRIBUTING.md`](CONTRIBUTING.md) for local setup, test commands, and pull request guidelines.
- **Security**: See [`SECURITY.md`](SECURITY.md) for local security controls and private vulnerability reporting.
- **License**: Distributed under **Apache License 2.0 + Commons Clause v1.0**. See [`LICENSE`](LICENSE) for full details.

If Gitlytics has saved your repository data or elevated your profile, please consider giving the repository a **⭐ Star on [GitHub](https://github.com/ameyachopade/gitlytics)** - it helps the project grow!
