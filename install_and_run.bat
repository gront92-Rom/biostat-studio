@echo off
setlocal
set "ROOT=%~dp0"
set "VENV_PY=%ROOT%.venv\Scripts\python.exe"

if not exist "%VENV_PY%" (
    echo ==============================================================
    echo   BioStat Studio - First-Time Isolated Setup
    echo ==============================================================
    echo Creating local .venv and installing dependencies...
    echo.
    powershell -NoProfile -ExecutionPolicy Bypass -File "%ROOT%scripts\bootstrap.ps1" -SkipSelfTest
    if errorlevel 1 (
        echo.
        echo [ERROR] Setup failed. Make sure Python 3.11+ or uv is installed:
        echo         winget install Python.Python.3.12
        echo         or download from https://www.python.org/downloads/
        echo.
        pause
        exit /b 1
    )
)

echo Launching BioStat Studio...
"%VENV_PY%" -m biostat_studio %*
if errorlevel 1 (
    echo.
    echo [ERROR] BioStat Studio exited with an error.
    pause
    exit /b 1
)
