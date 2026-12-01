[CmdletBinding()]
param(
    [Parameter(Mandatory)] [string]$Installer,
    [Parameter(Mandatory)] [string]$ModelPack,
    [Parameter(Mandatory)] [string]$Output,
    [ValidateRange(60,3600)] [int]$TimeoutSeconds = 900
)
$ErrorActionPreference = 'Stop'
if ($env:OS -ne 'Windows_NT' -or [Environment]::OSVersion.Version.Build -lt 22000 -or
    [System.Runtime.InteropServices.RuntimeInformation]::OSArchitecture -ne 'X64') {
    throw 'Run this smoke on a clean Windows 11 x64 VM.'
}
$Installer = (Resolve-Path -LiteralPath $Installer).Path
$ModelPack = (Resolve-Path -LiteralPath $ModelPack).Path
$Output = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Output)
if (Test-Path -LiteralPath $Output) { throw 'Select a new smoke output directory.' }
$Previous = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\{6207F2D8-73D8-42D0-9A39-4B9E2BB54949}_is1'
if (Test-Path -LiteralPath $Previous) { throw 'A prior installation is present on the test machine.' }
$Routes = @(Get-NetRoute -PolicyStore ActiveStore | Where-Object {
    $_.DestinationPrefix -in @('0.0.0.0/0','::/0') -and $_.InterfaceAlias -notlike 'Loopback*'
})
if ($Routes.Count) {
    throw 'The VM has an active default route. Disconnect its network adapter before running this test.'
}
$null = New-Item -ItemType Directory -Path $Output
$App = Join-Path $Output 'installed'
$Fixture = Join-Path $Output 'fixture'
$Log = Join-Path $Output 'setup.log'
$Receipt = Join-Path $Output 'windows-smoke.json'
$Hardware = Get-CimInstance Win32_ComputerSystem
$Cpu = @(Get-CimInstance Win32_Processor | Select-Object -ExpandProperty Name)
$Result = [ordered]@{
    status = 'failed'
    windows = [Environment]::OSVersion.Version.ToString()
    cpu = $Cpu
    availableRamBytes = $Hardware.TotalPhysicalMemory
    activeDefaultRoutes = $Routes.Count
    installerSha256 = (Get-FileHash -LiteralPath $Installer -Algorithm SHA256).Hash.ToLowerInvariant()
    installedDesktop = $false
    automatedDesktop = $false
    uninstallPreservedProject = $false
    windowsDocxReview = 'Requires a separate visual check in supported Windows software.'
}
$Watch = [Diagnostics.Stopwatch]::StartNew()
try {
    $Setup = Start-Process -FilePath $Installer -ArgumentList @(
        '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', ('/DIR="' + $App + '"'), ('/LOG="' + $Log + '"')
    ) -Wait -PassThru
    if ($Setup.ExitCode -ne 0) { throw "Setup returned $($Setup.ExitCode)." }
    $Exe = Join-Path $App 'MCQDesk.exe'
    if (-not (Test-Path -LiteralPath $Exe -PathType Leaf)) { throw 'The installed application is missing.' }
    $Result.installedDesktop = $true
    $Run = Start-Process -FilePath $Exe -ArgumentList @(
        '--offline-smoke', ('"' + $Fixture + '"'), '--model-pack', ('"' + $ModelPack + '"'), '--timeout', $TimeoutSeconds
    ) -Wait -PassThru
    $DesktopReport = Join-Path $Fixture 'desktop-smoke.json'
    if (-not (Test-Path -LiteralPath $DesktopReport -PathType Leaf)) { throw 'The installed app produced no smoke receipt.' }
    $Desktop = Get-Content -LiteralPath $DesktopReport -Raw | ConvertFrom-Json
    $Result.desktop = $Desktop
    if ($Run.ExitCode -ne 0 -or $Desktop.status -ne 'passed') { throw 'The installed desktop smoke failed.' }
    $Result.automatedDesktop = $true
    $Uninstall = Start-Process -FilePath (Join-Path $App 'unins000.exe') -ArgumentList @('/VERYSILENT','/NORESTART') -Wait -PassThru
    if ($Uninstall.ExitCode -ne 0 -or -not (Test-Path -LiteralPath (Join-Path $Fixture 'project'))) {
        throw 'The test uninstall failed or the project was lost.'
    }
    $Result.uninstallPreservedProject = $true
    $Result.status = 'passed'
} catch {
    $Result.reason = $_.Exception.Message
    throw
} finally {
    $Watch.Stop()
    $Result.elapsedSeconds = $Watch.Elapsed.TotalSeconds
    $Result | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $Receipt -Encoding UTF8
}
