@echo off
setlocal
cd /d "%~dp0"

REM Kill the old backend process listening on 8765
for /f "tokens=5" %%a in ('netstat -ano ^| findstr :8765 ^| findstr LISTENING') do (
    taskkill /F /PID %%a >nul 2>&1
)
timeout /t 1 /nobreak >nul

set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"

set "LOG=%TEMP%\odele-server.log"
start /b "" "%PY%" -m backend.app > "%LOG%" 2>&1

echo Web console started: http://127.0.0.1:8765
echo Log: %LOG%
endlocal
