@echo off
echo LabGuard components now have separate launchers:
Start-LabGuard-Server.bat
Start-LabGuard-Dashboard.bat
Build-And-Restart-LabGuard-Client.bat
echo See docs\LabGuard_LAN_Deployment.md for local and LAN configuration.
pause