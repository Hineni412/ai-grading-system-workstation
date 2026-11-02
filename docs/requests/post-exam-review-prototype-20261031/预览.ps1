param([int]$Port = 4312)
$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../../..')).Path
$previewPython = Join-Path $projectRoot 'runtime/python/python.exe'
if (-not (Test-Path -LiteralPath $previewPython)) {
    $previewPython = Join-Path $env:USERPROFILE '.cache/codex-runtimes/codex-primary-runtime/dependencies/python/python.exe'
}
if (-not (Test-Path -LiteralPath $previewPython)) {
    throw '找不到本机 Python。请用 Python 的静态预览服务打开本目录。'
}
Write-Host "考后讲评原型：http://127.0.0.1:$Port/"
Write-Host '只提供本原型目录。关闭此窗口即可停止预览。'
& $previewPython -m http.server $Port --bind 127.0.0.1 --directory $PSScriptRoot
