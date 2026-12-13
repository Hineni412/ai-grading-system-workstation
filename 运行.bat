@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul 2>&1
title AI Grading System

if exist "%~dp0.program-state\pending-update.json" goto update_pending

set "PYTHON_EXE=%~dp0runtime\python\python.exe"
if not exist "%PYTHON_EXE%" set "PYTHON_EXE=%~dp0..\..\runtime\python\python.exe"
if not exist "%PYTHON_EXE%" goto missing_runtime

set "PROJECT_RUNNER=%~dp0tools\run_project_module.py"
if not exist "%PROJECT_RUNNER%" goto missing_runner

if "%API_PORT%"=="" set "API_PORT=8035"
if "%AI_GRADING_WORKTREE_DATA_DIR%"=="" set "AI_GRADING_WORKTREE_DATA_DIR=%~dp0user_data"
if "%AI_GRADING_DATA_DIR%"=="" set "AI_GRADING_DATA_DIR=%AI_GRADING_WORKTREE_DATA_DIR%"
if "%AI_GRADING_OPS_STATE_DIR%"=="" set "AI_GRADING_OPS_STATE_DIR=%~dp0user_data\runtime_state\ops"
if "%AI_GRADING_API_PROFILES_PATH%"=="" set "AI_GRADING_API_PROFILES_PATH=%~dp0user_data\config\api_profiles.json"
set "BROWSER_OPTION="
if "%AI_GRADING_NO_BROWSER%"=="1" set "BROWSER_OPTION=--no-browser"
set "PYTHONUTF8=1"

echo AI Grading System
echo Data directory: %AI_GRADING_WORKTREE_DATA_DIR%
echo URL: http://127.0.0.1:%API_PORT%/
echo Close this window to stop the service.

set "BUILD_RETRIED="
:launch
"%PYTHON_EXE%" "%PROJECT_RUNNER%" backend.api.launcher --startup-checks --host 127.0.0.1 --port %API_PORT% %BROWSER_OPTION%
set "LAUNCH_EXIT=%ERRORLEVEL%"
if "%LAUNCH_EXIT%"=="11" goto port_in_use
if "%LAUNCH_EXIT%"=="12" goto taxonomy_storage_error
if "%LAUNCH_EXIT%"=="13" goto frontend_error
if "%LAUNCH_EXIT%"=="14" goto offline_error
if "%LAUNCH_EXIT%"=="15" goto update_pending
if "%LAUNCH_EXIT%"=="16" goto source_changed
if not "%LAUNCH_EXIT%"=="0" goto server_error
goto done

:source_changed
if defined BUILD_RETRIED goto source_still_changing
set "BUILD_RETRIED=1"
echo 正在用最新源码自动重试一次。
goto launch

:source_still_changing
echo 源码仍在变化，系统未启动。请等文件修改完成后，再双击 运行.bat。
goto failed

:missing_runtime
echo Portable Python runtime was not found.
echo Keep the runtime folder beside this launcher and try again.
goto failed

:missing_runner
echo The project launcher was not found.
echo Missing file: %PROJECT_RUNNER%
goto failed

:taxonomy_storage_error
echo The machine-local taxonomy state cannot be saved.
echo IMPORTANT: This launch did NOT start the service.
echo Fix the folder permission shown above, then run this file again.
goto failed

:frontend_error
echo 前端构建或程序配套检查未完成，系统未启动。
goto failed

:update_pending
echo 程序更新或回退尚未完成，系统未启动。
echo 请等更新窗口结束。若更新中断，请使用原更新包中的 回退.bat 或按更新回执处理。
goto failed

:offline_error
echo A protected startup operation could not finish safely.
echo No service was started. Keep this output for maintenance.
goto failed

:server_error
echo The service stopped unexpectedly.
echo Confirm that port %API_PORT% is free and keep this output for maintenance.
goto failed

:port_in_use
echo 端口 %API_PORT% 已占用，或此目录的系统、构建或更新正在运行。
echo 本次未启动新服务。请在现有服务关闭、构建或更新结束后再运行。
goto failed

:failed
pause
endlocal
exit /b 1

:done
endlocal
exit /b 0
