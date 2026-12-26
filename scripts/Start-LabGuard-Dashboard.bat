@echo off
start "LabGuard Dashboard" cmd /k "cd /d "%~dp0..\labguard-dashboard" && npm run dev"
