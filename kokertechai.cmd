@echo off
setlocal
set "KOKERTECH_DIR=%~dp0"
if "%KOKERTECH_DIR:~-1%"=="\" set "KOKERTECH_DIR=%KOKERTECH_DIR:~0,-1%"
cd /d "%KOKERTECH_DIR%"

set "PYTHON_EXE=python"
if exist "%KOKERTECH_DIR%\.venv\Scripts\python.exe" (
    set "PYTHON_EXE=%KOKERTECH_DIR%\.venv\Scripts\python.exe"
)

if "%~1"=="" goto run_cli
if /i "%~1"=="cli" goto run_cli
if /i "%~1"=="terminal" goto run_cli
if /i "%~1"=="gui" goto run_gui
if /i "%~1"=="app" goto run_gui
if /i "%~1"=="--gui" goto run_gui
if /i "%~1"=="web" goto run_web
if /i "%~1"=="model" goto run_model
if /i "%~1"=="download-model" goto run_model
if /i "%~1"=="gates" goto run_gates
if /i "%~1"=="test" goto run_test
if /i "%~1"=="tests" goto run_test
if /i "%~1"=="help" goto show_help
if /i "%~1"=="--help" goto show_help
if /i "%~1"=="-h" goto show_help

"%PYTHON_EXE%" "%KOKERTECH_DIR%\kokertech_terminal.py" %*
goto end

:collect_rest
set "REST_ARGS="
shift
:collect_rest_loop
if "%~1"=="" goto :eof
set "REST_ARGS=%REST_ARGS% %1"
shift
goto collect_rest_loop

:collect_rest_skip2
set "REST_ARGS="
shift
shift
:collect_rest_skip2_loop
if "%~1"=="" goto :eof
set "REST_ARGS=%REST_ARGS% %1"
shift
goto collect_rest_skip2_loop

:run_cli
"%PYTHON_EXE%" "%KOKERTECH_DIR%\kokertech_terminal.py"
goto end

:run_gui
"%PYTHON_EXE%" "%KOKERTECH_DIR%\main.py"
goto end

:run_web
if /i "%~2"=="--legacy" goto run_web_legacy
call :collect_rest %*
"%PYTHON_EXE%" "%KOKERTECH_DIR%\kokerpro_fastapi.py"%REST_ARGS%
goto end

:run_web_legacy
call :collect_rest_skip2 %*
"%PYTHON_EXE%" "%KOKERTECH_DIR%\kokerpro_web.py"%REST_ARGS%
goto end

:run_model
call :collect_rest %*
"%PYTHON_EXE%" "%KOKERTECH_DIR%\scripts\download_starter_model.py"%REST_ARGS%
goto end

:run_gates
call :collect_rest %*
"%PYTHON_EXE%" "%KOKERTECH_DIR%\scripts\run_all_gates.py"%REST_ARGS%
goto end

:run_test
call :collect_rest %*
if "%REST_ARGS%"=="" (
    "%PYTHON_EXE%" "%KOKERTECH_DIR%\scripts\run_parallel_chunked.py"
) else (
    "%PYTHON_EXE%" -m pytest%REST_ARGS%
)
goto end

:show_help
echo KokertechAI Launcher
echo.
echo Usage:
echo   kokertechai                Launch the interactive CLI terminal (default)
echo   kokertechai gui            Launch the PyQt6 desktop GUI dashboard
echo   kokertechai web            Launch Architecture V2 web dashboard (or web --legacy)
echo   kokertechai download-model Download recommended starter GGUF model
echo   kokertechai gates          Run all pre-flight quality gates
echo   kokertechai test [path]    Run full chunked test suite (or specific pytest target)
echo.
goto end

:end
endlocal
