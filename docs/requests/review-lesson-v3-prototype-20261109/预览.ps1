param([int]$Port = 4318)
$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../../..')).Path
$previewPython = Join-Path $projectRoot 'runtime/python/python.exe'
if (-not (Test-Path -LiteralPath $previewPython)) {
    throw '找不到项目运行环境，请从工作机项目目录运行。'
}
$env:PYTHONUTF8 = '1'
Write-Host "考后讲评课件 v3 原型（只读真实数据）：http://127.0.0.1:$Port/"
Write-Host '不写入任何数据、不调用模型、无费用；首次打开约需 10 秒构建全部场次。'
Write-Host '关闭此窗口即可停止预览。'
& $previewPython (Join-Path $PSScriptRoot 'serve.py') $Port
