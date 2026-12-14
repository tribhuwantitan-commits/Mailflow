# MailFlow — apne PC par ek command se chalao (Windows).
#
# Ye script wahi kaam karta hai jo Linux/macOS par `scripts/demo-local.sh` karta hai,
# par Windows ke liye: Python dhoondhta hai, venv banata hai, dependencies install
# karta hai, aur dashboard ka link deta hai. Kuch type nahi karna padta.
#
# Chalane ka tareeka (PowerShell, repo folder mein):
#   powershell -NoProfile -ExecutionPolicy Bypass -File .\START.ps1
#
# Repo pehle se hona chahiye (ZIP extract kiya hua). Ye script git clone nahi karta —
# jo folder hai wahi use karta hai, taaki ZIP route aur clone route dono chalein.
#
# Dobara chalane par steps 1-3 skip ho jaate hain, sirf dashboard chalta hai.

$ErrorActionPreference = 'Stop'

$Root    = Split-Path -Parent $MyInvocation.MyCommand.Path
$Backend = Join-Path $Root 'backend'
$Venv    = Join-Path $Backend '.venv'
$VenvPy  = Join-Path $Venv 'Scripts\python.exe'

function Step($n, $text) { Write-Host ""; Write-Host "[$n] $text" -ForegroundColor Cyan }
function Ok($text)       { Write-Host "    OK  $text" -ForegroundColor Green }
function Bad($text)      { Write-Host "    ERR $text" -ForegroundColor Red }
function Ask($text)      { Write-Host "    ->  $text" -ForegroundColor Yellow }

Write-Host ""
Write-Host "============================================" -ForegroundColor White
Write-Host " MailFlow — local setup" -ForegroundColor White
Write-Host "============================================" -ForegroundColor White
Write-Host " folder: $Root"

if (-not (Test-Path (Join-Path $Backend 'app\main.py'))) {
  Bad "backend\app\main.py nahi mila"
  Ask 'START.ps1 ko repo root mein rakho (backend\ folder ke saath, uske andar nahi)'
  exit 1
}

# ------------------------------------------------------------------ 1. python
Step 1 'Python check'

$python = $null
foreach ($candidate in @('python', 'py -3', 'python3')) {
  try {
    $version = & cmd /c "$candidate --version 2>&1"
    if ($version -match 'Python 3\.(1[1-9]|[2-9][0-9])') { $python = $candidate; break }
  } catch { }
}

if (-not $python) {
  Bad 'Python 3.11+ nahi mila'
  Ask 'https://www.python.org/downloads/ se install karo'
  Ask '"Add python.exe to PATH" ka box TICK karna'
  Ask 'Install ke baad naya PowerShell kholo, phir ye script dobara chalao'
  exit 1
}
Ok ("{0} -> {1}" -f $python, (& cmd /c "$python --version 2>&1"))

# -------------------------------------------------------------------- 2. venv
Step 2 'Virtual environment'

if (Test-Path $VenvPy) {
  Ok 'venv pehle se hai'
} else {
  Ask 'pehli baar — 1 minute'
  & cmd /c "$python -m venv `"$Venv`""
  if ($LASTEXITCODE -ne 0) { Bad 'venv nahi bana'; exit 1 }
  Ok 'venv ban gaya'
}

# ------------------------------------------------------------------- 3. deps
Step 3 'Dependencies'

& cmd /c "`"$VenvPy`" -c `"import fastapi, sqlalchemy, uvicorn`" 2>NUL" | Out-Null
if ($LASTEXITCODE -ne 0) {
  Ask 'packages install kar raha hoon — 2-3 minute'
  & cmd /c "`"$VenvPy`" -m pip install --quiet --upgrade pip"
  & cmd /c "`"$VenvPy`" -m pip install --quiet -e `"$Backend[dev]`""
  if ($LASTEXITCODE -ne 0) { Bad 'install fail hua — error upar dekho'; exit 1 }
  Ok 'packages install ho gaye'
} else {
  Ok 'packages pehle se hain'
}

# -------------------------------------------------------------------- 4. run
Step 4 'Dashboard chalu'

$Viewer = Join-Path $Root 'view.py'
if (-not (Test-Path $Viewer)) {
  Bad "view.py nahi mila: $Viewer"
  Ask 'view.py repo root mein hona chahiye'
  exit 1
}

Write-Host ""
Write-Host "    Link aane wala hai. Band karna ho to Ctrl+C." -ForegroundColor Yellow
Write-Host ""

Set-Location $Root
& $VenvPy $Viewer
