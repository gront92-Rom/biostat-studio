@echo off
setlocal
set "ROOT=%~dp0"
if not exist "%ROOT%.venv\Scripts\python.exe" (
    call "%ROOT%install_and_run.bat" %*
    exit /b %ERRORLEVEL%
)
"%ROOT%.venv\Scripts\python.exe" -m biostat_studio %*
if errorlevel 1 pause
