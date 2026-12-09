@echo off
rem Starts the task assistant in the background (safe to run twice: only one copy runs).
cd /d "%~dp0"
wscript "%~dp0start_hidden.vbs"
echo Task assistant started in the background. Logs are in the logs folder.
timeout /t 3 >nul
