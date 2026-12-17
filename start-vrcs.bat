@echo off
rem MI-RA CaptureX - normal use: backend + built dashboard in one server.
rem Open http://localhost:8000 after it says "Application startup complete".
rem Stop with Ctrl+C in this window.
cd /d "%~dp0backend"
set "PATH=C:\ffmpeg;%PATH%"
title MI-RA CaptureX
echo.
echo   MI-RA CAPTUREX  -  Advanced Multimodal Data Capture
echo   Open http://localhost:8000 once it says "Application startup complete".
echo.
if not exist "..\frontend\dist\index.html" (
  echo Dashboard not built yet - building it once...
  pushd "..\frontend"
  call npm run build || (echo Dashboard build failed & pause & exit /b 1)
  popd
)
rem Other computers on the network: run  start-vrcs.bat lan  (allow TCP 8000 in Windows Firewall once).
set "VRCS_HOST=127.0.0.1"
if /i "%~1"=="lan" set "VRCS_HOST=0.0.0.0"
if "%VRCS_HOST%"=="0.0.0.0" echo   Reachable from other computers at http://^<this PCs IP^>:8000  (sign-in required)
"..\.venv\Scripts\python.exe" -m uvicorn vrcs.api.app:app --host %VRCS_HOST% --port 8000
pause
