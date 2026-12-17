#requires -Version 7.0
# Tone UI 1.2.0. Only the explicit install command uses the network.
param(
    [ValidateSet('install','check','audit','scan','help')]
    [string] $Command = 'check',
    [string] $Target = 'frontend/src/components/design-system'
)
$ErrorActionPreference = 'Stop'
$revision = 'd6f19ab83709bc771c8fabe53f342a4fef1ac03e'
$files = [ordered]@{
    'SKILL.md' = 'E3F9A8237044F4259F3382E58ECD090EA8B864927A0EE0DA81B96BFEDD8A280E'
    'scripts/tone.mjs' = 'CC9A49D821595CB925E6BFF6D180FE15A7A49A15C7337273A9A10D6148CFD001'
}
$root = (Resolve-Path "$PSScriptRoot/../..").Path
$upstream = Join-Path $root '.tone/skills/tone-ui'
foreach ($name in $files.Keys) {
    $file = Join-Path $upstream $name
    if ($Command -eq 'install' -and !(Test-Path -LiteralPath $file)) {
        $url = "https://raw.githubusercontent.com/realchendahuang/tonenote/$revision/skills/tone-ui/$name"
        $bytes = (Invoke-WebRequest -Uri $url -TimeoutSec 60).RawContentStream.ToArray()
        $hash = [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($bytes))
        if ($hash -ne $files[$name]) { throw "Unexpected Tone UI download hash for $name" }
        [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($file))
        $out = [IO.File]::Open($file, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write)
        try {
            for ($i = 0; $i -lt $bytes.Length; $i += 12288) {
                $out.Write($bytes, $i, [Math]::Min(12288, $bytes.Length - $i))
            }
        } finally { $out.Dispose() }
    }
    if (!(Test-Path -LiteralPath $file)) { throw 'Run pwsh -File tools/tone-ui/tone.ps1 install first.' }
    if ((Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ne $files[$name]) {
        throw "Unexpected Tone UI hash for $name. Inspect the local copy before updating."
    }
}
if ($Command -eq 'install') { Write-Output "Tone UI 1.2.0 verified at $upstream"; exit 0 }

# Scope the scanner to UI source. No automatic fix, init, receipts or updates.
$source = (Resolve-Path -LiteralPath "$root/frontend/src").Path
$inputPath = (Resolve-Path -LiteralPath (Join-Path $root $Target)).Path
if ($inputPath -ne $source -and !$inputPath.StartsWith("$source$([IO.Path]::DirectorySeparatorChar)", [StringComparison]::OrdinalIgnoreCase)) {
    throw 'Only frontend/src is in scope.'
}
$env:TONE_NO_AUTO_UPDATE = '1'
$env:TONE_NO_UPDATE_CHECK = '1'
$cli = Join-Path $upstream 'scripts/tone.mjs'
Push-Location $root
try {
    $options = @('--permission', "--allow-fs-read=$upstream", "--allow-fs-read=$source", $cli)
    if ($Command -eq 'check') {
        $result = 0
        $parts = @(
            'App.vue', 'main.ts', 'styles/reading.css', 'styles/roles.css',
            'components/design-system/ComponentShowcase.vue',
            'components/design-system/showcase',
            'views/SettingsHubView.vue', 'components/results-center/PersonalReportReader.vue',
            'components/review/ReviewStepNotes.vue', 'components/review/ReviewAnswerSheet.vue',
            'components/review/ReviewEvidenceViewer.vue', 'components/review/batch-step-notes.ts'
        )
        $parts += Get-ChildItem -LiteralPath (Join-Path $source 'styles') -File -Filter 'yuezhi-*.css' |
            ForEach-Object { 'styles/' + $_.Name }
        foreach ($part in $parts) {
            Write-Output "Checking $part"
            & node @options audit (Join-Path $source $part)
            if ($LASTEXITCODE) { $result = $LASTEXITCODE }
        }
    } else {
        & node @options $Command $inputPath
        $result = $LASTEXITCODE
    }
} finally { Pop-Location }
exit $result
