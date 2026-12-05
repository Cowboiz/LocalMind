# Start the LocalMind API on the loopback interface only.
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

$python = ".\.venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    throw "Virtual environment not found. Run: python -m venv .venv; .\.venv\Scripts\pip install -e "".[dev]"""
}

& $python -m uvicorn localmind.api.main:create_app --factory --host 127.0.0.1 --port 8000
