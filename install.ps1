# One-command setup for Windows 10/11 (x64). Safe to run again.
#
#   $env:ATVENO_WALLET   0x... reward address (required on a new machine)
#   $env:ATVENO_WORKER   machine name (optional, defaults to the host name)
#   $env:ATVENO_TOKEN    personal ingest token from atveno.space/miner (optional)
#   $env:ATVENO_DIR      install directory (optional)
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

$Repo = "https://github.com/gdkiddd/atveno-miner-dashboard"
$Branch = "main"

if ($env:PROCESSOR_ARCHITECTURE -eq "ARM64") { throw "Windows on ARM is not supported by the official miner." }

if ($env:ATVENO_DIR) { $Dir = $env:ATVENO_DIR }
elseif (Test-Path "$HOME\projects\atveno-miner-dashboard\server.py") { $Dir = "$HOME\projects\atveno-miner-dashboard" }
else { $Dir = "$HOME\atveno-miner-dashboard" }

$Git = Get-Command git -ErrorAction SilentlyContinue
if ($env:ATVENO_SKIP_FETCH) {
  Write-Host "==> Using the code in $Dir as it is"
} elseif ((Test-Path "$Dir\.git") -and $Git) {
  Write-Host "==> Updating $Dir"
  & git -C $Dir pull --ff-only
  if ($LASTEXITCODE -ne 0) { Write-Host "==> Could not update (local changes?). Continuing with the current code." }
} else {
  Write-Host "==> Downloading the dashboard to $Dir"
  $Tmp = Join-Path $env:TEMP ("atveno-" + [guid]::NewGuid().ToString("N"))
  New-Item -ItemType Directory -Force -Path $Tmp, $Dir | Out-Null
  Invoke-WebRequest -UseBasicParsing "$Repo/archive/refs/heads/$Branch.zip" -OutFile "$Tmp\src.zip"
  Expand-Archive "$Tmp\src.zip" -DestinationPath $Tmp -Force
  Copy-Item "$Tmp\atveno-miner-dashboard-$Branch\*" $Dir -Recurse -Force
  Remove-Item $Tmp -Recurse -Force
}
if (-not (Test-Path "$Dir\deploy.py")) { throw "$Dir has no deploy.py. Update that copy, or set ATVENO_DIR to a new directory." }
Set-Location $Dir

$Py = "$Dir\.venv\Scripts\python.exe"
$Ready = $false
if (Test-Path $Py) {
  & $Py -c "import importlib.util, sys; sys.exit(importlib.util.find_spec('psutil') is None)"
  $Ready = ($LASTEXITCODE -eq 0)
}
if (-not $Ready) {
  Write-Host "==> Preparing Python"
  # uv brings its own Python, without administrator rights.
  $UvDir = "$env:LOCALAPPDATA\atveno\uv"
  if (-not (Test-Path "$UvDir\uv.exe")) {
    $env:UV_INSTALL_DIR = $UvDir
    $env:UV_NO_MODIFY_PATH = "1"
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/install.ps1 | iex"
    if ($LASTEXITCODE -ne 0) { throw "Installing uv failed." }
  }
  & "$UvDir\uv.exe" venv --clear --python 3.12 .venv
  if ($LASTEXITCODE -ne 0) { throw "Creating the Python environment failed." }
  & "$UvDir\uv.exe" pip install --python $Py -r requirements.txt
  if ($LASTEXITCODE -ne 0) { throw "Installing Python packages failed." }
}

& $Py -B "$Dir\deploy.py"
exit $LASTEXITCODE
