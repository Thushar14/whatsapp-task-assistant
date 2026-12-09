@echo off
rem Stops the background task assistant (ngrok + app). Double-click start_assistant.bat to start again.
cd /d "%~dp0"
if exist logs\runner.pid (
  for /f %%p in (logs\runner.pid) do taskkill /T /F /PID %%p >nul 2>&1
  del logs\runner.pid
)
echo Task assistant stopped.
timeout /t 3 >nul
