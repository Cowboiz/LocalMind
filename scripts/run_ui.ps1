# Start the LocalMind Streamlit UI (settings in .streamlit/config.toml bind it to 127.0.0.1).
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

$python = ".\.venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    throw "Virtual environment not found. Run: python -m venv .venv; .\.venv\Scripts\pip install -e "".[dev]"""
}

& $python -m streamlit run ui\streamlit_app.py
