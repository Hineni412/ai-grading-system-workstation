@echo off
setlocal
set "PYTHONUTF8=1"
chcp 65001 >nul 2>&1
cd /d "%~dp0"
title AI阅卷系统 - 私有完整包
set "PYTHON_EXE=%~dp0runtime\python\python.exe"
if not exist "%PYTHON_EXE%" goto missing_runtime
echo 此操作生成供本人使用的完整便携文件夹。
echo 包含现有业务数据、附件、API 配置和密钥，以及运行环境。
echo 源数据保持原样。输出位于本目录 output\releases\。
echo 请先确认批改和模型任务均已结束，再关闭系统。
echo 包内含私有数据和密钥，请仅在自己的电脑之间拷贝。
"%PYTHON_EXE%" "%~dp0tools\run_project_module.py" tools.package_release --check
if errorlevel 1 goto build_failed
"%PYTHON_EXE%" "%~dp0tools\run_project_module.py" tools.package_release --plan --include-data --include-api-config
echo.
choice /c YN /n /m "确认已关闭系统，并同意本次复制数据和密钥？[Y/N] "
if errorlevel 2 exit /b 0
"%PYTHON_EXE%" "%~dp0tools\run_project_module.py" tools.package_release --include-data --include-api-config --confirm-private-data
set "BUILD_RESULT=%ERRORLEVEL%"
echo.
pause
endlocal & exit /b %BUILD_RESULT%
:build_failed
echo 打包准备检查失败，未复制真实数据。请核对上方缺失项。
pause
exit /b 1
:missing_runtime
echo 缺少 runtime\python\python.exe，请先补齐便携运行环境。
pause
exit /b 1
