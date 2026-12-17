@echo off
rem Rebuild the dashboard after changing frontend code (start-vrcs.bat serves the result).
cd /d "%~dp0frontend"
call npm run build
pause
