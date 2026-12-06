@echo off
REM Local runner for the news pipeline (Task Scheduler). All arguments are passed to pipeline.run unchanged.
REM Usage: run_pipeline.bat --profile test --set dry_run=false
REM Output is appended to runs\logs\pipeline_YYYYMMDD.log; exit code is pipeline.run's.
REM Secrets live in owner-only files under %USERPROFILE%\.pmst (newsdesk.env, anthropic.env, youtube.env), never in the repo.
REM API target: ALWAYS local unless an explicit --target prod is passed on this command line. A persistent
REM PMST_TARGET environment variable is deliberately ignored (it could silently point a scheduled run at prod).
REM First live test: run_pipeline.bat --target prod --profile diaspora-us-2026w --set dry_run=false --max-posts 1
setlocal
set "PMST_TARGET="
cd /d "%~dp0"
if exist ".venv-pipeline\Scripts\python.exe" (set "PY=.venv-pipeline\Scripts\python.exe") else (set "PY=python")
if not exist "runs\logs" mkdir "runs\logs"
for /f %%i in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd"') do set "STAMP=%%i"
set "LOG=runs\logs\pipeline_%STAMP%.log"
echo [%DATE% %TIME%] run_pipeline.bat %* >> "%LOG%"
REM pipeline.run defaults to --target local; a --target in %* is the only way to change it.
echo %* | findstr /i /r /c:"--target[ =]prod" >nul && (
  echo ==================== TARGET=PROD: LIVE PRODUCTION API ====================
  echo ==================== TARGET=PROD: LIVE PRODUCTION API ==================== >> "%LOG%"
)
"%PY%" -m pipeline.run %* >> "%LOG%" 2>&1
set "RC=%ERRORLEVEL%"
echo [%DATE% %TIME%] exit code %RC% >> "%LOG%"
exit /b %RC%
