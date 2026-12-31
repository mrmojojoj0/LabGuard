@echo off
setlocal EnableExtensions

set "SCRIPT_DIR=%~dp0"
set "PYTHON="
set "STATE_DIR=%ProgramData%\LabGuard"
set "IDENTITY=%STATE_DIR%\identity.json"
set "SERVICE=LabGuardAgent"
set "WHEEL="
set "SERVER_URL="
set "TRANSPORT_FLAG="
set "SERVICE_WAS_RUNNING=0"
set "KEEP_SERVICE_STOPPED=0"

title LabGuard Client Wheel Installer

:: Service installation and machine-scope identity setup require elevation.
powershell -NoProfile -Command "$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent()); if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { exit 1 }" >nul 2>&1
if errorlevel 1 (
    echo Requesting Administrator privileges...
    powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath $env:ComSpec -ArgumentList '/k', '""%~f0""' -Verb RunAs"
    exit /b
)

for /f "usebackq delims=" %%P in (`py -3.12 -c "import sys; print(sys.executable)" 2^>nul`) do set "PYTHON=%%P"
if not defined PYTHON (
    echo ERROR: Python 3.12 was not found through the Windows Python launcher.
    echo Install Python 3.12 for all users, then run this installer again.
    goto failed
)

"%PYTHON%" -c "import sys; raise SystemExit(0 if sys.prefix == sys.base_prefix else 1)"
if errorlevel 1 (
    echo ERROR: Python 3.12 resolved to a virtual environment.
    echo Install and use a system-wide Python 3.12 installation.
    goto failed
)

:main_menu
echo.
echo ================= LabGuard Client =================
echo 1. Fresh setup from a wheel
echo 2. Install or update the client wheel
echo 3. Build a wheel from source
echo 4. Reset device identity and set up from scratch
echo 5. Manage the Windows service
echo 6. Exit
echo ===================================================
choice /C 123456 /N /M "Select an option: "
if errorlevel 6 goto finished
if errorlevel 5 goto service_menu
if errorlevel 4 goto reset_identity
if errorlevel 3 goto build_wheel
if errorlevel 2 goto package_update
if errorlevel 1 goto fresh_setup

:build_wheel
set "CLIENT_ROOT=%SCRIPT_DIR%..\labguard-client"
if not exist "%CLIENT_ROOT%\pyproject.toml" (
    echo ERROR: LabGuard client source was not found:
    echo %CLIENT_ROOT%
    pause
    goto main_menu
)
if not exist "%CLIENT_ROOT%\dist" mkdir "%CLIENT_ROOT%\dist"
echo.
echo Building the LabGuard client wheel...
"%PYTHON%" -m pip wheel --no-deps --no-build-isolation --wheel-dir "%CLIENT_ROOT%\dist" "%CLIENT_ROOT%"
if errorlevel 1 (
    echo ERROR: Wheel build failed.
    pause
    goto main_menu
)
echo.
echo Wheel build completed. The wheel is available in:
echo %CLIENT_ROOT%\dist
pause
goto main_menu

:package_update
call :install_wheel
if errorlevel 1 goto main_menu
echo.
echo Client wheel installed. Existing service configuration and device identity were kept.
pause
goto main_menu

:reset_identity
echo.
echo WARNING: This removes all files under:
echo %STATE_DIR%
echo This includes the device identity, service configuration, logs, and other LabGuard data.
choice /C YN /N /M "Delete this data and enroll this device from scratch? [y/N] "
if errorlevel 2 goto main_menu
if not defined ProgramData (
    echo ERROR: ProgramData is not defined; refusing to remove the state directory.
    pause
    goto main_menu
)
if /i not "%STATE_DIR%"=="%ProgramData%\LabGuard" (
    echo ERROR: State directory did not match the expected ProgramData location; refusing removal.
    pause
    goto main_menu
)
set "KEEP_SERVICE_STOPPED=1"
call :install_wheel
if errorlevel 1 (
    set "KEEP_SERVICE_STOPPED=0"
    goto main_menu
)
echo.
echo Removing existing LabGuard program data...
rmdir /s /q "%STATE_DIR%" 2>nul
if exist "%STATE_DIR%" (
    echo ERROR: Could not remove all files from %STATE_DIR%.
    set "KEEP_SERVICE_STOPPED=0"
    call :restore_service_if_running
    pause
    goto main_menu
)
echo Existing device data removed. Continuing with fresh setup...
set "SERVICE_WAS_RUNNING=0"
set "KEEP_SERVICE_STOPPED=0"
goto fresh_setup_after_wheel

:fresh_setup
echo.
echo Fresh setup installs the wheel and Windows dependencies, enrolls this device
echo when no identity exists, prepares the service, and installs it.
set "KEEP_SERVICE_STOPPED=1"
call :install_wheel
if errorlevel 1 goto fresh_wheel_failed

:fresh_setup_after_wheel
set "KEEP_SERVICE_STOPPED=0"

echo.
echo Enter the full LabGuard server URL, or enter a host/IP to use HTTP port 8000.
set /p "SERVER_INPUT=Server URL or host/IP: "
if not defined SERVER_INPUT (
    echo ERROR: A server address is required.
    call :restore_service_if_running
    pause
    goto main_menu
)
if /i "%SERVER_INPUT:~0,7%"=="http://" goto server_url_ready
if /i "%SERVER_INPUT:~0,8%"=="https://" goto server_url_ready
set "SERVER_URL=http://%SERVER_INPUT%:8000"
goto server_transport

:server_url_ready
set "SERVER_URL=%SERVER_INPUT%"

:server_transport
if /i not "%SERVER_URL:~0,7%"=="http://" goto enrollment
echo.
echo This server URL uses HTTP. Device traffic will not be encrypted.
choice /C YN /N /M "Continue with HTTP development mode? [y/N] "
if errorlevel 2 goto cancel_setup
set "TRANSPORT_FLAG=--insecure-dev"

:enrollment
if exist "%IDENTITY%" goto existing_identity
echo.
set /p "ENROLLMENT_CODE=One-time enrollment code: "
if not defined ENROLLMENT_CODE (
    echo ERROR: An enrollment code is required for a new device.
    call :restore_service_if_running
    pause
    goto main_menu
)
echo.
echo Submitting device enrollment...
"%PYTHON%" -m labguard_client.cli enroll --server "%SERVER_URL%" --code "%ENROLLMENT_CODE%" --state-dir "%STATE_DIR%" %TRANSPORT_FLAG%
if errorlevel 1 goto setup_failed
goto prepare_service

:existing_identity
echo Existing device identity found at:
echo %IDENTITY%
echo The existing identity will be kept; no new enrollment will be submitted.

:prepare_service
echo.
echo Preparing service configuration...
"%PYTHON%" -m labguard_client.cli service prepare --server "%SERVER_URL%" --state-dir "%STATE_DIR%" %TRANSPORT_FLAG%
if errorlevel 1 goto setup_failed

echo.
echo Installing or updating the LabGuard Windows service...
"%PYTHON%" -m labguard_client.cli service install %TRANSPORT_FLAG%
if errorlevel 1 goto setup_failed

if exist "%IDENTITY%" goto approval_prompt
echo ERROR: Device identity was not created.
goto setup_failed

:approval_prompt
echo.
echo If this is a newly enrolled device, approve it in the LabGuard dashboard first.
choice /C YN /N /M "Has the device been approved and should the service start now? [y/N] "
if errorlevel 2 goto setup_complete_stopped
echo Starting LabGuard Agent...
"%PYTHON%" -m labguard_client.cli service start %TRANSPORT_FLAG%
if errorlevel 1 goto setup_failed
echo.
echo LabGuard Agent is starting. Check service status from this menu if needed.
pause
goto main_menu

:setup_complete_stopped
echo Service installed and left stopped. Start it from the service menu after approval.
pause
goto main_menu

:setup_failed
echo.
echo Setup did not complete. Review the error above; the wheel and identity files were not removed.
call :restore_service_if_running
pause
goto main_menu

:fresh_wheel_failed
set "KEEP_SERVICE_STOPPED=0"
goto main_menu

:cancel_setup
call :restore_service_if_running
goto main_menu

:service_menu
echo.
echo ============== LabGuard Service ==================
echo 1. Show status
echo 2. Start
echo 3. Stop
echo 4. Restart
echo 5. Install or update service registration
echo 6. Back
echo ===================================================
choice /C 123456 /N /M "Select an option: "
if errorlevel 6 goto main_menu
if errorlevel 5 goto service_install
if errorlevel 4 goto service_restart
if errorlevel 3 goto service_stop
if errorlevel 2 goto service_start
if errorlevel 1 goto service_status

:service_status
"%PYTHON%" -m labguard_client.cli service status
pause
goto service_menu

:service_start
"%PYTHON%" -m labguard_client.cli service start
pause
goto service_menu

:service_stop
"%PYTHON%" -m labguard_client.cli service stop
pause
goto service_menu

:service_restart
"%PYTHON%" -m labguard_client.cli service restart
pause
goto service_menu

:service_install
"%PYTHON%" -m labguard_client.cli service install
pause
goto service_menu

:install_wheel
set "WHEEL="
for /f "usebackq delims=" %%W in (`powershell -NoProfile -Command "$roots = @('%SCRIPT_DIR%', '%SCRIPT_DIR%..\labguard-client\dist'); Get-ChildItem -LiteralPath $roots -Filter 'labguard_client-*.whl' -File -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1 -ExpandProperty FullName"`) do set "WHEEL=%%W"
if defined WHEEL echo Found wheel: %WHEEL%
if defined WHEEL goto wheel_found
echo.
echo Place labguard_client-*.whl next to this BAT file or in labguard-client\dist.
set /p "WHEEL=Wheel file path (without surrounding quotes): "
set "WHEEL=%WHEEL:"=%"
if not defined WHEEL exit /b 1
if not exist "%WHEEL%" (
    echo ERROR: Wheel file not found: %WHEEL%
    exit /b 1
)

:wheel_found
set "SERVICE_WAS_RUNNING=0"
sc.exe query "%SERVICE%" 2>nul | findstr /c:"RUNNING" >nul
if errorlevel 1 goto install_package
set "SERVICE_WAS_RUNNING=1"
echo Stopping the running LabGuard service before replacing its package...
sc.exe stop "%SERVICE%" >nul 2>&1
call :wait_service_stopped
if errorlevel 1 (
    echo ERROR: LabGuard service did not stop within 30 seconds.
    exit /b 1
)

:install_package
echo.
echo Installing wheel and resolving its required Python packages...
"%PYTHON%" -m pip install --upgrade --force-reinstall "%WHEEL%"
if errorlevel 1 goto wheel_install_failed
echo Installing Windows service and GUI automation dependencies...
"%PYTHON%" -m pip install --upgrade "pywin32>=306,<312" "pywinauto>=0.6.9" "pywinpty>=3.1.2,<4"
if errorlevel 1 goto wheel_install_failed
if "%SERVICE_WAS_RUNNING%"=="1" if not "%KEEP_SERVICE_STOPPED%"=="1" (
    echo Restarting LabGuard Agent...
    sc.exe start "%SERVICE%"
)
exit /b 0

:wheel_install_failed
echo ERROR: Package installation failed.
if "%SERVICE_WAS_RUNNING%"=="1" sc.exe start "%SERVICE%"
exit /b 1

:wait_service_stopped
set "WAIT_COUNT=0"
:wait_service_stopped_loop
sc.exe query "%SERVICE%" 2>nul | findstr /c:"STOPPED" >nul
if not errorlevel 1 exit /b 0
set /a WAIT_COUNT+=1
if %WAIT_COUNT% GEQ 30 exit /b 1
timeout /t 1 /nobreak >nul
goto wait_service_stopped_loop

:restore_service_if_running
if "%SERVICE_WAS_RUNNING%"=="1" sc.exe start "%SERVICE%"
exit /b 0

:failed
echo.
echo Installer could not continue. Check the prerequisites above.
pause
:finished
exit /b 0
