param([int]$Port = 4316)
$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../../..')).Path
$previewPython = Join-Path $projectRoot 'runtime/python/python.exe'
if (-not (Test-Path -LiteralPath $previewPython)) {
    throw '找不到项目运行环境，请从工作机项目目录运行。'
}
$env:PYTHONUTF8 = '1'
Write-Host "考后讲评编排原型（只读真实数据）：http://127.0.0.1:$Port/"
Write-Host '不写入任何数据，关闭此窗口即可停止预览。'
& $previewPython (Join-Path $PSScriptRoot 'serve.py') $Port
