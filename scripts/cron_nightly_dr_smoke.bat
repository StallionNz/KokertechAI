@echo off
REM scripts/cron_nightly_dr_smoke.bat
REM
REM Windows wrapper for the nightly DR smoke cron. Invoked by Task Scheduler
REM ("KokertechAI Nightly DR Smoke", 03:00 daily, see install_nightly_dr_smoke_task.ps1).
REM
REM Behavior:
REM   1. Resolve PROJECT_ROOT dynamically from script location (or KOKERTECH_WORKSPACE_DIR).
REM      Trailing-backslash `if not exist "%PROJECT_ROOT%\"` distinguishes missing DIR.
REM   2. Prefer project .venv\Scripts\python.exe, then `where python` with `delims=`
REM      (so paths-with-spaces survive intact).
REM   3. cd to project root, force UTF-8, run the Python script --apply --yes.
REM   4. Capture stdout+stderr to _diag\cron_nightly_dr.log.
REM   5. On non-zero exit, POST a Slack alert (if KOKERTECH_ALERT_SLACK_WEBHOOK
REM      is set in the user environment - installer persists it at User scope).
REM      Use `Write-Output` (NOT Write-Host) so the success/fail line is captured
REM      by the outer `>>` redirect reliably across PowerShell host configurations.
REM   6. Exit with the same code as the Python script so Task Scheduler records
REM      the failure (0/1/2/3/4).
REM
REM Exit codes:
REM   0   all stages clean (NIGHTLY DR SMOKE: PASS)
REM   1   any stage detected drift (NIGHTLY DR SMOKE: FAIL) -- includes vault
REM       census FAIL (test pollution, active bleed, corrupt embeddings)
REM   2   pre-flight error (manifest missing, scratch-dir conflict, etc.)
REM   3   cannot cd to PROJECT_ROOT (operator error / missing install)
REM   4   python.exe not found on PATH or in .venv
REM
REM Sprint 19.8.2 (2026-09-22): added STAGE 3 -- vault hygiene census
REM (scripts/vault_maintenance.py --census). Read-only (mode=ro connection).
REM Exit 1 FAILs the whole cron so Slack alerts fire on vault drift too.

setlocal
set "SCRIPT_DIR=%~dp0"
if "%SCRIPT_DIR:~-1%"=="\" set "SCRIPT_DIR=%SCRIPT_DIR:~0,-1%"
for %%I in ("%SCRIPT_DIR%\..") do set "PROJECT_ROOT=%%~fI"
if not "%KOKERTECH_WORKSPACE_DIR%"=="" set "PROJECT_ROOT=%KOKERTECH_WORKSPACE_DIR%"
set "PYTHONIOENCODING=utf-8"
set "LOG_DIR=%PROJECT_ROOT%\_diag"
set "LOG_FILE=%LOG_DIR%\cron_nightly_dr.log"

if not exist "%LOG_DIR%" mkdir "%LOG_DIR%"
echo === KokertechAI Nightly DR Smoke === >> "%LOG_FILE%"
echo === %DATE% %TIME% ===                       >> "%LOG_FILE%"

if not exist "%PROJECT_ROOT%\" (
  echo CRITICAL: PROJECT_ROOT not found: %PROJECT_ROOT% >> "%LOG_FILE%"
  endlocal & exit /b 3
)

cd /d "%PROJECT_ROOT%" || (
  echo CRITICAL: cd to %PROJECT_ROOT% failed >> "%LOG_FILE%"
  endlocal & exit /b 3
)

set "PY_EXE="
if exist "%PROJECT_ROOT%\.venv\Scripts\python.exe" (
  set "PY_EXE=%PROJECT_ROOT%\.venv\Scripts\python.exe"
)
if not defined PY_EXE (
  for /f "delims=" %%P in ('where python 2^>nul') do (
    if not defined PY_EXE set "PY_EXE=%%P"
  )
)
if not defined PY_EXE (
  echo CRITICAL: python.exe not found in .venv or on PATH >> "%LOG_FILE%"
  echo   Set the PYTHON_EXE env var or create .venv. >> "%LOG_FILE%"
  endlocal & exit /b 4
)
echo Using Python: %PY_EXE% >> "%LOG_FILE%"

"%PY_EXE%" "%SCRIPT_DIR%\cron_nightly_dr_smoke.py" --apply --yes >> "%LOG_FILE%" 2>&1
set "RC=%ERRORLEVEL%"
echo === DR smoke exit=%RC% (%DATE% %TIME%) === >> "%LOG_FILE%"

set "CENSUS_RC=0"
"%PY_EXE%" "%SCRIPT_DIR%\vault_maintenance.py" --census >> "%LOG_FILE%" 2>&1
set "CENSUS_RC=%ERRORLEVEL%"
echo === census exit=%CENSUS_RC% (%DATE% %TIME%) === >> "%LOG_FILE%"

if %CENSUS_RC% GTR %RC% set "RC=%CENSUS_RC%"

set "STAGE_RC=%RC%"

if not "%STAGE_RC%"=="0" if not "%KOKERTECH_ALERT_SLACK_WEBHOOK%"=="" (
  echo Posting alert to Slack webhook... >> "%LOG_FILE%"
  powershell -NoProfile -Command ^
    "$msg = '[KokertechAI Nightly DR Smoke] FAIL (exit ' + $env:STAGE_RC + '). See ' + $env:LOG_FILE;" ^
    "$body = @{ text = $msg } | ConvertTo-Json -Compress;" ^
    "try { Invoke-RestMethod -Uri $env:KOKERTECH_ALERT_SLACK_WEBHOOK -Method Post -ContentType 'application/json' -Body $body -TimeoutSec 10 | Out-Null;" ^
    "  Write-Output '  Slack alert posted (HTTP 200)'" ^
    "} catch {" ^
    "  Write-Output ('  Slack alert FAILED: ' + $_.Exception.Message)" ^
    "}" >> "%LOG_FILE%" 2>&1
)

endlocal & exit /b %STAGE_RC%
