# Booth installer. Everything goes inside this folder (runtime\), nothing is installed system-wide.
#   -Clone        also install the optional voice-cloning engine (Chatterbox)
#   -Speech       also download the speech-recognition model for subtitles now (otherwise on first use)
#   -Gpu          install the NVIDIA CUDA build of PyTorch for faster voices (needs an NVIDIA card)
param([switch]$Clone, [switch]$Speech, [switch]$Gpu)
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$Root     = Split-Path -Parent $PSScriptRoot
$Runtime  = Join-Path $Root "runtime"
$UvDir    = Join-Path $Runtime "uv"
$Uv       = Join-Path $UvDir "uv.exe"
$Venv     = Join-Path $Runtime "venv"
$Py       = Join-Path $Venv "Scripts\python.exe"
$Steps    = 5 + [int]$Speech.IsPresent
$n        = 0
function Step($t) { $script:n++; Write-Host ""; Write-Host "[$script:n/$Steps] $t" -ForegroundColor Cyan }
function Run($exe, [string[]]$a) { & $exe @a; if ($LASTEXITCODE -ne 0) { throw "Command failed ($LASTEXITCODE): $exe $($a -join ' ')" } }
function Verify($file, $sha) {
  $got = (Get-FileHash -Algorithm SHA256 -LiteralPath $file).Hash.ToLower()
  if ($got -ne $sha) { Remove-Item -LiteralPath $file -Force; throw "Downloaded file failed its integrity check ($(Split-Path -Leaf $file)). Check your connection and run the installer again." }
}

# Pinned downloads (SHA-256 published by the projects; a changed file is rejected)
$UvVersion = "0.11.32"
$UvUrl     = "https://github.com/astral-sh/uv/releases/download/$UvVersion/uv-x86_64-pc-windows-msvc.zip"
$UvSha     = "acfde570451cfdb8689fa159a138ee805ba4e241c466432750302c86254b0984"
$SpacyUrl  = "https://github.com/explosion/spacy-models/releases/download/en_core_web_sm-3.8.0/en_core_web_sm-3.8.0-py3-none-any.whl"
$SpacySha  = "1932429db727d4bff3deed6b34cfc05df17794f4a52eeb26cf8928f7c1a0fb85"

try {
  if (-not [Environment]::Is64BitOperatingSystem) { throw "Booth needs 64-bit Windows 10 or 11." }
  New-Item -ItemType Directory -Force -Path $Runtime, $UvDir | Out-Null
  $env:UV_PYTHON_INSTALL_DIR = Join-Path $Runtime "python"
  $env:UV_CACHE_DIR = Join-Path $Runtime "cache"

  Step "Getting the installer tool (uv $UvVersion)"
  if (-not (Test-Path $Uv)) {
    $zip = Join-Path $Runtime "uv.zip"
    Invoke-WebRequest -Uri $UvUrl -OutFile $zip -UseBasicParsing
    Verify $zip $UvSha
    Expand-Archive -LiteralPath $zip -DestinationPath $UvDir -Force
    Remove-Item $zip -Force
  } else { Write-Host "Already there." }

  Step "Setting up Python 3.12 (private copy, about 40 MB)"
  Run $Uv @("python", "install", "3.12")
  if (-not (Test-Path $Py)) { Run $Uv @("venv", $Venv, "--python", "3.12") } else { Write-Host "Already there." }

  $lock = if ($Clone) { "clone.lock.txt" } else { "base.lock.txt" }
  Step "Installing Booth's components (large download: about 1 GB for the voice engine)"
  # Everything is a ready-made Windows build (no compiler needed); --only-binary makes that a hard rule.
  Run $Uv @("pip", "install", "--python", $Py, "--no-deps", "--require-hashes", "--only-binary", ":all:", "-r", (Join-Path $Root "requirements\$lock"))
  Run $Uv @("pip", "install", "--python", $Py, "--no-deps", (Join-Path $Root "setup\wheels\docopt-0.6.2-py2.py3-none-any.whl"))
  if ($Gpu) {
    $smi = Get-Command nvidia-smi -ErrorAction SilentlyContinue
    if ($smi) {
      Write-Host "NVIDIA GPU found. Installing the CUDA build of PyTorch (about 2.5 GB). If this fails, Booth still works on the CPU."
      try { Run $Uv @("pip", "install", "--python", $Py, "--reinstall-package", "torch", "torch==2.6.0", "--index-url", "https://download.pytorch.org/whl/cu124") }
      catch { Write-Host "Skipped the GPU build: $($_.Exception.Message)" -ForegroundColor Yellow }
    } else { Write-Host "No NVIDIA GPU detected. Skipping the CUDA build." -ForegroundColor Yellow }
  }

  Step "Installing the English language data (spaCy, checked against a known hash)"
  $whl = Join-Path $Runtime "en_core_web_sm-3.8.0-py3-none-any.whl"
  if (-not (Test-Path $whl)) { Invoke-WebRequest -Uri $SpacyUrl -OutFile $whl -UseBasicParsing }
  Verify $whl $SpacySha
  Run $Uv @("pip", "install", "--python", $Py, "--no-deps", $whl)

  Step "Downloading the default voices (about 330 MB)"
  & $Py (Join-Path $Root "setup\download_models.py") --kokoro
  if ($LASTEXITCODE -ne 0) { Write-Host "The voices will download the first time you press Render." -ForegroundColor Yellow }

  if ($Speech) {
    Step "Downloading the speech model for subtitles (about 480 MB)"
    & $Py (Join-Path $Root "setup\download_models.py") --whisper small.en
    if ($LASTEXITCODE -ne 0) { Write-Host "It will download the first time you transcribe." -ForegroundColor Yellow }
  }

  $n = $Steps
  Write-Host ""
  Write-Host "All done. Double-click 'Start Booth.bat' to open the app." -ForegroundColor Green
  if (-not $Clone) { Write-Host "Optional: 'Install Voice Clone (optional).bat' adds voice cloning." }
  exit 0
}
catch {
  Write-Host ""
  Write-Host "Setup stopped: $($_.Exception.Message)" -ForegroundColor Red
  Write-Host "Nothing was installed outside this folder. Fix the problem above and run the installer again; it resumes where it stopped."
  exit 1
}
