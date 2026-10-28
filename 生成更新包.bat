@echo off
setlocal
set "PYTHONUTF8=1"
chcp 65001 >nul 2>&1
cd /d "%~dp0"
title AI阅卷系统 - 程序更新包
set "PYTHON_EXE=%~dp0runtime\python\python.exe"
if not exist "%PYTHON_EXE%" goto missing_runtime
echo 此操作生成程序更新包，不包含业务数据或 API 密钥。
echo 更新包包含匹配的 Python 和本地运行资源。
echo 输出位于本目录 output\releases\。
echo 目标电脑通过包内 更新.bat 选择原安装文件夹并升级。
pause
"%PYTHON_EXE%" "%~dp0tools\run_project_module.py" update_tools.make_update
set "BUILD_RESULT=%ERRORLEVEL%"
pause
endlocal & exit /b %BUILD_RESULT%
:missing_runtime
echo 缺少 runtime\python\python.exe，请先补齐便携运行环境。
pause
exit /b 1
