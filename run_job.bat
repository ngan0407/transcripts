@echo off
rem Runs the commands listed in jobs\next.txt (one per line) and logs everything to logs\last_run.log.
rem Only lines starting with "run.py " (and the exact line "pip install") are executed; anything else is skipped.
rem Claude writes jobs\next.txt, starts this file (double-click in File Explorer), then reads the log.
cd /d "%~dp0"
if not exist logs mkdir logs
if exist logs\last_run.done del logs\last_run.done
set "LOG=logs\last_run.log"
echo started %date% %time% > "%LOG%"
if not exist jobs\next.txt goto :nojobs
for /f "usebackq tokens=* delims=" %%L in ("jobs\next.txt") do call :one "%%L"
goto :finish

:nojobs
echo no jobs\next.txt >> "%LOG%"
goto :finish

:one
set "LINE=%~1"
if "%LINE%"=="pip install" goto :pip
if /i not "%LINE:~0,7%"=="run.py " goto :skip
echo ^>^>^> python %LINE% >> "%LOG%"
python %LINE% >> "%LOG%" 2>&1
echo [exit %errorlevel%] >> "%LOG%"
goto :eof

:pip
echo ^>^>^> python -m pip install -r requirements.txt >> "%LOG%"
python -m pip install -q -r requirements.txt >> "%LOG%" 2>&1
echo [exit %errorlevel%] >> "%LOG%"
goto :eof

:skip
echo skipped (not allowed): %LINE% >> "%LOG%"
goto :eof

:finish
echo finished %date% %time% >> "%LOG%"
echo done > logs\last_run.done
