@echo off
setlocal
cd /d "%~dp0\.."

set "PY=%CD%\.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"

echo [CivicPulse] Stopping any stale ops_poller.py / ops_dashboard.py instances...
powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"CommandLine LIKE '%%ops_poller.py%%' OR CommandLine LIKE '%%ops_dashboard.py%%'\" | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"

echo [CivicPulse] Starting fresh Site Intake ^& Swarm Poller in background window...
start "CivicPulse Swarm Poller" /min "%PY%" scripts\ops_poller.py

echo [CivicPulse] Starting local Admin ^& Ops Console at http://127.0.0.1:8765 ...
"%PY%" scripts\ops_dashboard.py
