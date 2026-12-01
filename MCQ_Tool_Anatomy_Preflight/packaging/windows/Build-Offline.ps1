[CmdletBinding()]
param(
    [Parameter(Mandatory)] [string]$Wheelhouse,
    [Parameter(Mandatory)] [string]$ModelPack,
    [Parameter(Mandatory)] [string]$Iscc,
    [Parameter(Mandatory)] [string]$Output,
    [string]$Venv = '.venv-windows'
)
$ErrorActionPreference = 'Stop'
$Root = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
if ($env:OS -ne 'Windows_NT' -or [Environment]::OSVersion.Version.Build -lt 22000 -or
    [System.Runtime.InteropServices.RuntimeInformation]::OSArchitecture -ne 'X64') {
    throw 'Run the build on Windows 11 x64.'
}
$Wheelhouse = (Resolve-Path -LiteralPath $Wheelhouse).Path
$ModelPack = (Resolve-Path -LiteralPath $ModelPack).Path
$Iscc = (Resolve-Path -LiteralPath $Iscc).Path
if (-not (Test-Path -LiteralPath $Wheelhouse -PathType Container) -or
    -not (Test-Path -LiteralPath $ModelPack -PathType Leaf) -or
    -not (Test-Path -LiteralPath $Iscc -PathType Leaf)) {
    throw 'The wheelhouse, pack manifest and ISCC executable must exist.'
}
$Output = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Output)
$Venv = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Venv)
if (Test-Path -LiteralPath $Output) { throw 'Select a new output directory.' }
function Run-Checked {
    param([string]$Program, [string[]]$Arguments)
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Program returned $LASTEXITCODE" }
}
Push-Location $Root
try {
    if (-not (Test-Path -LiteralPath (Join-Path $Venv 'Scripts/python.exe'))) {
        Run-Checked 'py' @('-3.12', '-m', 'venv', $Venv)
    }
    $Python = Join-Path $Venv 'Scripts/python.exe'
    Run-Checked $Python @('-m','pip','install','--no-index','--find-links',$Wheelhouse,'--no-deps','-r','requirements.lock','-r','requirements-build.lock')
    Run-Checked $Python @('-m','pip','check')
    Run-Checked $Python @('tools/verify_handoff.py')
    Run-Checked $Python @('-m','mcqdesk','verify-pack',$ModelPack)
    Run-Checked $Python @('tools/build_windows.py','--pack',$ModelPack,'--iscc',$Iscc,'--output',$Output)
} finally {
    Pop-Location
}
