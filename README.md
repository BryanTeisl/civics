# CivicPulse

**CivicPulse** is a free, zero-server ($0/month hosting) local government transparency platform built for **everyday residents**, **local businesses**, and **journalists** across Colorado (and architected to expand state-by-state). It aggregates agendas, roll-call votes, council rosters, and plain-English summaries from municipal, county, and school board portals (Legistar, CivicClerk, PrimeGov, eSCRIBE, Granicus, BoardDocs, CivicPlus, Diligent, and municipal web portals) and publishes static JSON shards, GeoJSON boundaries, and RSS feeds to **Cloudflare Pages**—backed by lightweight **Cloudflare Pages Functions + D1** for email alerts, citizen intake, and outreach link tracking.

---

## Architecture & Operating Model

| Layer | Where It Runs | Role |
| :--- | :--- | :--- |
| **Daily Data Pipeline** | Local Windows PC (`scripts/run_daily.ps1` + Ollama `qwen2.5:3b`) | Backs up `core_civic.db`, runs schema migrations, polls active portals (`watch`), extracts PDF/HTML minutes via local Ollama (`work`), normalizes & calibrates QA trust, exports through the dual-layer quarantine gate (`dual_checklist.py`), validates schemas, and optionally pushes `public/` to GitHub. |
| **Multi-Agent Swarm** | Local PC (`civicpulse swarm` / `civicpulse agent`) | SQLite-backed 5-stage onboarding & parity self-healing DAG (`scout` → `adapter` → `roster` + `spatial` → `parity_gate`) with bounded I/O concurrency and a VRAM semaphore (`--max-llm 1`) for local GPU safety. Can pull open citizen requests directly from Cloudflare D1 (`/api/intake`). |
| **Local Ops Console** | Local PC (`scripts/start_ops_console.bat` → `ops_dashboard.py` + `ops_poller.py`) | Local-only operator dashboard and background intake/swarm poller (never deployed to `public/`). |
| **GitHub Actions CI** | GitHub (`.github/workflows/ci.yml`) | Runs `pytest`, verifies `core_civic.db` and `__pycache__/` are never committed, and validates `public/data/` schemas & naming hygiene on every push/PR. |
| **Public Frontend & Edge APIs** | Cloudflare Pages (`public/` + `functions/` + D1 `SUBSCRIBERS_DB`) | Serves the map-first workspace (Leaflet + Turf.js), sharded jurisdiction JSON, downloadable scoring formula, RSS 2.0 feeds, `/api/subscribe` email alerts, `/api/intake` citizen coverage/fix requests, and `/go/<slug>` community redirect tracking. |

> **Important:** Keep your active working repository outside live-syncing OneDrive folders (e.g., `C:\Users\<you>\Documents\civics` or `C:\Projects\civics`) so OneDrive never locks `core_civic.db` or `.git/index`. `scripts/run_daily.ps1` safely copies daily SQLite snapshots to `$env:ONEDRIVE_BACKUP_DIR` (or its default OneDrive backup folder) using SQLite's online `.backup()` API.

---

## Daily Routine & Local Operations

### One-Command Daily Run (Local PC)
```powershell
# Run full daily sync (backup -> migrate -> watch -> work -> normalize -> quarantine export -> validate)
.\scripts\run_daily.ps1

# Run full sync and automatically commit & push public/ to Cloudflare Pages
.\scripts\run_daily.ps1 -Push

# Fast poll & export without running local Ollama extraction
.\scripts\run_daily.ps1 -SkipWork -Push
```

### Schedule Automatically on Windows (Task Scheduler)
1. Open **Task Scheduler** → **Create Basic Task** → Name: `CivicPulse Daily Sync`.
2. Trigger: **Daily** (e.g., `7:00 AM`).
3. Action: **Start a program**
   - Program/script: `powershell.exe`
   - Arguments: `-NoProfile -ExecutionPolicy Bypass -File "C:\Users\bryan\Documents\civics\scripts\run_daily.ps1" -Push`
4. Check **"Run task as soon as possible after a scheduled start is missed"** so updates run automatically whenever the PC wakes up.

### Local Ops Console & Swarm Poller
```powershell
# Launch local swarm & parity reporting dashboard + background intake poller
.\scripts\start_ops_console.bat
```

---

## CLI Quick Reference

```powershell
# Install package and dev tools
pip install -e ".[dev]"

# Initialize / migrate SQLite schema
python -m civicpulse.cli init

# Seed or probe jurisdictions from declarative config
python -m civicpulse.cli seed --file config/jurisdictions/colorado_front_range.json
python -m civicpulse.cli probe --file config/jurisdictions/colorado_front_range.json

# Poll active jurisdictions & extract pending minutes via local Ollama
python -m civicpulse.cli watch
python -m civicpulse.cli work --doc-type minutes --limit 10

# Sync elected council rosters (quarterly cadence-gated by default)
python -m civicpulse.cli sync-rosters

# Run component-scoped local Ollama agents or the multi-agent onboarding/parity swarm
python -m civicpulse.cli agent --component all --dry-run
python -m civicpulse.cli swarm --parity --dry-run
python -m civicpulse.cli swarm --sync-intake --limit 5 --max-llm 1
python -m civicpulse.cli swarm --onboard "Loveland City Council" --state CO --level city

# Normalize DB, calibrate QA trust, export static data, and validate
python scripts/normalize_db.py --db core_civic.db --apply
python scripts/calibrate_qa_trust.py --db core_civic.db --apply
python -m civicpulse.cli export
python -m civicpulse.pipeline.export_enhancements --db core_civic.db --public-dir public
python scripts/validate_exports.py --data-dir public/data

# Run automated test suite & UI integrity check
python -m pytest -v
python scripts/verify_consolidated_ui.py
```

---

## Transparent, Versioned Vote Impactfulness Formula

CivicPulse's 0–100 **Vote Impactfulness** score is 100% deterministic and nonpartisan. The single source of truth lives in `civicpulse/pipeline/scoring_spec.py` and is automatically published on every export to:
- `public/data/scoring_methodology.json` (used by the UI to render the plain-English explanation and alert users if the formula version/checksum changes)
- `public/docs/civicpulse_impact_formula.md` (plain-English downloadable guide with worked examples and changelog)
- `public/docs/civicpulse_impact_formula.json` (machine-readable specification)

---

## Alerts, Citizen Intake & Multi-State Expansion

- **Per-Jurisdiction Email Alerts (`functions/api/subscribe.js`):** Residents and local businesses can subscribe to weekly or before-the-vote email briefings filtered to specific jurisdictions via Cloudflare D1 (`functions/schema.sql`), with 1-click unsubscribe.
- **Citizen Coverage & Fix Requests (`functions/api/intake.js`):** Visitors can request unclaimed towns or flag data errors directly from the UI (`migrations/002_intake_requests.sql`). Requests flow into D1 and can be queued into the local onboarding/repair swarm via `civicpulse swarm --sync-intake`.
- **RSS Feeds (`public/feeds/`):** Every export generates `feeds/all.xml`, per-jurisdiction feeds (`feeds/jur_<slug>.xml`), and per-topic feeds (`feeds/topic_<slug>.xml`) for RSS readers, Slack, Teams, or Zapier.
- **State Expansion:** CivicPulse currently focuses on **Colorado**, with statewide Census TIGERweb territories mapped and out-of-scope test entries archived cleanly. To expand to a new state, copy `config/jurisdictions/TEMPLATE_state.json` to `config/jurisdictions/<state>.json` and run:
  ```powershell
  python -m civicpulse.cli seed --file config/jurisdictions/<state>.json
  ```

---

## Active Utility Scripts (`scripts/`)

| Script | Purpose |
| :--- | :--- |
| `scripts/run_daily.ps1` | End-to-end daily local pipeline runner with SQLite backup, quarantine gate, and optional Git push. |
| `scripts/start_ops_console.bat` | Launches `ops_dashboard.py` and `ops_poller.py` locally. |
| `scripts/ops_dashboard.py` / `scripts/ops_poller.py` | Local operator dashboard and automated intake/swarm poller. |
| `scripts/normalize_db.py` | Idempotent SQLite normalization for levels, outcomes, topics, impact scores, and QA status. |
| `scripts/calibrate_qa_trust.py` | Calibrates QA verification tiers and removes false-positive QA warnings. |
| `scripts/reconcile_qa.py` | Reconciles variant vote labels and audits remaining `flagged` / `needs_review` events. |
| `scripts/validate_exports.py` | Validates exported `public/data/` JSON schemas and naming hygiene (also runs in CI). |
| `scripts/verify_consolidated_ui.py` | Checks HTML tag balance and JS syntax sanity on `public/index.html` and `public/js/civicpulse_app.js`. |
| `scripts/sync_colorado_territories.py` | Syncs Colorado municipal, county, and school district boundary polygons from Census TIGERweb. |
| `scripts/enrich_contacts.py` / `scripts/enrich_bill_summaries.py` | Enriches official rep contacts and detailed high-impact bill summaries. |
| `scripts/cleanup_hygiene.py` | Pre-expansion DB/export hygiene cleanup utility. |
| `scripts/configure_growth.py` / `scripts/configure_site_growth.py` | Configures Cloudflare Web Analytics, digest URLs, and voluntary support links. |
| `scripts/probe_colorado_80pct.py` | Benchmarks population coverage across Colorado's largest municipalities. |
