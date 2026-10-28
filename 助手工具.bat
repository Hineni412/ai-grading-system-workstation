@echo off
setlocal
set "PYTHONUTF8=1"
chcp 65001 >nul 2>&1
cd /d "%~dp0"
"%~dp0runtime\python\python.exe" "%~dp0tools\run_project_module.py" tools.assistant_tasks %*
set "TASK_RESULT=%ERRORLEVEL%"
if "%~1"=="" pause
endlocal & exit /b %TASK_RESULT%
