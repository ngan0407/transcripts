@echo off
rem Starts the transcript engine desk (http://127.0.0.1:8766). Keep this window open, or install the logon task in RUNBOOK.md.
cd /d "%~dp0"
title Transcript engine desk
python runner.py
pause
