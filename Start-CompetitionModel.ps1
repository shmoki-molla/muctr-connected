param([switch]$Background, [switch]$Restart)
$ErrorActionPreference = 'Stop'
$projectRoot = $PSScriptRoot
$pythonPath = Join-Path $projectRoot 'processor/experiments/.venv/Scripts/python.exe'
$envPath = Join-Path $projectRoot '.env'
if (!(Test-Path -LiteralPath $pythonPath)) { throw 'Project Python environment is required.' }
if (!(Test-Path -LiteralPath $envPath)) { Copy-Item -LiteralPath (Join-Path $projectRoot '.env.example') -Destination $envPath }
$envText = [System.IO.File]::ReadAllText($envPath)
$tokenMatch = [regex]::Match($envText, '(?m)^COMPETITION_MODEL_TOKEN=([^\r\n]*)')
if (!$tokenMatch.Success -or $tokenMatch.Groups[1].Value.Trim().Trim('"').Trim("'").Length -lt 32) {
    $randomBytes = New-Object byte[] 32
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($randomBytes) } finally { $rng.Dispose() }
    $modelToken = [Convert]::ToBase64String($randomBytes)
    if ($tokenMatch.Success) { $envText = $envText.Substring(0, $tokenMatch.Index) + 'COMPETITION_MODEL_TOKEN=' + $modelToken + $envText.Substring($tokenMatch.Index + $tokenMatch.Length) }
    else { $envText += "`nCOMPETITION_MODEL_TOKEN=$modelToken`n" }
    [System.IO.File]::WriteAllText($envPath, $envText, (New-Object System.Text.UTF8Encoding $false))
}
$modelToken = [regex]::Match($envText, '(?m)^COMPETITION_MODEL_TOKEN=([^\r\n]*)').Groups[1].Value.Trim().Trim('"').Trim("'")
if ($Restart) {
    $owned = @(Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'python.exe' -and $_.CommandLine -like '*-m competition_model.server*' -and $_.CommandLine.Contains($projectRoot) })
    $ownedIds = @($owned | ForEach-Object { $_.ProcessId })
    $children = @(Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'llama-server.exe' -and $_.ParentProcessId -in $ownedIds -and $_.ExecutablePath -and $_.ExecutablePath.StartsWith((Join-Path $projectRoot '.tools'), [StringComparison]::OrdinalIgnoreCase) })
    foreach ($child in $children) { Stop-Process -Id $child.ProcessId -ErrorAction SilentlyContinue }
    foreach ($process in $owned) { Stop-Process -Id $process.ProcessId -ErrorAction SilentlyContinue }
}
try {
    $health = Invoke-RestMethod -Uri 'http://127.0.0.1:8092/health' -Headers @{ Authorization = "Bearer $modelToken" } -TimeoutSec 3
    if ($health.ready -and $health.model_version -eq 'competition-criteria-v3') { Write-Host 'Competition model is already running.'; return }
} catch { }
$arguments = @('-u', '-m', 'competition_model.server', '--env-file', ('"' + $envPath + '"'))
if ($Background) {
    $logRoot = Join-Path $projectRoot 'processor/experiments/.venv/competition-service'
    New-Item -ItemType Directory -Path $logRoot -Force | Out-Null
    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
    Start-Process -FilePath $pythonPath -ArgumentList $arguments -WorkingDirectory (Join-Path $projectRoot 'processor') -WindowStyle Hidden -RedirectStandardOutput (Join-Path $logRoot "$stamp.out.log") -RedirectStandardError (Join-Path $logRoot "$stamp.err.log") | Out-Null
    Write-Host 'Competition model is starting on port 8092 (GPU only).'
} else {
    Push-Location (Join-Path $projectRoot 'processor')
    try { & $pythonPath -u -m competition_model.server --env-file $envPath }
    finally { Pop-Location }
}
