<#
.SYNOPSIS
    One-click Windows installer for NOVA — Personal AI Computer Agent.
.DESCRIPTION
    1. Ensures `uv` is installed.
    2. Creates `.venv` and installs all Python dependencies via `uv sync`.
    3. Copies `.env.example` -> `.env` (BYOK — no personal API keys shipped).
    4. Installs Desktop and Start Menu shortcuts with NOVA's custom icon.
    5. Launches NOVA Desktop into the First-Run API Key Setup Wizard.
#>

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot

Write-Host "[1/5] Checking for uv package manager..." -ForegroundColor Cyan
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "      uv not found — installing uv..." -ForegroundColor Yellow
    irm https://astral.sh/uv/install.ps1 | iex
    $env:Path = "$env:USERPROFILE\.local\bin;$env:USERPROFILE\.cargo\bin;$env:Path"
}
uv --version

Write-Host "[2/5] Creating virtual environment and installing dependencies..." -ForegroundColor Cyan
uv sync

Write-Host "[3/5] Initializing local .env configuration (Bring Your Own API Keys)..." -ForegroundColor Cyan
if (-not (Test-Path ".env")) {
    Copy-Item ".env.example" ".env"
    Write-Host "      Created .env from .env.example" -ForegroundColor Green
} else {
    Write-Host "      Existing .env preserved." -ForegroundColor DarkGray
}

Write-Host "[4/5] Checking optional offline fallback (Ollama + qwen2.5:1.5b)..." -ForegroundColor Cyan
$hasOllama = [bool](Get-Command ollama -ErrorAction SilentlyContinue)
if (-not $hasOllama) {
    $ans = Read-Host "      Ollama not found. Install Ollama for offline local LLM fallback? [y/N]"
    if ($ans -match "^[yY]") {
        if (Get-Command winget -ErrorAction SilentlyContinue) {
            Write-Host "      Installing Ollama via winget..." -ForegroundColor Yellow
            winget install -e --id Ollama.Ollama --accept-package-agreements --accept-source-agreements
            $env:Path = "$env:LOCALAPPDATA\Programs\Ollama;$env:Path"
            $hasOllama = [bool](Get-Command ollama -ErrorAction SilentlyContinue)
        } else {
            Write-Host "      Opening https://ollama.com/download in your browser..." -ForegroundColor Yellow
            Start-Process "https://ollama.com/download"
        }
    } else {
        Write-Host "      Skipping Ollama (NOVA will use your Gemini/Groq API keys)." -ForegroundColor DarkGray
    }
}

if ($hasOllama) {
    $models = (ollama list 2>$null) -join "`n"
    if ($models -notmatch "qwen2\.5:1\.5b") {
        $pullAns = Read-Host "      Pull lightweight local fallback model 'qwen2.5:1.5b' (~1 GB)? [Y/n]"
        if ($pullAns -notmatch "^[nN]") {
            Write-Host "      Downloading qwen2.5:1.5b..." -ForegroundColor Yellow
            ollama pull qwen2.5:1.5b
        }
    } else {
        Write-Host "      Ollama and qwen2.5:1.5b are already ready." -ForegroundColor Green
    }
}

Write-Host "[5/5] Installing Windows Desktop & Start Menu shortcuts..." -ForegroundColor Cyan
uv run --no-sync python scripts/install_desktop_shortcut.py

Write-Host ""
Write-Host "NOVA is installed! Launching NOVA Desktop..." -ForegroundColor Green
$PythonW = Join-Path $ProjectRoot ".venv\Scripts\pythonw.exe"
Start-Process -FilePath $PythonW -ArgumentList "-m", "nova.desktop.launcher" -WorkingDirectory $ProjectRoot
