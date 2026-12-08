param([switch]$SkipImage)
$ErrorActionPreference = 'Stop'
Push-Location $PSScriptRoot
try {
    if (-not (Test-Path -LiteralPath '.venv\Scripts\python.exe')) { python -m venv .venv }
    & '.\.venv\Scripts\python.exe' -m pip install -r requirements.txt
    if ($LASTEXITCODE -ne 0) { throw 'Python dependency installation failed.' }
    if (-not $SkipImage) {
        docker build --tag virtual-game-agent:local .
        if ($LASTEXITCODE -ne 0) { throw 'Image build failed. Check Docker Desktop is running.' }
    }
} finally { Pop-Location }
