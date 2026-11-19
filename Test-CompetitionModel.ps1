param(
    [string]$Document = (Join-Path $PSScriptRoot '../dataset/olympiad_requirements_sample.docx'),
    [string]$Model = (Join-Path $PSScriptRoot 'models/Qwen3.5-0.8B-Q4_K_M.gguf'),
    [ValidateSet('auto', 'gpu', 'cpu')][string]$Device = 'gpu',
    [string]$Output,
    [string]$Instructions,
    [string]$SystemPrompt,
    [string]$Examples
)
$ErrorActionPreference = 'Stop'
if ($Instructions -and $SystemPrompt) { throw 'Use either -Instructions or -SystemPrompt.' }
if (!$Instructions -and !$SystemPrompt) { $SystemPrompt = Join-Path $PSScriptRoot 'processor/experiments/prompts/competition_short_v1.txt' }
$pythonPath = Join-Path $PSScriptRoot 'processor/experiments/.venv/Scripts/python.exe'
if (!(Test-Path -LiteralPath $pythonPath)) { throw 'The project Python environment with python-docx is required.' }
if (!(Test-Path -LiteralPath $Document) -or !(Test-Path -LiteralPath $Model)) { throw 'Document or GGUF model was not found.' }
$installation = Join-Path $PSScriptRoot '.tools/llama.cpp/b12329/installation.json'
if (!(Test-Path -LiteralPath $installation)) { & (Join-Path $PSScriptRoot 'Install-LlamaCpp.ps1') -Offline }
if (!$Output) { $Output = Join-Path $PSScriptRoot ('processor/experiments/results/competition-qwen35-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff')) }
$probe = Join-Path $PSScriptRoot 'processor/experiments/probe_competition_llamacpp.py'
$probeArguments = @('-u', $probe, $Document, '--model', $Model, '--installation', $installation, '--device', $Device, '--source-ids', '--one-field', '--prompt-style', 'question', '--max-new-tokens', '900', '--output', $Output)
if ($Instructions) { $probeArguments += @('--instruction-file', $Instructions) }
if ($SystemPrompt) { $probeArguments += @('--system-prompt-file', $SystemPrompt) }
if ($Examples) { $probeArguments += @('--examples-file', $Examples) }
& $pythonPath @probeArguments
if ($LASTEXITCODE -ne 0) { throw 'The experiment failed. Inspect its runtime logs; previous results and weights were preserved.' }
Write-Host "Saved experiment: $Output"
