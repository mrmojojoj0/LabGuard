@echo off
setlocal

echo LabGuard components now have separate launchers:
echo Stopping listeners on ports 8000 and 5173, if present...
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "$listeners = netstat.exe -ano -p tcp | Select-String -Pattern '^\s*TCP\s+\S+:(8000|5173)\s+\S+\s+LISTENING\s+(\d+)\s*$'; $pids = $listeners | ForEach-Object { [int]$_.Matches[0].Groups[2].Value } | Sort-Object -Unique; foreach ($listenerPid in $pids) { Stop-Process -Id $listenerPid -Force -ErrorAction Stop; Write-Host ('Stopped PID ' + $listenerPid) }; if (-not $pids) { Write-Host 'No listeners found on ports 8000 or 5173.' }"
if errorlevel 1 (
  echo Could not stop one or more listeners. LabGuard launch was cancelled.
  pause
  exit /b 1
)

echo Starting LabGuard Server...
call "%~dp0Start-LabGuard-Server.bat"
if errorlevel 1 goto :launcher_failed

echo Starting LabGuard Dashboard...
call "%~dp0Start-LabGuard-Dashboard.bat"
if errorlevel 1 goto :launcher_failed


@REM echo Building and restarting LabGuard Client...
@REM call "%~dp0Build-And-Restart-LabGuard-Client.bat"
@REM if errorlevel 1 goto :launcher_failed


echo Building and restarting LabGuard Client...
call cloudflared tunnel run
if errorlevel 1 goto :launcher_failed

echo See "%~dp0..\docs\LabGuard_LAN_Deployment.md" for local and LAN configuration.
pause
exit /b 0

:launcher_failed
set "LAUNCH_ERROR=%errorlevel%"
echo A LabGuard launcher failed with exit code %LAUNCH_ERROR%.
pause
exit /b %LAUNCH_ERROR%
