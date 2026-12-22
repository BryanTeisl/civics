# CivicPulse Solo-Operator Handbook & Operations Guide

This guide covers everything needed to operate, monitor, and scale **CivicPulse** as a single operator using the local Admin Console, unattended Dead-Man’s Switch alerting, self-healing agents, and the `Local Ollama → Evaluator → Gemini Flash` escalation ladder.

---

## 1. One-Time Environment Setup (Windows)

Set these **Windows User environment variables** once so both PowerShell and `scripts\start_ops_console.bat` inherit them automatically (restart any open terminal or console after setting):

```powershell
# Required only for Gemini Flash free-tier escalation (Vision OCR, QA Vote Repair, Agenda Briefings)
[Environment]::SetEnvironmentVariable("GEMINI_API_KEY", "YOUR_KEY_HERE", "User")

# Optional: Healthchecks.io Dead-Man's Switch URL (pings /fail automatically if stale or crashed)
[Environment]::SetEnvironmentVariable("CIVICPULSE_HEARTBEAT_URL", "https://hc-ping.com/YOUR-UUID", "User")

# Optional: Slack / Discord / ntfy.sh webhook (fires ONLY on failures/quarantines)
[Environment]::SetEnvironmentVariable("CIVICPULSE_ALERT_WEBHOOK_URL", "https://ntfy.sh/civicpulse-alerts", "User")

# Optional: Custom OneDrive backup directory for core_civic.db snapshots
[Environment]::SetEnvironmentVariable("ONEDRIVE_BACKUP_DIR", "C:\Users\bryan\OneDrive\Backups\CivicPulse", "User")

# Optional: Tuning knobs (defaults shown)
# OLLAMA_MODEL=qwen2.5:3b
# OLLAMA_MAX_CHUNKS=3                  # Up to 3 x 8,000 chars per minutes PDF
# CIVICPULSE_MAX_BACKFILL_PER_JUR=2    # Cap historical backfill per city per run
# CIVICPULSE_FLASH_MODEL=gemini-3.5-flash-lite
```

### Optional Local Tools & Network Prerequisites
- **Local Vision OCR ($0):** `ollama pull qwen2.5vl:3b` (runs before Gemini Flash fallback on scanned PDFs).
- **Direct Cloudflare Pages Deploy (no Git data bloat):** `npm install -g wrangler` followed by `wrangler login`.
- **ISP Router / TLS Blocking (`api.cloudflare.com`):** If `wrangler pages deploy` fails with `fetch failed` (e.g., Calix GigaSpire / ProtectIQ returning TLS alert 49 on `api.cloudflare.com`), install and connect **Cloudflare WARP** (`winget install --id Cloudflare.Warp -e`, choose **Private browsing** mode — no login required). Keep WARP connected whenever running `-DeployDirect`.
- **Gemini Key & Model Note:** `civicpulse/agents/flash_fallback.py` automatically falls back to reading `GEMINI_API_KEY` from Windows `HKCU\Environment` (including for DeepEval faithfulness tests), so you do not need to re-export it per shell. Keep `CIVICPULSE_FLASH_MODEL=gemini-3.5-flash-lite` (`gemini-2.5-flash` returns `404 NOT_FOUND` for new accounts).
- **Static Tailwind CSS (no Node.js required):** click **Build Static CSS** in the Admin Console (or run `python scripts/build_frontend_css.py --build --swap`).

---

## 2. Daily Operating Rhythm (Manage by Exception)

Once scheduled, you should **only** need to open the Admin Console when an alert fires or when onboarding a new town.

### Automated Daily Run (`scripts/run_daily.ps1`)
What happens in one command:
1. **Online SQLite backup** of `core_civic.db` to OneDrive.
2. **Schema migrations** (`civicpulse init`).
3. **Portal polling** (`civicpulse watch`) with **exponential-backoff circuit breaker** (portals failing 3+ times in a row automatically back off `2d → 4d → 7d`) and automatic browser-header / 403 `Referer` retries across `legistar` and `gov_web`.
4. **Priority-scored extraction** (`civicpulse work`): meetings from the **last 30 days always run first**; older backfill is interleaved round-robin across cities (capped at `2` docs/city/run). For any newly onboarded jurisdiction with `0` active `entities`, `worker.py` **automatically syncs the council roster before extraction** so roll-call votes match on the first run. Long minutes split cleanly across up to `3` legislative sections; HTTP `403` PDFs auto-retry with browser headers; scanned PDFs auto-trigger Vision OCR.
5. **Normalization & QA calibration** (`normalize_db.py`, `calibrate_qa_trust.py`) using deterministic Formula v2.0.0 math and institutional/staff roster guardrails.
6. **Quarantine-gated export & validation** (`dual_checklist.py`, `validate_exports.py`).
7. **Closed-loop failure triage** (`failure_triage.py`): auto-resolves healed `triage:*` jobs and enqueues deduplicated repair tickets for any remaining gaps.
8. **Health check & Dead-Man’s Switch** (`health_monitor.py`): writes `public/data/health_status.json` and pings `CIVICPULSE_HEARTBEAT_URL`.
9. **Publish:**
   - `-Push`: commits & pushes `public/` **only when on `main`** (throws on any git failure).
   - `-DeployDirect`: deploys `public/` directly to Cloudflare Pages via `wrangler pages deploy public --project-name=civics --branch=main --commit-dirty=true` with zero Git history bloat (automatically resolves `wrangler.cmd` from `C:\Program Files\nodejs` and `%APPDATA%\npm`).

### Recommended Commands
```powershell
# Standard daily run + Git push (on main)
.\scripts\run_daily.ps1 -WorkLimit 10 -Push

# Standard daily run + Direct Cloudflare Pages deploy (recommended at 30+ cities)
.\scripts\run_daily.ps1 -WorkLimit 10 -DeployDirect

# Publish already-exported public/ changes without re-polling or running Ollama
.\scripts\run_daily.ps1 -SkipWatch -SkipWork -Push
```

---

## 3. Using the Local Admin Console (`http://127.0.0.1:8765`)

Launch both the background poller and Admin Console with:
```powershell
.\scripts\start_ops_console.bat
```

| Tab | What It’s For | Key Actions |
| :--- | :--- | :--- |
| **Swarms & Agents** | Manage onboarding DAGs, self-healing agents, and `agent_jobs`. | **Onboard New Jurisdiction DAG**, **Run Parity Swarm**, **Sync D1 Intake**, **Triage Failures**, **QA Vote Repair Judge**, plus per-row/bulk `Requeue`, `Approve`, `Delete`. |
| **Ingestion Admin** | Inspect queue health across all 20 active jurisdictions and fix stuck docs. | Inline **Watch** / **Work** per city, **OCR Scanned PDFs**, filter by `pending` / `dead_letter` / `skipped` / `malformed doc_type`, bulk **Requeue All Dead-Letter Minutes**, or fix `doc_type`. |
| **Daily Admin & Runner** | Run any daily command with live streaming logs and a **Stop** button. | **Run Daily Pipeline** (`SkipWatch`, `SkipWork`, `Git Push`, `Deploy Direct`), targeted **Watch/Work**, **Sync Rosters**, **Normalize/Calibrate/Reconcile QA**, **Agenda Briefings**, **Health & Heartbeat**, **Build Static CSS**, **Run pytest**, and **AI Evals & Regression Gate**. |
| **Parity Matrix** | View the 6-layer quarantine gate status for every active city. | Spot exact component gaps (`spatial_boundaries`, `elected_roster`, `meeting_feed`, `votes_and_impact`, `before_the_vote`, `lifecycles_and_distribution`). |
| **Auto-Polling & Intake** | Toggle `ops_poller.py` ON/OFF and test resident intake requests. | Configure D1 `/api/intake` polling interval, hardware profile (`desktop`/`laptop`), and simulate a resident city request. |
| **Heartbeats & Proposals** | Inspect live worker heartbeats, **Onboarding First-Look Briefs**, and pending adapter proposals in `proposals/`. | Review operator handoff briefs (`READY` vs `OPERATOR ACTION`), copy suggested CLI commands with one click, and detect stalled workers (`>45s`). |

---

## 4. How the AI Escalation Ladder Operates

All three AI self-healing/enrichment workflows follow the same cost- and accuracy-safe ladder:

```text
Local Ollama ($0)  ──▶  Deterministic Evaluator  ──▶  Pass: Commit / Publish
                                │
                              Fail
                                ▼
                   Gemini Flash (Free Tier)  ──▶  Deterministic Evaluator  ──▶  Pass: Commit / Publish
                                                               │
                                                             Fail
                                                               ▼
                                              Hold / Keep as needs_review (Never Guess)
```

| Workflow | Trigger | Deterministic Evaluator Gate |
| :--- | :--- | :--- |
| **Scanned PDF OCR** (`pdf_vision.py`) | `pypdf` extracts `< 120` chars | Length `>= 120`, `>= 20` real words, `>= 55%` alphanumeric ratio |
| **Auto-Roster Sync** (`roster_sync.py`) | Newly onboarded city has `0` active `entities` (or quarterly `sync-rosters`) | Verbatim surname grounding in source text + `validate_roster_batch()` (rejects institutional/department names and non-elected staff roles) |
| **QA Vote Repair Judge** (`vote_repair_judge.py`) | `events.qa_status == 'needs_review'` | Active-roster FK match, verbatim surname grounding in excerpt, exact bucket math (`named <= stated`) |
| **Agenda Briefings** (`scale_agenda_previews.py`) | Upcoming agendas (`--fetch-missing --use-ollama`) | Neutral length `20–260` chars, no meta-AI filler, every `$` amount and Ordinance/Resolution `#` grounded verbatim |

---

## 5. Onboarding New Jurisdictions & Corner Cases

### Standard 1-Command Onboarding (Repeatable)
For any new Colorado city, county, or school district on a supported portal (`CivicClerk`, `PrimeGov`, `Legistar`, `eSCRIBE`, or direct-PDF `gov_web`):

```powershell
# 1. Onboard, poll, fetch sample docs, sync roster, and export in one command
.\.venv\Scripts\python.exe -m civicpulse.cli onboard `
  --name "Craig City Council" --state CO --level city `
  --portal-url "https://craigco.portal.civicclerk.com/" --run-pipeline

# 2. Extract initial minutes (auto-syncs roster if still empty)
.\.venv\Scripts\python.exe -m civicpulse.cli work `
  --jurisdiction "ocd-division/country:us/state:co/place:craig" --doc-type minutes --limit 5
```

You can also queue onboarding via the **Swarms & Agents** tab in the Admin Console (or let residents submit requests via the live site's `/api/intake` form when `ops_poller.py` is ON).

### Known Corner Cases & How to Handle Them

| Corner Case | What Happens | Built-In Safeguard / Operator Action |
| :--- | :--- | :--- |
| **1. First-run city with `0` active `entities`** | Previously, vote matching dropped all individual roll-call votes (`0` votes saved) until `sync-rosters` was run manually. | **Automated:** `worker.py` detects `0` active officials, runs `sync_rosters(force=True)` (with `Local Ollama → Validator → Gemini Flash` escalation), and reloads `entities` before extraction. No manual step needed. |
| **2. CivicClerk portals with Agendas/Packets only (no Minutes)** | Some cities (e.g., **Arvada**, **Lakewood**) only upload `Agenda` and `Agenda Packet` files on CivicClerk (`0` `Minutes` files). | **Expected behavior:** `watch` succeeds cleanly, but `work --doc-type minutes` has `0` items. To unlock vote records, locate the city's separate minutes archive URL and update `portal_url` (or `roster_url`). |
| **3. Static `.gov` landing pages hiding an external portal** | Cities configured as `gov_web` pointing to a general council landing page (e.g., **Aurora**, **Commerce City**) may only expose static links or ward maps instead of meeting minutes. | **Operator action:** Find the direct external portal URL (e.g., Granicus, eSCRIBE, CivicClerk, or direct minutes archive), update `jurisdictions.portal_url` + `adapter_type`, and click **Watch** in **Ingestion Admin**. |
| **4. `.gov` / Legistar HTTP `403 Forbidden` bot blocks** | WAFs (Cloudflare/Akamai/Imperva) reject `CivicPulseBot/2.0` on APIs, HTML pages, or PDF downloads. | **Automated:** `legistar.py`, `gov_web.py`, `roster_sync.py`, and `worker.py` all send Chrome browser headers and retry `403` responses with a same-origin `Referer`. |
| **5. Post-election council turnover** | New councilmembers appear in minutes while departed members remain `active=1`. | **Quarterly auto-sync** runs every 90 days; right after an election, run `civicpulse sync-rosters --jurisdiction "<id>" --force --deactivate-missing` (only deactivates missing members when `>= 3` active officials are found). |
| **6. Minutes header doesn't list full member names** | Rare PDFs list only last names (e.g., `Nichols, Duran`) without a roll-call roster header, so doc-header sync finds `0` members. | **Operator action:** Pass the city's official council webpage once: `civicpulse sync-rosters --jurisdiction "<id>" --roster-url "https://..." --force` (saved permanently to `jurisdictions.roster_url`). |
| **7. Stale background pollers after code updates** | Old `ops_poller.py` or `ops_dashboard.py` processes keep running stale code or duplicate poll loops. | **Automated:** Always launch via `.\scripts\start_ops_console.bat`, which stops any existing `ops_poller.py` / `ops_dashboard.py` instances before starting fresh ones. |

---

## 6. Unattended Monitoring (24/7 Edge Health Check)

Once deployed to Cloudflare Pages, your site exposes:
```text
GET https://civics-d03.pages.dev/api/health
```
- Returns **HTTP `200`** when `health_status.json` is healthy and `<= 36 hours` old.
- Returns **HTTP `503`** if data is stale (`> 36h`) or any active jurisdiction is quarantined.
- Point any free uptime monitor (UptimeRobot, Healthchecks.io, Better Stack) at `/api/health` so you get alerted even if your Windows PC is offline.

---

## 7. Weekly / Monthly Maintenance Playbook

- **Weekly (5 min):**
  1. Check **Ingestion Admin** for any `dead_letter` minutes or `circuit_open` portals.
  2. Run **QA Vote Repair Judge** (uncheck **Dry-run**, `limit=10–20`) to clear `needs_review` tallies.
  3. Run **Agenda Briefings** before major Tuesday/Wednesday council nights so residents see upcoming items.
- **Before Changing Prompts or Models:**
  1. Click **Sample Candidates** in **AI Evals & Regression Gate** (`evals/sample_golden.py --all-jurisdictions`).
  2. Hand-verify expected tallies in `evals/golden_dataset.jsonl` (`"_verified": true`).
  3. Run **Run Contract & Tally Evals** and **Run Faithfulness Judge** to confirm no regression.

---

## 8. Quick Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| `wrangler pages deploy` fails with `fetch failed` (TLS alert 49) | ISP router security filter (e.g., Calix ProtectIQ) blocking `api.cloudflare.com` | Connect **Cloudflare WARP** (Private browsing mode) and re-run `-DeployDirect` |
| `404 NOT_FOUND` on Gemini Flash (`models/gemini-2.5-flash`) | Legacy model deprecated for new users | Ensure `CIVICPULSE_FLASH_MODEL` is unset or set to `gemini-3.5-flash-lite` |
| `Flash ready: False` after setting `GEMINI_API_KEY` | Key not saved at Windows User scope | Run `[Environment]::SetEnvironmentVariable("GEMINI_API_KEY","YOUR_KEY","User")` and restart console |
| New city extracted events with `0` individual votes | Roster header lacked full names or roster sync was skipped | Run `civicpulse sync-rosters --jurisdiction "<id>" --roster-url "https://..." --force`, then requeue doc |
| `run_daily.ps1 -Push` skips pushing | Checked out on a feature branch instead of `main` | `git checkout main` before running `-Push`, or use `-DeployDirect` |
| Portal skipped with `[CIRCUIT-OPEN]` | Portal failed 3+ consecutive times (backed off `2d–7d`) | Inspect error in **Ingestion Admin**, fix adapter, or click row **Watch** (uses `--force`) |
| City quarantined by `spatial_boundaries` | Bad non-council entity or district key mismatch | Check **Parity Matrix** detail; deactivate bogus entity or update GeoJSON/overrides |
| Scanned PDFs stuck in `dead_letter` | No vision backend configured | Set `GEMINI_API_KEY` or run `ollama pull qwen2.5vl:3b`, then click **OCR Scanned PDFs** |
