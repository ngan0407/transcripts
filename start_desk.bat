@echo off
rem Starts the transcript engine desk in the background (no window to keep open) and opens it in the browser.
rem It keeps running until you sign out or restart; run this again after a restart (or install the logon task).
cd /d "%~dp0"
start "" pythonw runner.py
timeout /t 2 /nobreak >nul
start "" http://127.0.0.1:8766/
