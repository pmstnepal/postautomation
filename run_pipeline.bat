@echo off
REM Local runner for the news pipeline (Task Scheduler). All arguments are passed to pipeline.run unchanged.
REM Usage: run_pipeline.bat --profile test --set dry_run=false
REM Output is appended to runs\logs\pipeline_YYYYMMDD.log; exit code is pipeline.run's.
REM Secrets are read from .env in this folder (never committed).
setlocal
cd /d "%~dp0"
if exist ".venv-pipeline\Scripts\python.exe" (set "PY=.venv-pipeline\Scripts\python.exe") else (set "PY=python")
if not exist "runs\logs" mkdir "runs\logs"
for /f %%i in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd"') do set "STAMP=%%i"
set "LOG=runs\logs\pipeline_%STAMP%.log"
echo [%DATE% %TIME%] run_pipeline.bat %* >> "%LOG%"
"%PY%" -m pipeline.run %* >> "%LOG%" 2>&1
set "RC=%ERRORLEVEL%"
echo [%DATE% %TIME%] exit code %RC% >> "%LOG%"
exit /b %RC%
