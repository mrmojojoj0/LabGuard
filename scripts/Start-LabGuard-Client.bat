@echo off
setlocal

set "ROOT=%~dp0..\"
set "CLIENT_ROOT=%ROOT%labguard-client"
set "PYTHON="
set "SERVICE=LabGuardAgent"
set "LOG=C:\ProgramData\LabGuard\labguard-agent.log"

title LabGuard Service Restart

:: Check for Administrator privileges.
net session >nul 2>&1
if not "%errorlevel%"=="0" (
    echo Requesting Administrator privileges...
    powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)

for /f "usebackq delims=" %%P in (`py -3.12 -c "import sys; print(sys.executable)" 2^>nul`) do set "PYTHON=%%P"

if not defined PYTHON (
    echo ERROR: Python 3.12 was not found through the Windows Python launcher.
    pause
    exit /b 1
)

"%PYTHON%" -c "import sys; raise SystemExit(0 if sys.prefix == sys.base_prefix else 1)"
if errorlevel 1 (
    echo ERROR: Python 3.12 resolved to a virtual environment.
    echo Install and use a system-wide Python 3.12 installation instead.
    pause
    exit /b 1
)

echo.
echo === LabGuard: stopping service ===
"%PYTHON%" -m labguard_client.cli service stop
if errorlevel 1 (
    echo WARNING: Stop command returned an error. Checking service state...
    sc.exe query "%SERVICE%"
)

echo.
echo === LabGuard: starting service ===
"%PYTHON%" -m labguard_client.cli service start
if errorlevel 1 (
    echo ERROR: Service start command failed.
    goto show_logs
)

echo.
echo === LabGuard: service status ===
sc.exe queryex "%SERVICE%"

:show_logs
echo.
echo === Latest LabGuard agent log entries ===
if exist "%LOG%" (
    powershell -NoProfile -Command "Get-Content -LiteralPath '%LOG%' -Tail 40"
) else (
    echo Log file not found: %LOG%
)

echo.
echo Restart check complete.
pause
