# Starts Stock Excel at http://127.0.0.1:8010 and opens it in your browser.
# Usage:  powershell -ExecutionPolicy Bypass -File .\run.ps1
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$py = Join-Path $root ".venv\Scripts\python.exe"

if (-not (Test-Path $py)) {
    Write-Host "First run: setting up Python environment..." -ForegroundColor Cyan
    python -m venv (Join-Path $root ".venv")
    & $py -m pip install --upgrade pip
    & $py -m pip install -r (Join-Path $root "requirements.txt")
}

Start-Job { Start-Sleep -Seconds 3; Start-Process "http://127.0.0.1:8010" } | Out-Null
Write-Host "Stock Excel running at http://127.0.0.1:8010  (Ctrl+C to stop)" -ForegroundColor Green
Set-Location $root
# .env.local (written by `neon init`) holds DATABASE_URL for Neon; without it the app uses data\app.db.
$envArgs = @()
if (Test-Path (Join-Path $root ".env.local")) { $envArgs = @("--env-file", ".env.local") }
& $py -m uvicorn app.main:app --host 127.0.0.1 --port 8010 @envArgs
