<#
.SYNOPSIS
    Optional post-install helper invoked by NOVA-Setup.exe to install Ollama and pull qwen2.5:1.5b.
#>

$ErrorActionPreference = "Continue"
Write-Host ""
Write-Host "==========================================================" -ForegroundColor Cyan
Write-Host "  NOVA Offline Fallback Setup (Ollama + qwen2.5:1.5b)" -ForegroundColor Cyan
Write-Host "==========================================================" -ForegroundColor Cyan
Write-Host ""

$hasOllama = [bool](Get-Command ollama -ErrorAction SilentlyContinue)
if (-not $hasOllama) {
    $ollamaDir = Join-Path $env:LOCALAPPDATA "Programs\Ollama"
    if (Test-Path (Join-Path $ollamaDir "ollama.exe")) {
        $env:Path = "$ollamaDir;$env:Path"
        $hasOllama = $true
    }
}

if (-not $hasOllama) {
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        Write-Host "[1/2] Installing Ollama via winget..." -ForegroundColor Yellow
        winget install -e --id Ollama.Ollama --accept-package-agreements --accept-source-agreements
        $env:Path = "$env:LOCALAPPDATA\Programs\Ollama;$env:Path"
        $hasOllama = [bool](Get-Command ollama -ErrorAction SilentlyContinue)
    }
    if (-not $hasOllama) {
        Write-Host "Could not auto-install Ollama via winget. Opening https://ollama.com/download ..." -ForegroundColor Yellow
        Start-Process "https://ollama.com/download"
        Read-Host "After installing Ollama, press Enter to pull qwen2.5:1.5b (or close this window to skip)"
        $env:Path = "$env:LOCALAPPDATA\Programs\Ollama;$env:Path"
        $hasOllama = [bool](Get-Command ollama -ErrorAction SilentlyContinue)
    }
}

if ($hasOllama) {
    Write-Host "[2/2] Pulling lightweight offline fallback model 'qwen2.5:1.5b' (~1 GB)..." -ForegroundColor Yellow
    ollama pull qwen2.5:1.5b
    Write-Host ""
    Write-Host "Offline local fallback is ready!" -ForegroundColor Green
} else {
    Write-Host "Skipping Ollama pull — NOVA will use your Gemini/Groq API keys." -ForegroundColor DarkGray
}
Start-Sleep -Seconds 2
