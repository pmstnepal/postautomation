@echo off
REM Local runner for the reviewer (moderator bot). All arguments are passed to pipeline.review unchanged.
REM Usage: run_review.bat --target prod --advisory      (default mode: report only, writes nothing)
REM        run_review.bat --target prod --enforce --ids <id,...>   (publishes articles that pass; owner approval first)
REM Output is appended to runs\logs\review_YYYYMMDD.log; exit code is pipeline.review's.
REM Secrets live in owner-only files under %USERPROFILE%\.pmst (reviewbot.env, anthropic.env), never in the repo.
REM API target: ALWAYS local unless an explicit --target prod is passed on this command line. A persistent
REM PMST_TARGET environment variable is deliberately ignored (it could silently point a scheduled run at prod).
setlocal
set "PMST_TARGET="
cd /d "%~dp0"
if exist ".venv-pipeline\Scripts\python.exe" (set "PY=.venv-pipeline\Scripts\python.exe") else (set "PY=python")
if not exist "runs\logs" mkdir "runs\logs"
for /f %%i in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd"') do set "STAMP=%%i"
set "LOG=runs\logs\review_%STAMP%.log"
echo [%DATE% %TIME%] run_review.bat %* >> "%LOG%"
REM pipeline.review defaults to --target local and advisory; --target prod / --enforce must be explicit in %*.
echo %* | findstr /i /r /c:"--target[ =]prod" >nul && (
  echo ==================== TARGET=PROD: LIVE PRODUCTION API ====================
  echo ==================== TARGET=PROD: LIVE PRODUCTION API ==================== >> "%LOG%"
)
echo %* | findstr /i /c:"--enforce" >nul && (
  echo ==================== ENFORCE: THE REVIEWER WILL EDIT AND PUBLISH ARTICLES ====================
  echo ==================== ENFORCE: THE REVIEWER WILL EDIT AND PUBLISH ARTICLES ==================== >> "%LOG%"
)
"%PY%" -m pipeline.review %* >> "%LOG%" 2>&1
set "RC=%ERRORLEVEL%"
echo [%DATE% %TIME%] exit code %RC% >> "%LOG%"
exit /b %RC%
