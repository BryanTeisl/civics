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

### Optional Local Tools
- **Local Vision OCR ($0):** `ollama pull qwen2.5vl:3b` (runs before Gemini Flash fallback on scanned PDFs).
- **Direct Cloudflare Pages Deploy (no Git data bloat):** `npm install -g wrangler` followed by `wrangler login`.
- **Static Tailwind CSS (no Node.js required):** click **Build Static CSS** in the Admin Console (or run `python scripts/build_frontend_css.py --build --swap`).

---

## 2. Daily Operating Rhythm (Manage by Exception)

Once scheduled, you should **only** need to open the Admin Console when an alert fires or when onboarding a new town.

### Automated Daily Run (`scripts/run_daily.ps1`)
What happens in one command:
1. **Online SQLite backup** of `core_civic.db` to OneDrive.
2. **Schema migrations** (`civicpulse init`).
3. **Portal polling** (`civicpulse watch`) with **exponential-backoff circuit breaker** (portals failing 3+ times in a row automatically back off `2d → 4d → 7d`).
4. **Priority-scored extraction** (`civicpulse work`): meetings from the **last 30 days always run first**; older backfill is interleaved round-robin across cities (capped at `2` docs/city/run). Long minutes split cleanly across up to `3` legislative sections; HTTP `403` PDFs auto-retry with browser headers; scanned PDFs auto-trigger Vision OCR.
5. **Normalization & QA calibration** (`normalize_db.py`, `calibrate_qa_trust.py`) using deterministic Formula v2.0.0 math and institutional/staff roster guardrails.
6. **Quarantine-gated export & validation** (`dual_checklist.py`, `validate_exports.py`).
7. **Closed-loop failure triage** (`failure_triage.py`): auto-resolves healed `triage:*` jobs and enqueues deduplicated repair tickets for any remaining gaps.
8. **Health check & Dead-Man’s Switch** (`health_monitor.py`): writes `public/data/health_status.json` and pings `CIVICPULSE_HEARTBEAT_URL`.
9. **Publish:**
   - `-Push`: commits & pushes `public/` **only when on `main`** (throws on any git failure).
   - `-DeployDirect`: deploys `public/` directly to Cloudflare Pages via `wrangler pages deploy public --project-name=civics` with zero Git history bloat.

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
| **Heartbeats & Proposals** | Inspect live worker heartbeats and pending adapter proposals in `proposals/`. | Detect stalled workers (`>45s` heartbeat age) and review proposed portal configs. |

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
| **QA Vote Repair Judge** (`vote_repair_judge.py`) | `events.qa_status == 'needs_review'` | Active-roster FK match, verbatim surname grounding in excerpt, exact bucket math (`named <= stated`) |
| **Agenda Briefings** (`scale_agenda_previews.py`) | Upcoming agendas (`--fetch-missing --use-ollama`) | Neutral length `20–260` chars, no meta-AI filler, every `$` amount and Ordinance/Resolution `#` grounded verbatim |

---

## 5. Unattended Monitoring (24/7 Edge Health Check)

Once deployed to Cloudflare Pages, your site exposes:
```text
GET https://civics-d03.pages.dev/api/health
```
- Returns **HTTP `200`** when `health_status.json` is healthy and `<= 36 hours` old.
- Returns **HTTP `503`** if data is stale (`> 36h`) or any active jurisdiction is quarantined.
- Point any free uptime monitor (UptimeRobot, Healthchecks.io, Better Stack) at `/api/health` so you get alerted even if your Windows PC is offline.

---

## 6. Weekly / Monthly Maintenance Playbook

- **Weekly (5 min):**
  1. Check **Ingestion Admin** for any `dead_letter` minutes or `circuit_open` portals.
  2. Run **QA Vote Repair Judge** (uncheck **Dry-run**, `limit=10–20`) to clear `needs_review` tallies.
  3. Run **Agenda Briefings** before major Tuesday/Wednesday council nights so residents see upcoming items.
- **Before Changing Prompts or Models:**
  1. Click **Sample Candidates** in **AI Evals & Regression Gate** (`evals/sample_golden.py --all-jurisdictions`).
  2. Hand-verify expected tallies in `evals/golden_dataset.jsonl` (`"_verified": true`).
  3. Run **Run Contract & Tally Evals** and **Run Faithfulness Judge** to confirm no regression.

---

## 7. Quick Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| `Flash ready: False` after setting `GEMINI_API_KEY` | Terminal/console opened before env var was set | Restart `start_ops_console.bat`, or run `$env:GEMINI_API_KEY = [Environment]::GetEnvironmentVariable("GEMINI_API_KEY","User")` |
| `run_daily.ps1 -Push` skips pushing | Checked out on a feature branch instead of `main` | `git checkout main` before running `-Push`, or use `-DeployDirect` |
| Portal skipped with `[CIRCUIT-OPEN]` | Portal failed 3+ consecutive times (backed off `2d–7d`) | Inspect error in **Ingestion Admin**, fix adapter, or click row **Watch** (uses `--force`) |
| City quarantined by `spatial_boundaries` | Bad non-council entity or district key mismatch | Check **Parity Matrix** detail; deactivate bogus entity or update GeoJSON/overrides |
| Scanned PDFs stuck in `dead_letter` | No vision backend configured | Set `GEMINI_API_KEY` or run `ollama pull qwen2.5vl:3b`, then click **OCR Scanned PDFs** |
