@echo off
setlocal
title AIVALA Server - Live Logs
echo =========================================================
echo  Starting AIVALA Local GPU AI Server ^& ngrok Mobile Tunnel
echo =========================================================
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] .venv is missing. Run: python setup_local_ai.py
    set "EXIT_CODE=1"
    goto :failed
)

set "AIVALA_SERVER_CONSOLE=1"
set "PYTHONUNBUFFERED=1"
chcp 65001 >nul
powershell.exe -NoLogo -NoProfile -Command "$dir = New-Item -ItemType Directory -Path (Join-Path (Get-Location) '.tools\logs') -Force -ErrorAction Stop; $log = Join-Path $dir.FullName ('server-' + (Get-Date -Format yyyyMMdd-HHmmss-fff) + '.log'); Write-Host ('Writing live logs to ' + $log); & $env:ComSpec /d /c '.venv\Scripts\python.exe -u start_local_ai.py 2>&1' | Tee-Object -FilePath $log; exit $LASTEXITCODE"
set "EXIT_CODE=%ERRORLEVEL%"
if "%EXIT_CODE%"=="0" exit /b 0

:failed
echo.
echo [ERROR] AIVALA startup stopped with exit code %EXIT_CODE%.
echo Review the messages above, then run setup_local_ai.py if a dependency is missing.
pause
exit /b %EXIT_CODE%
