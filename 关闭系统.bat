@echo off
setlocal EnableExtensions
chcp 65001 >nul 2>&1
cd /d "%~dp0"
title AI Grading System Shutdown

set "STOP_SCRIPT=%~dp0tools\stop_service.ps1"
set "PROJECT_ROOT=%~dp0."
set "STOP_RESULT=2"

if not exist "%STOP_SCRIPT%" (
    echo Shutdown helper is missing. Nothing was stopped.
    echo %STOP_SCRIPT%
    goto hold_window
)

set "POWERSHELL_EXE=%~dp0runtime\powershell\pwsh.exe"
if not exist "%POWERSHELL_EXE%" set "POWERSHELL_EXE=C:\Program Files\PowerShell\7\pwsh.exe"
if not exist "%POWERSHELL_EXE%" set "POWERSHELL_EXE="
if not defined POWERSHELL_EXE for /f "delims=" %%P in ('where pwsh.exe 2^>nul') do if not defined POWERSHELL_EXE set "POWERSHELL_EXE=%%P"
if not defined POWERSHELL_EXE set "POWERSHELL_EXE=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
if not exist "%POWERSHELL_EXE%" (
    echo PowerShell could not be found. Nothing was stopped.
    goto hold_window
)

"%POWERSHELL_EXE%" -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "%STOP_SCRIPT%" -ProjectRoot "%PROJECT_ROOT%" -Port 8035
set "STOP_RESULT=%ERRORLEVEL%"

:hold_window
echo.
echo Press any key to close this window.
pause >nul
endlocal & exit /b %STOP_RESULT%
