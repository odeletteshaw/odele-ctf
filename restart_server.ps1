# restart_server.ps1 — 重启 odele-ctf Web 控制台（Windows 版）
# 杀掉监听 8765 的旧后端进程，再拉起一个；日志写 $env:TEMP\odele-server.log
# 若 PowerShell 禁止执行脚本，运行：powershell -ExecutionPolicy Bypass -File .\restart_server.ps1
$ErrorActionPreference = "Continue"
Set-Location $PSScriptRoot

# 用端口占用找 PID（比按进程名匹配可靠），逐个杀掉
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

Write-Host "Web 控制台已启动：http://127.0.0.1:8765"
Write-Host ("pid: {0}    日志: {1}" -f $proc.Id, $log)
