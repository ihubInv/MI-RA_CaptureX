@echo off
rem MI-RA CaptureX - development: backend with auto-reload + dashboard dev server with hot reload.
rem Opens two windows. Dashboard: http://localhost:5173  (API on :8000 behind it)
cd /d "%~dp0"
start "MI-RA CaptureX backend (dev)" cmd /k "cd /d "%~dp0backend" && set "PATH=C:\ffmpeg;%%PATH%%" && ..\.venv\Scripts\python.exe -m uvicorn vrcs.api.app:app --host 127.0.0.1 --port 8000 --reload"
start "MI-RA CaptureX dashboard (dev)" cmd /k "cd /d "%~dp0frontend" && npm run dev"
