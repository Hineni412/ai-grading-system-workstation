param(
    [int[]]$Session,
    [string]$ClassName,
    [int]$ClassIndex,
    [int]$Port = 4320,
    [switch]$SkipBuild
)
$ErrorActionPreference = 'Stop'
$root = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..'))
$python = Join-Path $root 'runtime\python\python.exe'
if (-not $SkipBuild) {
    $options = @('-B', '-X', 'utf8', (Join-Path $PSScriptRoot 'generate.py'))
    if ($Session) { $options += @('--session') + $Session }
    if ($ClassName) { $options += @('--class-name', $ClassName) }
    if ($ClassIndex) { $options += @('--class-index', $ClassIndex) }
    & $python @options
    if ($LASTEXITCODE -ne 0) { throw '生成失败。请核对场次和班级。' }
}
Write-Host '按 Ctrl+C 关闭本地预览。离线 HTML 可以直接双击打开。'
& $python -B -X utf8 (Join-Path $PSScriptRoot 'preview.py') --port $Port
if ($LASTEXITCODE -ne 0) { throw '预览未启动，请检查端口是否占用。' }
