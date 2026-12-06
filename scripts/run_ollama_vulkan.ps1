<#
.SYNOPSIS
  Start a loopback-only Ollama server with a reproducible GPU backend for LocalMind.

.DESCRIPTION
  Known issue (2026-12-06, Ollama 0.40.19, RTX 3060 Laptop, NVIDIA driver 546.33 / CUDA 12.3):
  the CUDA backend crashes on model load with
    "exit status 0xc0000409 ... CUDA error: device kernel image is invalid".
  Hiding CUDA from Ollama makes it use the Vulkan backend on the same NVIDIA GPU (100% offload).

  Every variable is set for this PowerShell process and the Ollama it starts only.
  Nothing system-wide changes: no setx, no registry, no driver or permission change.
  OLLAMA_MODELS is never overridden: an existing value (User/Machine/session) is inherited.

.PARAMETER Backend
  Vulkan (default) hides CUDA devices. Cuda leaves CUDA visible (use to re-test after an
  Ollama or driver update). Auto changes nothing and lets Ollama choose.

.PARAMETER ContextLength
  Optional OLLAMA_CONTEXT_LENGTH. Default: unset, so Ollama picks from VRAM (4096 on 6 GB).

.PARAMETER LogFile
  Optional path: when given, Ollama runs in the background and its server log (which names the
  GPU backend) is written there. Without it, Ollama runs in the foreground (Ctrl+C stops it).

.EXAMPLE
  .\scripts\run_ollama_vulkan.ps1
.EXAMPLE
  .\scripts\run_ollama_vulkan.ps1 -LogFile "$env:LOCALAPPDATA\Ollama\localmind-serve.log"
.EXAMPLE
  .\scripts\run_ollama_vulkan.ps1 -Backend Cuda    # re-test CUDA after updating
#>
[CmdletBinding()]
param(
    [ValidateSet("Vulkan", "Cuda", "Auto")]
    [string]$Backend = "Vulkan",
    [ValidateRange(512, 262144)]
    [int]$ContextLength = 0,
    [string]$LogFile = ""
)
$ErrorActionPreference = "Stop"

# --- locate Ollama (per-user install first, then PATH) -----------------------------------
$ollama = Join-Path $env:LOCALAPPDATA "Programs\Ollama\ollama.exe"
if (-not (Test-Path $ollama)) {
    $cmd = Get-Command ollama -ErrorAction SilentlyContinue
    if (-not $cmd) { throw "Ollama not found. Install it from https://ollama.com first." }
    $ollama = $cmd.Source
}

# --- refuse to start a second server (the tray app would keep its own backend) ------------
$listening = Get-NetTCPConnection -LocalPort 11434 -State Listen -ErrorAction SilentlyContinue
if ($listening) {
    throw ("Port 11434 is already in use (PID $($listening[0].OwningProcess)). Quit the Ollama " +
           "tray app / running server first, or check it with .\scripts\check_ollama.ps1.")
}

# --- process-scoped configuration -------------------------------------------------------
$env:OLLAMA_HOST = "127.0.0.1:11434"   # loopback only (LocalMind refuses remote Ollama)
switch ($Backend) {
    "Vulkan" {
        $env:CUDA_VISIBLE_DEVICES = "-1"           # hide CUDA -> Ollama falls back to Vulkan
        if (-not $env:OLLAMA_VULKAN) { $env:OLLAMA_VULKAN = "1" }
    }
    "Cuda" { Remove-Item Env:CUDA_VISIBLE_DEVICES -ErrorAction SilentlyContinue }
    "Auto" { }
}
if ($ContextLength -gt 0) { $env:OLLAMA_CONTEXT_LENGTH = "$ContextLength" }

# Respect an existing OLLAMA_MODELS. A terminal opened before the variable was set (setx /
# System Properties) does not see it, and Ollama would then silently use the default store
# with no models; read the persisted User/Machine value for this process only.
if (-not $env:OLLAMA_MODELS) {
    foreach ($scope in "User", "Machine") {
        $persisted = [Environment]::GetEnvironmentVariable("OLLAMA_MODELS", $scope)
        if ($persisted) { $env:OLLAMA_MODELS = $persisted; break }
    }
}
if ($env:OLLAMA_MODELS -and -not (Test-Path $env:OLLAMA_MODELS)) {
    throw "OLLAMA_MODELS points to a missing folder: $env:OLLAMA_MODELS"
}
$models = if ($env:OLLAMA_MODELS) { "$env:OLLAMA_MODELS (existing OLLAMA_MODELS)" } else { "Ollama default" }
Write-Host "Ollama      : $ollama"
Write-Host "Backend     : $Backend  (CUDA_VISIBLE_DEVICES=$($env:CUDA_VISIBLE_DEVICES))"
Write-Host "Models dir  : $models"
Write-Host "Context     : $(if ($ContextLength -gt 0) { $ContextLength } else { 'auto (VRAM-based)' })"
Write-Host "Listening on: http://127.0.0.1:11434"

if ($LogFile) {
    $logDir = Split-Path -Parent $LogFile
    if ($logDir) { New-Item -ItemType Directory -Force -Path $logDir | Out-Null }
    # Ollama writes its log to stderr; children inherit the variables set above.
    $proc = Start-Process -FilePath $ollama -ArgumentList "serve" -WindowStyle Hidden -PassThru `
        -RedirectStandardError $LogFile -RedirectStandardOutput "$LogFile.out"
    Write-Host "Started in background: PID $($proc.Id); log: $LogFile"
    Write-Host "Verify the backend after the first request: .\scripts\check_ollama.ps1"
} else {
    & $ollama serve
}
