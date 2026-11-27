@echo off
start "LabGuard Dashboard" cmd /k "cd /d "%~dp0labguard-dashboard" && npm run dev"