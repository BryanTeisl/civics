param(
    [switch]$SkipWatch,
    [switch]$SkipWork,
    [switch]$Push,
    [switch]$DeployDirect,
    [int]$WorkLimit = 10,
    [int]$OcrLimit = 5,
    [int]$RepairLimit = 10,
    [int]$AgendaFetchLimit = 10
)

$ErrorActionPreference = "Stop"
$RepoRoot = Get-Location
$LogDir = Join-Path $RepoRoot "logs"
$BackupDir = if ($env:ONEDRIVE_BACKUP_DIR) { $env:ONEDRIVE_BACKUP_DIR } else { "C:\Users\bryan\OneDrive\Backups\CivicPulse" }
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$LogFile = Join-Path $LogDir "daily_$(Get-Date -Format 'yyyy-MM-dd').log"

$VenvPython = Join-Path $RepoRoot ".venv\Scripts\python.exe"
$PythonExe = if (Test-Path $VenvPython) { $VenvPython } else { "python" }

function Write-Step($Msg) {
    $line = "[$(Get-Date -Format 'HH:mm:ss')] $Msg"
    Write-Host $line -ForegroundColor Cyan
    Add-Content -Path $LogFile -Value $line
}

function Invoke-Py {
    param(
        [Parameter(ValueFromRemainingArguments = $true)]
        [string[]]$PyArgs
    )
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $PythonExe @PyArgs 2>&1 | Tee-Object -FilePath $LogFile -Append
        $code = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $prev
    }
    if ($code -ne 0) {
        throw "Command failed (exit=$code): $PythonExe $($PyArgs -join ' ')"
    }
}

function Invoke-PySoft {
    param(
        [Parameter(ValueFromRemainingArguments = $true)]
        [string[]]$PyArgs
    )
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $PythonExe @PyArgs 2>&1 | Tee-Object -FilePath $LogFile -Append
        $code = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $prev
    }
    if ($code -ne 0) {
        Write-Step "[WARN] Non-fatal self-heal step exited with code $code (continuing): $($PyArgs -join ' ')"
    }
}

try {
    Write-Step "=== CivicPulse Daily Run Started (Repo: $RepoRoot | Python: $PythonExe) ==="

    if ($RepoRoot.Path -match "OneDrive") {
        Write-Warning "Working repo is inside OneDrive! Move repo to C:\Users\bryan\Documents\civics or C:\Projects\civics to prevent SQLite/Git locks."
    }

    if (Test-Path "core_civic.db") {
        Write-Step "[1/9] Backing up core_civic.db to $BackupDir..."
        New-Item -ItemType Directory -Force -Path $BackupDir | Out-Null
        $BackupPath = Join-Path $BackupDir "core_civic_$(Get-Date -Format 'yyyy-MM-dd').db"
        Invoke-Py -c "import sqlite3; src=sqlite3.connect('core_civic.db'); dst=sqlite3.connect(r'$BackupPath'); src.backup(dst); dst.close(); src.close(); print('Backup complete:', r'$BackupPath')"
    }

    Write-Step "[2/9] Running schema migrations & quarterly cadence-gated roster sync..."
    Invoke-Py -m civicpulse.cli init
    if (-not $SkipWork) {
        Invoke-PySoft -m civicpulse.cli sync-rosters --max-age-days 90
    }

    if (-not $SkipWatch) {
        Write-Step "[3/9] Polling active municipal/county/school portals..."
        Invoke-Py -m civicpulse.cli watch
    }
    else {
        Write-Step "[3/9] Skipping portal watch (-SkipWatch set)."
    }

    if (-not $SkipWork) {
        if ($OcrLimit -gt 0 -and (Test-Path "civicpulse\pipeline\pdf_vision.py")) {
            Write-Step "[4/9] Recovering scanned dead-letter PDFs via Vision OCR (limit=$OcrLimit)..."
            Invoke-PySoft -m civicpulse.pipeline.pdf_vision --db core_civic.db --limit $OcrLimit
        }
        Write-Step "[5/9] Running local LLM extraction (limit=$WorkLimit)..."
        Invoke-Py -m civicpulse.cli work --doc-type minutes --limit $WorkLimit
    }
    else {
        Write-Step "[4-5/9] Skipping Vision OCR & LLM extraction (-SkipWork set)."
    }

    Write-Step "[6/9] Normalizing DB, calibrating QA trust & running QA Vote Repair Judge..."
    if (Test-Path "scripts\normalize_db.py") {
        Invoke-Py scripts\normalize_db.py --db core_civic.db --apply
    }
    if (Test-Path "scripts\calibrate_qa_trust.py") {
        Invoke-Py scripts\calibrate_qa_trust.py --db core_civic.db --apply
    }
    if (-not $SkipWork -and $RepairLimit -gt 0 -and (Test-Path "civicpulse\agents\vote_repair_judge.py")) {
        Invoke-PySoft -m civicpulse.agents.vote_repair_judge --db core_civic.db --limit $RepairLimit
        if (Test-Path "scripts\calibrate_qa_trust.py") {
            Invoke-Py scripts\calibrate_qa_trust.py --db core_civic.db --apply
        }
    }

    Write-Step "[7/9] Exporting static JSON via staging quarantine gate..."
    if (Test-Path "build\staging_data") {
        Remove-Item -Recurse -Force "build\staging_data"
    }
    Invoke-Py -m civicpulse.cli export --out-dir build\staging_data --no-backup
    if (Test-Path "civicpulse\pipeline\dual_checklist.py") {
        Invoke-Py -m civicpulse.pipeline.dual_checklist --db core_civic.db --public-dir public --staging-data build\staging_data --queue-out logs/agent_queue.json
    }
    else {
        New-Item -ItemType Directory -Force -Path "public\data" | Out-Null
        Copy-Item -Path "build\staging_data\*" -Destination "public\data" -Recurse -Force
    }

    if (Test-Path "civicpulse\pipeline\rep_bios.py") {
        Invoke-Py -m civicpulse.pipeline.rep_bios --db core_civic.db --public-dir public
    }
    if (Test-Path "civicpulse\pipeline\export_enhancements.py") {
        Invoke-Py -m civicpulse.pipeline.export_enhancements
    }
    if (Test-Path "civicpulse\pipeline\link_health.py") {
        Invoke-Py -m civicpulse.pipeline.link_health --db core_civic.db --public-dir public --canonicalize-only
    }
    if (Test-Path "civicpulse\pipeline\scale_agenda_previews.py") {
        if (-not $SkipWork -and $AgendaFetchLimit -gt 0) {
            Invoke-PySoft -m civicpulse.pipeline.scale_agenda_previews --db core_civic.db --out public\data\agenda_previews.json --max-fetch $AgendaFetchLimit --fetch-missing --use-ollama
        }
        else {
            Invoke-Py -m civicpulse.pipeline.scale_agenda_previews --db core_civic.db --out public\data\agenda_previews.json
        }
    }
    if (Test-Path "civicpulse\pipeline\v3_intelligence.py") {
        Invoke-Py -m civicpulse.pipeline.v3_intelligence --db core_civic.db --public-dir public
    }
    if (Test-Path "civicpulse\pipeline\early_warning.py") {
        Invoke-Py -m civicpulse.pipeline.early_warning --db core_civic.db --public-dir public
    }

    Write-Step "[8/9] Validating public/data schema & hygiene..."
    if (Test-Path "scripts\validate_exports.py") {
        Invoke-Py scripts\validate_exports.py --data-dir public\data
    }

    if (Test-Path "civicpulse\pipeline\failure_triage.py") {
        Write-Step "[9/9] Auto-triaging failures & updating health heartbeat..."
        Invoke-Py -m civicpulse.pipeline.failure_triage --db core_civic.db --parity public\data\parity_report.json --out build\last_triage_report.json
    }

    if (Test-Path "civicpulse\pipeline\health_monitor.py") {
        Write-Step "[Health] Writing public/data/health_status.json & pinging heartbeat..."
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        & $PythonExe -m civicpulse.pipeline.health_monitor --db core_civic.db --data-dir public\data --out public\data\health_status.json --notify 2>&1 | Tee-Object -FilePath $LogFile -Append
        $ErrorActionPreference = $prevEap
    }

    $PushStatus = "skipped (neither -Push nor -DeployDirect set)"
    if ($DeployDirect) {
        $NodeDir = "C:\Program Files\nodejs"
        $NpmBin = Join-Path $env:APPDATA "npm"
        if ((Test-Path $NodeDir) -and ($env:PATH -notlike "*$NodeDir*")) { $env:PATH = "$NodeDir;$env:PATH" }
        if ((Test-Path $NpmBin) -and ($env:PATH -notlike "*$NpmBin*")) { $env:PATH = "$NpmBin;$env:PATH" }

        $WranglerCmd = Get-Command wrangler -ErrorAction SilentlyContinue
        if (-not $WranglerCmd) {
            $FallbackWrangler = Join-Path $NpmBin "wrangler.cmd"
            if (Test-Path $FallbackWrangler) { $WranglerCmd = $FallbackWrangler }
        }
        if (-not $WranglerCmd) {
            throw "wrangler CLI not found. Install with 'npm install -g wrangler' and run 'wrangler login' to use -DeployDirect."
        }
        Write-Step "[Deploy] Deploying public/ directly to Cloudflare Pages via wrangler (no Git bloat)..."
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        & $WranglerCmd pages deploy public --project-name=civics --branch=main --commit-dirty=true 2>&1 | Tee-Object -FilePath $LogFile -Append
        $wCode = $LASTEXITCODE
        $ErrorActionPreference = $prevEap
        if ($wCode -ne 0) { throw "wrangler pages deploy failed (exit=$wCode)" }
        $PushStatus = "deployed directly via wrangler"
    }
    elseif ($Push) {
        $Branch = (git rev-parse --abbrev-ref HEAD).Trim()
        if ($LASTEXITCODE -ne 0) {
            throw "Failed to determine current git branch."
        }
        if ($Branch -ne "main") {
            Write-Step "[Git][WARN] Current branch is '$Branch' (not 'main'). Skipping commit/push so feature branches don't mix with data deploys."
            $PushStatus = "skipped (branch '$Branch' != 'main')"
        }
        else {
            Write-Step "[Git] Committing & pushing public/ to origin/main..."
            git add public/
            if ($LASTEXITCODE -ne 0) { throw "git add public/ failed (exit=$LASTEXITCODE)" }
            git diff --cached --quiet
            if ($LASTEXITCODE -ne 0) {
                $DateStr = Get-Date -Format "yyyy-MM-dd"
                git commit -m "chore(data): daily civic update ($DateStr)"
                if ($LASTEXITCODE -ne 0) { throw "git commit failed (exit=$LASTEXITCODE)" }
                git push origin main
                if ($LASTEXITCODE -ne 0) { throw "git push origin main failed (exit=$LASTEXITCODE)" }
                Write-Step "[Git] Pushed updates to origin/main."
                $PushStatus = "pushed to origin/main"
            }
            else {
                Write-Step "[Git] No changes in public/ to commit."
                $PushStatus = "no changes to push"
            }
        }
    }

    Write-Step "=== CivicPulse Daily Run Finished (git: $PushStatus) ==="
}
catch {
    Write-Error "Daily pipeline failed: $_"
    Add-Content -Path $LogFile -Value "ERROR: $_"
    if ($env:CIVICPULSE_HEARTBEAT_URL) {
        try { Invoke-WebRequest -UseBasicParsing -Method Post -Uri ($env:CIVICPULSE_HEARTBEAT_URL.TrimEnd("/") + "/fail") -Body ("Daily pipeline failed: " + $_) -TimeoutSec 5 | Out-Null } catch {}
    }
    exit 1
}
