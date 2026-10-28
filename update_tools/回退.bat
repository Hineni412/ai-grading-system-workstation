@echo off
setlocal
set "PYTHONUTF8=1"
chcp 65001 >nul 2>&1
cd /d "%~dp0"
title AI阅卷系统 - 回退程序
echo 此操作使用最近的代码备份，回退原文件夹中的程序和配套运行环境。
echo 不恢复旧数据快照。数据库已升级或状态待核对时，程序会拒绝直接回退。
echo 请先确认任务结束，关闭原应用和助手通道。
set /p "TARGET_DIR=请输入原 AI阅卷系统 文件夹的完整路径："
set "TARGET_DIR=%TARGET_DIR:"=%"
if not exist "%TARGET_DIR%\VERSION" goto invalid_target
echo 本次回退目标：%TARGET_DIR%
choice /c YN /n /m "确认回退程序并保留当前业务数据？[Y/N] "
if errorlevel 2 exit /b 0
"%~dp0app\runtime\python\python.exe" "%~dp0app\tools\run_project_module.py" update_tools.apply_update --rollback --target-dir "%TARGET_DIR%\."
set "ROLLBACK_RESULT=%ERRORLEVEL%"
pause
endlocal & exit /b %ROLLBACK_RESULT%
:invalid_target
echo 目标目录中没有 VERSION，未执行回退。
pause
exit /b 1
