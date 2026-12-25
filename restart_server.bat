@echo off
setlocal
cd /d "%~dp0"

REM 杀掉监听 8765 的旧后端进程
for /f "tokens=5" %%a in ('netstat -ano ^| findstr :8765 ^| findstr LISTENING') do (
    taskkill /F /PID %%a >nul 2>&1
)
timeout /t 1 /nobreak >nul

set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"

set "LOG=%TEMP%\odele-server.log"
start /b "" "%PY%" -m backend.app > "%LOG%" 2>&1

echo Web 控制台已启动：http://127.0.0.1:8765
echo 日志: %LOG%
endlocal
