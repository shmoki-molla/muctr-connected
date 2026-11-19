param([string]$Release = 'b12329', [switch]$Offline)
$ErrorActionPreference = 'Stop'
if ($Release -notmatch '^b\d+$') { throw 'Expected an official llama.cpp build tag, for example b12329.' }
$installRoot = Join-Path $PSScriptRoot ".tools/llama.cpp/$Release"
New-Item -ItemType Directory -Path $installRoot -Force | Out-Null
if ($Offline) {
    $localManifest = @{ release = $Release; source = 'manually downloaded portable builds'; backends = @{} }
    foreach ($backend in @('vulkan', 'cpu')) {
        $backendRoot = Join-Path $installRoot $backend
        $server = Get-ChildItem -LiteralPath $backendRoot -Filter llama-server.exe -File -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1
        if (!$server) {
            if ($backend -eq 'cpu') { throw "Extract the complete CPU archive into $backendRoot first." }
            Write-Host 'GPU build not found; only CPU will be available.'
            continue
        }
        $versionText = (& $server.FullName --version 2>&1 | Out-String).Trim()
        if ($LASTEXITCODE -ne 0 -or $versionText -notmatch ('build\s+' + $Release.Substring(1) + '\b')) { throw "Unexpected llama.cpp version in $backendRoot" }
        $localManifest.backends[$backend] = @{ server = $server.FullName; version = $versionText; server_sha256 = (Get-FileHash -LiteralPath $server.FullName).Hash.ToLowerInvariant() }
    }
    $localManifest | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath (Join-Path $installRoot 'installation.json') -Encoding utf8
    Write-Host 'Registered local GPU and CPU builds; no download performed.'
    return
}
$releaseInfo = Invoke-RestMethod -Uri "https://api.github.com/repos/ggml-org/llama.cpp/releases/tags/$Release" -TimeoutSec 30
$manifest = @{ release = $Release; source = $releaseInfo.html_url; backends = @{} }
# Vulkan supports NVIDIA, AMD and Intel GPUs without installing CUDA. A
# separate CPU build is always present for machines with no working GPU.
foreach ($backend in @('vulkan', 'cpu')) {
    $assetName = "llama-$Release-bin-win-$backend-x64.zip"
    $asset = $releaseInfo.assets | Where-Object { $_.name -eq $assetName } | Select-Object -First 1
    if (!$asset -or $asset.digest -notmatch '^sha256:[a-f0-9]{64}$') { throw "Missing verified official asset: $assetName" }
    $archive = Join-Path $installRoot ($assetName + '.verified.zip')
    $expectedHash = $asset.digest.Substring(7)
    if (!(Test-Path -LiteralPath $archive) -or (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash.ToLowerInvariant() -ne $expectedHash) {
        Write-Host "Downloading official llama.cpp $backend build..."
        # The API host may remain reachable when github.com DNS is unavailable.
        Invoke-WebRequest -Uri ($asset.url + '?download=1') -Headers @{ Accept = 'application/octet-stream' } -OutFile $archive -TimeoutSec 120
    }
    if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash.ToLowerInvariant() -ne $expectedHash) { throw "Checksum mismatch: $assetName" }
    $backendRoot = Join-Path $installRoot $backend
    Expand-Archive -LiteralPath $archive -DestinationPath $backendRoot -Force
    $server = Get-ChildItem -LiteralPath $backendRoot -Filter llama-server.exe -File -Recurse | Select-Object -First 1
    if (!$server) { throw "llama-server.exe missing in $assetName" }
    $manifest.backends[$backend] = @{ server = $server.FullName; asset = $assetName; sha256 = $expectedHash }
}
$manifest | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath (Join-Path $installRoot 'installation.json') -Encoding utf8
Write-Host "llama.cpp installed: $installRoot"
