# Start Ollama with CUDA hidden so it uses the Vulkan backend (workaround, 2026-12-06).
#
# Why: on the dev laptop (RTX 3060 Laptop, Ollama 0.40.19) loading any model with the CUDA
# backend crashes llama-server with
#   "exit status 0xc0000409 ... CUDA error: device kernel image is invalid".
# With CUDA hidden, Ollama falls back to Vulkan on the same NVIDIA GPU and works.
#
# Scope: the variable is set only for this PowerShell process and the Ollama process it starts.
# Nothing system-wide is changed (no setx, no registry, no driver change).
#
# Usage:   .\scripts\run_ollama_vulkan.ps1            # foreground; Ctrl+C stops Ollama
# Remove the workaround once `ollama run <model> "hi"` works without it (newer Ollama/driver).
$ErrorActionPreference = "Stop"

$ollama = Join-Path $env:LOCALAPPDATA "Programs\Ollama\ollama.exe"
if (-not (Test-Path $ollama)) {
    $cmd = Get-Command ollama -ErrorAction SilentlyContinue
    if (-not $cmd) { throw "Ollama not found. Install it from https://ollama.com first." }
    $ollama = $cmd.Source
}

$listening = Get-NetTCPConnection -LocalPort 11434 -State Listen -ErrorAction SilentlyContinue
if ($listening) {
    throw ("Port 11434 is already in use (PID $($listening[0].OwningProcess)). " +
           "Quit the Ollama tray app / running server first, otherwise it keeps using CUDA.")
}

$env:CUDA_VISIBLE_DEVICES = "-1"     # process-scoped: hide CUDA devices from Ollama only
$env:OLLAMA_HOST = "127.0.0.1:11434" # loopback only, matches LocalMind's startup check

Write-Host "Starting Ollama (CUDA hidden -> Vulkan) on http://127.0.0.1:11434 ..."
& $ollama serve
