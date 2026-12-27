[CmdletBinding()]
param(
    [switch]$AllDrivers,
    [switch]$Fetch,
    [switch]$RefreshOnly,
    [switch]$TestWindows,
    [switch]$SignUpdate
)
$ErrorActionPreference='Stop'
$root=(Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
function Invoke-DBTurboBuildStep {
    & py -3.11 -B -E -X utf8 @args
    if ($LASTEXITCODE) { throw "Failed to run $($args[0])" }
}
$previousMode=$env:SQLRK_ALL_DRIVERS
Push-Location -LiteralPath $root
try {
    if ($SignUpdate -and ($AllDrivers -or -not $TestWindows)) {
        throw 'Only a tested public build can be signed for update distribution.'
    }
    $env:SQLRK_ALL_DRIVERS=if ($AllDrivers) {'1'} else {'0'}
    if ($Fetch) {
        if ($TestWindows -or $AllDrivers) {Invoke-DBTurboBuildStep tools/fetch.py --include-optional}
        else {Invoke-DBTurboBuildStep tools/fetch.py}
    }
    if ($RefreshOnly) {
        foreach ($d in @('win','mac','arm','go','rcodesign')) {
            if (-not (Test-Path -LiteralPath (Join-Path $root "build\$d") -PathType Container)) { throw "Missing build\$d" }
        }
    } else {
        Invoke-DBTurboBuildStep tools/stage.py tools win arm mac
    }
    & .\build\win\python\python.exe -I -S -B -X utf8 tools/brand.py
    if ($LASTEXITCODE) { throw 'Could not render the icon' }
    Invoke-DBTurboBuildStep tools/brand.py --convert
    Invoke-DBTurboBuildStep tools/stage.py win arm mac --sync
    & .\build\win\python\python.exe -I -S -B -X utf8 tests/render.py
    if ($LASTEXITCODE) { throw 'Could not review the user interface' }
    & .\build\win\python\python.exe -I -S -B -X utf8 tests/picker_trial.py
    if ($LASTEXITCODE) { throw 'Could not verify the database picker' }
    Invoke-DBTurboBuildStep tools/win_release.py
    Invoke-DBTurboBuildStep tools/mac_release.py arm mac
    Invoke-DBTurboBuildStep tools/package_checks.py
    if (-not $AllDrivers) {Invoke-DBTurboBuildStep tools/sources.py}
    if ($TestWindows) {
        & .\tests\portable.ps1 -NativeWindow -DatabaseTests -CheckInvalidCache
        Invoke-DBTurboBuildStep tools/record_acceptance.py
    }
    if ($SignUpdate) {
        & .\tools\sign_update.ps1 -Action Sign
        & .\tools\sign_update.ps1 -Action Verify
    }
} finally {
    $env:SQLRK_ALL_DRIVERS=$previousMode
    Pop-Location
}
