# restart_server.ps1 — restart the odele-ctf web console (Windows)
# Kill the old backend process listening on 8765, then start a new one; log to $env:TEMP\odele-server.log
# If PowerShell blocks script execution, run: powershell -ExecutionPolicy Bypass -File .\restart_server.ps1
$ErrorActionPreference = "Continue"
Set-Location $PSScriptRoot

# Find the PID by port ownership (more reliable than matching by process name), and kill each
Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue |
    Select-Object -ExpandProperty OwningProcess -Unique |
    ForEach-Object {
        try { Stop-Process -Id $_ -Force -ErrorAction SilentlyContinue } catch {}
    }
Start-Sleep -Milliseconds 500

$python = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) { $python = "python" }

$log = Join-Path $env:TEMP "odele-server.log"
$proc = Start-Process -FilePath $python -ArgumentList "-m", "backend.app" `
    -WorkingDirectory $PSScriptRoot `
    -RedirectStandardOutput $log -RedirectStandardError $log `
    -WindowStyle Hidden -PassThru

Write-Host "Web console started: http://127.0.0.1:8765"
Write-Host ("pid: {0}    log: {1}" -f $proc.Id, $log)
