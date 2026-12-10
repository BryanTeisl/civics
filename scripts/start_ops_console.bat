@echo off
setlocal
cd /d "%~dp0\.."

set "PY=%CD%\.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"

echo [CivicPulse] Starting local Site Intake & Swarm Poller in background window...
start "CivicPulse Swarm Poller" /min "%PY%" scripts\ops_poller.py

echo [CivicPulse] Starting local Ops Dashboard at http://127.0.0.1:8765 ...
"%PY%" scripts\ops_dashboard.py
