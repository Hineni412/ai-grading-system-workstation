@echo off
setlocal
set "PYTHONUTF8=1"
chcp 65001 >nul 2>&1
cd /d "%~dp0"
title AI阅卷系统 - 应用更新
echo 此操作更新原文件夹中的程序和运行环境，保留目标电脑的业务数据与 API 配置。
echo 程序替换前保存代码备份；需要升级数据库结构时执行受保护备份与迁移。
echo 请先确认没有批改或模型任务，再关闭原系统。
echo 失败时保留备份并报告状态，不用初始包覆盖目标电脑的数据。
set /p "TARGET_DIR=请输入原 AI阅卷系统 文件夹的完整路径："
set "TARGET_DIR=%TARGET_DIR:"=%"
if not exist "%TARGET_DIR%\VERSION" goto invalid_target
echo 本次更新目标：%TARGET_DIR%
choice /c YN /n /m "确认已关闭系统，并同意更新及所需的数据库迁移？[Y/N] "
if errorlevel 2 exit /b 0
"%~dp0app\runtime\python\python.exe" "%~dp0app\tools\run_project_module.py" update_tools.apply_update "%~dp0." "%TARGET_DIR%\."
set "UPDATE_RESULT=%ERRORLEVEL%"
pause
endlocal & exit /b %UPDATE_RESULT%
:invalid_target
echo 目标目录中没有 VERSION，未执行更新。
pause
exit /b 1
