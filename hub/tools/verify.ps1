# One-shot self-check for each review round: syntax + unit tests + CLI smoke
# Usage: pwsh -NoProfile -File tools\verify.ps1
# Keep this file ASCII-only: Windows PowerShell 5.1 reads BOM-less UTF-8 as ANSI.
$ErrorActionPreference = 'Continue'
$root = Split-Path -Parent $PSScriptRoot
$demo = Join-Path $root 'demo'
Push-Location $demo
$ok = $true

Write-Host '=== 1/3 syntax check ==='
$py = python -c "import py_compile; py_compile.compile('top_words.py', doraise=True); py_compile.compile('test_top_words.py', doraise=True); print('OK')" 2>&1
if ($LASTEXITCODE -ne 0) { $ok = $false; Write-Host $py }
else { Write-Host $py }

Write-Host '=== 2/3 unit tests ==='
$t = python test_top_words.py 2>&1
if ($LASTEXITCODE -ne 0) { $ok = $false; $t | ForEach-Object { Write-Host $_ } }
else { $t | ForEach-Object { Write-Host $_ } }

Write-Host '=== 3/3 CLI smoke ==='
$cli = 'apple banana apple cherry apple banana date' | python top_words.py -n 2 2>&1
$expect = "apple: 3`nbanana: 2"
if (($cli -join "`n") -eq $expect) { $cli | ForEach-Object { Write-Host $_ } }
else { $ok = $false; Write-Host "CLI output mismatch: $cli" }

Pop-Location
if ($ok) { Write-Host 'PASS - ready to commit and push'; exit 0 }
Write-Host 'FAIL - do not push'; exit 1
