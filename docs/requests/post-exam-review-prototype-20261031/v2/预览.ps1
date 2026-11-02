$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../../../..')).Path
$previewPython = Join-Path $projectRoot 'runtime/python/python.exe'
if (-not (Test-Path -LiteralPath $previewPython)) {
    throw '找不到项目运行环境，请从工作机项目目录运行。'
}
$env:PYTHONUTF8 = '1'
& $previewPython (Join-Path $PSScriptRoot 'serve.py')
