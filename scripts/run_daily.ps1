param(
    [switch]$SkipWatch,
    [switch]$SkipWork,
    [switch]$Push,
    [int]$WorkLimit = 10
)

$ErrorActionPreference = "Stop"
$RepoRoot = Get-Location
$LogDir = Join-Path $RepoRoot "logs"
$BackupDir = "C:\Users\bryan\OneDrive\Backups\CivicPulse"
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$LogFile = Join-Path $LogDir "daily_$(Get-Date -Format 'yyyy-MM-dd').log"

function Write-Step($Msg) {
    $line = "[$(Get-Date -Format 'HH:mm:ss')] $Msg"
    Write-Host $line -ForegroundColor Cyan
    Add-Content -Path $LogFile -Value $line
}

try {
    Write-Step "=== CivicPulse Daily Run Started (Repo: $RepoRoot) ==="

    if ($RepoRoot.Path -match "OneDrive") {
        Write-Warning "Working repo is inside OneDrive! Move repo to C:\Users\bryan\Documents\civics or C:\Projects\civics to prevent SQLite/Git locks."
    }

    if (Test-Path "core_civic.db") {
        Write-Step "[1/7] Backing up core_civic.db to $BackupDir..."
        New-Item -ItemType Directory -Force -Path $BackupDir | Out-Null
        $BackupPath = Join-Path $BackupDir "core_civic_$(Get-Date -Format 'yyyy-MM-dd').db"
        python -c "import sqlite3; src=sqlite3.connect('core_civic.db'); dst=sqlite3.connect(r'$BackupPath'); src.backup(dst); dst.close(); src.close(); print('Backup complete:', r'$BackupPath')" 2>&1 | Tee-Object -FilePath $LogFile -Append
    }

    Write-Step "[2/7] Running schema migrations (civicpulse init)..."
    python -m civicpulse.cli init 2>&1 | Tee-Object -FilePath $LogFile -Append

    if (-not $SkipWatch) {
        Write-Step "[3/7] Polling active municipal/county/school portals..."
        python -m civicpulse.cli watch 2>&1 | Tee-Object -FilePath $LogFile -Append
    }
    else {
        Write-Step "[3/7] Skipping portal watch (-SkipWatch set)."
    }

    if (-not $SkipWork) {
        Write-Step "[4/7] Running local LLM extraction (limit=$WorkLimit)..."
        python -m civicpulse.cli work --doc-type minutes --limit $WorkLimit 2>&1 | Tee-Object -FilePath $LogFile -Append
    }
    else {
        Write-Step "[4/7] Skipping LLM extraction (-SkipWork set)."
    }

    Write-Step "[5/7] Normalizing DB & calibrating QA trust..."
    if (Test-Path "scripts\normalize_db.py") {
        python scripts\normalize_db.py --db core_civic.db --apply 2>&1 | Tee-Object -FilePath $LogFile -Append
    }
    if (Test-Path "scripts\calibrate_qa_trust.py") {
        python scripts\calibrate_qa_trust.py --db core_civic.db --apply 2>&1 | Tee-Object -FilePath $LogFile -Append
    }

    Write-Step "[6/7] Exporting static JSON via staging quarantine gate..."
    if (Test-Path "build\staging_data") {
        Remove-Item -Recurse -Force "build\staging_data"
    }
    python -m civicpulse.cli export --out-dir build\staging_data --no-backup 2>&1 | Tee-Object -FilePath $LogFile -Append
    if (Test-Path "civicpulse\pipeline\dual_checklist.py") {
        python -m civicpulse.pipeline.dual_checklist --db core_civic.db --public-dir public --staging-data build\staging_data --queue-out logs/agent_queue.json 2>&1 | Tee-Object -FilePath $LogFile -Append
    }
    else {
        New-Item -ItemType Directory -Force -Path "public\data" | Out-Null
        Copy-Item -Path "build\staging_data\*" -Destination "public\data" -Recurse -Force
    }

    if (Test-Path "civicpulse\pipeline\rep_bios.py") {
        python -m civicpulse.pipeline.rep_bios --db core_civic.db --public-dir public 2>&1 | Tee-Object -FilePath $LogFile -Append
    }
    if (Test-Path "civicpulse\pipeline\export_enhancements.py") {
        python -m civicpulse.pipeline.export_enhancements 2>&1 | Tee-Object -FilePath $LogFile -Append
    }
    if (Test-Path "civicpulse\pipeline\link_health.py") {
        python -m civicpulse.pipeline.link_health --db core_civic.db --public-dir public --canonicalize-only 2>&1 | Tee-Object -FilePath $LogFile -Append
    }
    if (Test-Path "civicpulse\pipeline\scale_agenda_previews.py") {
        python -m civicpulse.pipeline.scale_agenda_previews --db core_civic.db --out public\data\agenda_previews.json 2>&1 | Tee-Object -FilePath $LogFile -Append
    }
    if (Test-Path "civicpulse\pipeline\v3_intelligence.py") {
        python -m civicpulse.pipeline.v3_intelligence --db core_civic.db --public-dir public 2>&1 | Tee-Object -FilePath $LogFile -Append
    }
    if (Test-Path "civicpulse\pipeline\early_warning.py") {
        python -m civicpulse.pipeline.early_warning --db core_civic.db --public-dir public 2>&1 | Tee-Object -FilePath $LogFile -Append
    }

    Write-Step "[7/7] Validating public/data schema & hygiene..."
    if (Test-Path "scripts\validate_exports.py") {
        python scripts\validate_exports.py --data-dir public\data 2>&1 | Tee-Object -FilePath $LogFile -Append
    }

    if ($Push) {
        Write-Step "[Git] Committing & pushing public/ to origin/main..."
        git add public/
        git diff --cached --quiet
        if ($LASTEXITCODE -ne 0) {
            $DateStr = Get-Date -Format "yyyy-MM-dd"
            git commit -m "chore(data): daily civic update ($DateStr)"
            git push
            Write-Step "[Git] Pushed updates to origin/main."
        }
        else {
            Write-Step "[Git] No changes in public/ to commit."
        }
    }

    Write-Step "=== CivicPulse Daily Run Completed Successfully ==="
}
catch {
    Write-Error "Daily pipeline failed: $_"
    Add-Content -Path $LogFile -Value "ERROR: $_"
    exit 1
}
