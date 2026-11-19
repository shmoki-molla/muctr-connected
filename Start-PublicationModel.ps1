param([switch]$Background)
$ErrorActionPreference = 'Stop'
$projectRoot = $PSScriptRoot
$pythonPath = Join-Path $projectRoot 'processor/experiments/.venv/Scripts/python.exe'
$checkpointPath = Join-Path $projectRoot 'processor/experiments/.venv/article-int8-v2'
$envPath = Join-Path $projectRoot '.env'
if (!(Test-Path -LiteralPath $pythonPath) -or !(Test-Path -LiteralPath (Join-Path $checkpointPath 'model_int8.pt'))) {
    throw 'The experiment environment and verified article-int8-v2 weights are required. See processor/README.md.'
}
if (!(Test-Path -LiteralPath $envPath)) {
    Copy-Item -LiteralPath (Join-Path $projectRoot '.env.example') -Destination $envPath
}
$envText = [System.IO.File]::ReadAllText($envPath)
$tokenMatch = [regex]::Match($envText, '(?m)^PUBLICATION_MODEL_TOKEN=([^\r\n]*)')
if (!$tokenMatch.Success -or $tokenMatch.Groups[1].Value.Trim().Length -lt 32) {
    $randomBytes = New-Object byte[] 32
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($randomBytes) } finally { $rng.Dispose() }
    $modelToken = [Convert]::ToBase64String($randomBytes)
    if ($tokenMatch.Success) {
        $envText = $envText.Substring(0, $tokenMatch.Index) + 'PUBLICATION_MODEL_TOKEN=' + $modelToken + $envText.Substring($tokenMatch.Index + $tokenMatch.Length)
    } else { $envText += "`nPUBLICATION_MODEL_TOKEN=$modelToken`n" }
    [System.IO.File]::WriteAllText($envPath, $envText, (New-Object System.Text.UTF8Encoding $false))
}
$arguments = @('-u', '-m', 'publication_model.server', '--checkpoint', ('"' + $checkpointPath + '"'), '--env-file', ('"' + $envPath + '"'))
$currentEnv = [System.IO.File]::ReadAllText($envPath)
$modelToken = [regex]::Match($currentEnv, '(?m)^PUBLICATION_MODEL_TOKEN=([^\r\n]*)').Groups[1].Value.Trim().Trim('"').Trim("'")
try {
    $health = Invoke-RestMethod -Uri 'http://127.0.0.1:8091/health' -Headers @{ Authorization = "Bearer $modelToken" } -TimeoutSec 3
    if ($health.ready) { Write-Host 'Publication model is already running.'; return }
} catch { }
if ($Background) {
    $logRoot = Join-Path $projectRoot 'processor/experiments/.venv/publication-service'
    New-Item -ItemType Directory -Path $logRoot -Force | Out-Null
    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
    $arguments += @('--pid-file', ('"' + (Join-Path $logRoot 'service.pid') + '"'))
    $process = Start-Process -FilePath $pythonPath -ArgumentList $arguments -WorkingDirectory (Join-Path $projectRoot 'processor') -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $logRoot "$stamp.out.log") -RedirectStandardError (Join-Path $logRoot "$stamp.err.log")
    Write-Host "Publication model is starting. Actual server PID after startup: $logRoot/service.pid. Logs: $logRoot"
} else {
    Push-Location (Join-Path $projectRoot 'processor')
    try { & $pythonPath -u -m publication_model.server --checkpoint $checkpointPath --env-file $envPath }
    finally { Pop-Location }
}
