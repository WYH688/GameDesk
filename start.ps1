param([int]$Port = 8777)
$ErrorActionPreference = 'Stop'
$gamePython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $gamePython)) { throw 'Run setup.ps1 first.' }
$gameOldKey = $env:OPENAI_API_KEY
$gameOldKeySource = $env:VGA_API_KEY_SOURCE
$gameOldPort = $env:VGA_PORT
$gameSecret = $null
$gamePointer = [IntPtr]::Zero
try {
    if ($env:OPENAI_API_KEY) {
        # Caller-provided keys are environment overrides, regardless of any
        # inherited source marker left by another launcher.
        $env:VGA_API_KEY_SOURCE = 'environment'
    } else {
        $env:VGA_API_KEY_SOURCE = 'none'
        $gameKeyPath = Join-Path $PSScriptRoot '.secrets\api-key.dpapi'
        $gameKeyDisabled = Join-Path $PSScriptRoot '.secrets\api-key.disabled'
        if (-not (Test-Path -LiteralPath $gameKeyPath)) {
            if (-not (Test-Path -LiteralPath $gameKeyDisabled)) {
                $gameKeyPath = Join-Path $PSScriptRoot '..\web-game-player\.secrets\api-key.dpapi'
            } else {
                $gameKeyPath = $null
            }
        }
        if ($gameKeyPath -and (Test-Path -LiteralPath $gameKeyPath)) {
            $gameSecret = ConvertTo-SecureString -String ((Get-Content -LiteralPath $gameKeyPath -Raw).Trim())
            $gamePointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($gameSecret)
            $env:OPENAI_API_KEY = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($gamePointer)
            if ($env:OPENAI_API_KEY) { $env:VGA_API_KEY_SOURCE = 'dpapi' }
        } else { Write-Warning 'No API key configured; viewing/manual control still works.' }
    }
    $env:VGA_PORT = "$Port"
    Push-Location $PSScriptRoot
    try { & $gamePython -m game_desktop.server; $gameExit = $LASTEXITCODE }
    finally { Pop-Location }
} finally {
    $env:OPENAI_API_KEY = $gameOldKey
    $env:VGA_API_KEY_SOURCE = $gameOldKeySource
    $env:VGA_PORT = $gameOldPort
    if ($gamePointer -ne [IntPtr]::Zero) { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($gamePointer) }
    if ($gameSecret) { $gameSecret.Dispose() }
}
exit $gameExit
