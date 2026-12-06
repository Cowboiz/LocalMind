<#
.SYNOPSIS
  Read-only check of the local Ollama runtime used by LocalMind.

.DESCRIPTION
  Reports the Ollama version, installed models, the configured LocalMind models (from .env if
  present), loaded models with their VRAM share, and which GPU backend the runner actually
  loaded (ggml-vulkan.dll / ggml-cuda.dll). Changes nothing; sends no prompts.

.EXAMPLE
  .\scripts\check_ollama.ps1
#>
[CmdletBinding()]
param([string]$BaseUrl = "http://127.0.0.1:11434")
$ErrorActionPreference = "Stop"

function Get-Json([string]$Path) {
    (Invoke-WebRequest "$BaseUrl$Path" -TimeoutSec 10 -UseBasicParsing).Content | ConvertFrom-Json
}

try { $version = (Get-Json "/api/version").version }
catch { Write-Host "Ollama is not reachable at $BaseUrl. Start it with .\scripts\run_ollama_vulkan.ps1"; exit 1 }
Write-Host "Ollama version : $version"
$modelsDir = $env:OLLAMA_MODELS
$modelsSource = "this terminal"
if (-not $modelsDir) {
    foreach ($scope in "User", "Machine") {
        $modelsDir = [Environment]::GetEnvironmentVariable("OLLAMA_MODELS", $scope)
        if ($modelsDir) { $modelsSource = "$scope variable; this terminal predates it"; break }
    }
}
Write-Host "OLLAMA_MODELS  : $(if ($modelsDir) { "$modelsDir ($modelsSource)" } else { '(Ollama default)' })"

$installed = @((Get-Json "/api/tags").models | ForEach-Object { $_.name })
Write-Host "Installed      : $($installed -join ', ')"

# Models LocalMind is configured to use (.env overrides code defaults).
$envFile = Join-Path (Split-Path -Parent $PSScriptRoot) ".env"
$wanted = @{ LOCALMIND_CHAT_MODEL = "qwen2.5:7b-instruct"; LOCALMIND_EMBED_MODEL = "bge-m3" }
if (Test-Path $envFile) {
    foreach ($line in Get-Content $envFile) {
        if ($line -match '^\s*(LOCALMIND_(CHAT|EMBED)_MODEL)\s*=\s*(\S+)') { $wanted[$Matches[1]] = $Matches[3] }
    }
}
$missing = 0
foreach ($k in $wanted.Keys | Sort-Object) {
    $name = $wanted[$k]
    $tag = if ($name -match ':') { $name } else { "${name}:latest" }
    $ok = ($installed -contains $name) -or ($installed -contains $tag)
    if (-not $ok) { $missing++ }
    Write-Host ("{0,-22}: {1} [{2}]" -f $k, $name, $(if ($ok) { "installed" } else { "MISSING - run: ollama pull $name" }))
}

$loaded = @((Get-Json "/api/ps").models)
if ($loaded.Count -eq 0) {
    Write-Host "Loaded         : none (send one request, then re-run to see the backend)"
} else {
    foreach ($m in $loaded) {
        $pct = if ($m.size -gt 0) { [math]::Round(100 * $m.size_vram / $m.size) } else { 0 }
        Write-Host ("Loaded         : {0}  GPU {1}%  ctx {2}" -f $m.name, $pct, $m.context_length)
    }
}

$runners = @(Get-Process -Name llama-server -ErrorAction SilentlyContinue)
foreach ($r in $runners) {
    $dlls = @($r.Modules | Where-Object { $_.ModuleName -match '^ggml-(cuda|vulkan|cpu)' } | ForEach-Object { $_.ModuleName })
    $backend = if ($dlls -match 'vulkan') { "Vulkan" } elseif ($dlls -match 'cuda') { "CUDA" } else { "CPU" }
    Write-Host ("Runner PID {0,-6}: backend {1}  ({2})" -f $r.Id, $backend, ($dlls -join ', '))
}
if ($missing) { exit 2 }
