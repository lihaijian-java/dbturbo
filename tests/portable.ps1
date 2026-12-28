[CmdletBinding()]
param(

    [switch]$NativeWindow,
    [switch]$DatabaseTests,
    [switch]$CheckInvalidCache
)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$version = (Get-Content -Raw -LiteralPath (Join-Path $root 'VERSION')).Trim()
$flavor = if ($env:SQLRK_ALL_DRIVERS -eq '1') {'offline'} else {'public'}
$expectedJars = if ($flavor -eq 'offline') {26} else {18}
$expectedMissing = if ($flavor -eq 'offline') {0} else {7}
$exe = Join-Path $root "dist\$flavor\$version\DBTurbo-windows-x64.exe"
$base = Join-Path $root ('build\验收 ' + [guid]::NewGuid().ToString('N').Substring(0,8))
$testExe = Join-Path $base 'DBTurbo 数据库快传助手.exe'
$profileHome = Join-Path $base '本地'
$scratch = Join-Path $base 'temp'
$storage = Join-Path $profileHome 'SqlRestoreKit'
$old = @{}
foreach ($key in @('LOCALAPPDATA','TEMP','TMP','TMPDIR','JAVA_HOME','PYTHONPATH','PATH')) {
    $old[$key]=[Environment]::GetEnvironmentVariable($key,'Process')
}
Push-Location -LiteralPath $root
try {
    New-Item -ItemType Directory -Path $base | Out-Null
    New-Item -ItemType Directory -Path $profileHome,$scratch | Out-Null
    Copy-Item -LiteralPath $exe -Destination $testExe
    $info = (Get-Item -LiteralPath $testExe).VersionInfo
    if ($info.ProductVersion -ne $version -or $info.ProductName -cne 'DBTurbo' -or
        $info.FileDescription -cne 'DBTurbo · 数据库快传助手' -or $info.OriginalFilename -cne 'DBTurbo-windows-x64.exe') {
        throw 'Unexpected Windows application metadata'
    }
    $hash = (Get-FileHash -LiteralPath $testExe -Algorithm SHA256).Hash
    if ((Get-FileHash -LiteralPath $exe).Hash -ne $hash) {throw 'EXE copy does not match'}
    $env:TEMP=$scratch
    $env:TMP=$scratch
    $env:TMPDIR=$scratch
    $env:LOCALAPPDATA=$profileHome
    $env:JAVA_HOME='Z:\NoInstalledJava'
    $env:PYTHONPATH='Z:\NoInstalledPython'
    $env:PATH=Join-Path $env:SystemRoot 'System32'
    $output = [ordered]@{sha256=$hash;selftest=$false;repeat=$false;window=$false;databaseTests=$false;invalidCache=$false}
    Write-Output "Testing $(Split-Path -Leaf $base)"
    function Invoke-DBTurboOfflineCheck {
        $watch = [Diagnostics.Stopwatch]::StartNew()
        $p=Start-Process -WindowStyle Hidden -FilePath $testExe -WorkingDirectory $base -ArgumentList '--self-test' -PassThru -Wait
        $diagnostics=Join-Path $storage 'diagnostics'
        $latest=Get-ChildItem -LiteralPath $diagnostics -Filter 'selftest-*.json' | Sort-Object LastWriteTimeUtc -Descending | Select-Object -First 1
        $data=Get-Content -LiteralPath $latest.FullName -Raw | ConvertFrom-Json
        [pscustomobject]@{code=$p.ExitCode;data=$data;seconds=[math]::Round($watch.Elapsed.TotalSeconds,1)}
    }
    $clean = Invoke-DBTurboOfflineCheck
    if ($clean.code -ne 0 -or $clean.data.driverFiles -ne $expectedJars -or $clean.data.status -ne 'passed' -or
        $clean.data.missing.Count -ne $expectedMissing) { throw 'Clean offline startup check failed' }
    Write-Output "PASS clean $flavor package, $expectedJars drivers, $expectedMissing optional"
    foreach ($targetVersion in @($version,"$version.0")) {
        $checkUpdate=Start-Process -WindowStyle Hidden -FilePath $testExe -WorkingDirectory $base -ArgumentList @('--update-check',$targetVersion) -PassThru -Wait
        $expectedCode=if ($targetVersion -ceq $version) {0} else {64}
        if ($checkUpdate.ExitCode -ne $expectedCode) {throw 'Update candidate start check failed'}
    }
    $output.updateProbe=$true
    if ($NativeWindow) {
        $fresh=@(Get-ChildItem -LiteralPath (Join-Path $storage 'versions') -Directory)
        if ($fresh.Count -ne 1) {throw 'Unexpected clean environment'}
        $freshPython=Join-Path $fresh[0].FullName 'python\python.exe'
        & $freshPython -I -S -B -X utf8 tests/render.py $fresh[0].FullName
        if ($LASTEXITCODE) {throw 'Packaged client rendering failed'}
        $releaseDir=Split-Path -Parent $exe
        Copy-Item -LiteralPath (Join-Path $root 'build\review\home.png') -Destination (Join-Path $releaseDir '界面预览.png')
        Copy-Item -LiteralPath (Join-Path $root 'build\review\export.png') -Destination (Join-Path $releaseDir '快速导出.png')
        Copy-Item -LiteralPath (Join-Path $root 'build\review\drivers.png') -Destination (Join-Path $releaseDir '驱动中心.png')
    }
    $pins = Get-Content -Raw -LiteralPath (Join-Path $root 'tools\pins.json') | ConvertFrom-Json
    foreach ($prop in $pins.psobject.Properties) {
        if ($prop.Name -notlike 'jdbc-*') {continue}
        $item=$prop.Value
        $jar=Join-Path $root ('build\downloads\'+$item.file)
        if ((Get-FileHash -LiteralPath $jar).Hash -ne $item.sha256) {throw 'Test artifact digest differs'}
        $dir=Join-Path $storage ('drivers\'+$item.sha256)
        New-Item -ItemType Directory -Path $dir -Force | Out-Null
        Copy-Item -LiteralPath $jar -Destination (Join-Path $dir 'driver.jar')
    }
    foreach ($round in 1,2) {
        $run=Invoke-DBTurboOfflineCheck
        $check=$run.data
        $loaded=@($check.probes.psobject.Properties | Where-Object { $_.Value -eq $true })
        Write-Output "Round $round result $($run.code) $($check.status) loaded $($loaded.Count) in $($run.seconds)s"
        if ($run.code -ne 0 -or $check.status -ne 'passed' -or $loaded.Count -ne 28 -or -not $check.sqlite -or -not $check.gui -or $check.driverFiles -ne 26) {
            throw "Self-test failed at $($check.stage) $($check.error)"
        }
        $versions=@(Get-ChildItem -LiteralPath (Join-Path $storage 'versions') -Directory)
        if ($versions.Count -ne 1 -or $versions[0].Name -notmatch ('^'+[regex]::Escape($version)+'-[a-f0-9]{14}$')) {throw 'Unexpected version directory'}
        if ($round -eq 1) {
            $image=$versions[0].FullName
            $stamp=$versions[0].CreationTimeUtc
            $output.selftest=$true
            $output.coldTestSeconds=$run.seconds
            $output.report=$check
        } else {
            if ($image -ne $versions[0].FullName -or $stamp -ne $versions[0].CreationTimeUtc){throw 'Runtime was not reused'}
            $output.repeat=$true
            $output.secondTestSeconds=$run.seconds
        }
    }
    if ($NativeWindow) {
        $py=Join-Path $image 'python\pythonw.exe'
        $p=Start-Process -WindowStyle Hidden -FilePath $testExe -WorkingDirectory $base -PassThru
        $limit=[DateTime]::UtcNow.AddSeconds(45)
        do {
            Start-Sleep -Milliseconds 200
            $win=@(Get-Process -Name pythonw -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $py })
        } while (-not $win.Count -and -not $p.HasExited -and [DateTime]::UtcNow -lt $limit)
        if ($win.Count -ne 1) { throw 'Could not confirm the exact isolated GUI process' }
        $windowPid=$win[0].Id
        $python=Join-Path $image 'python\python.exe'
        & $python -I -S -B -X utf8 tests/window_check.py $windowPid
        if ($LASTEXITCODE) {throw 'Test GUI did not respond'}
        if (-not $p.WaitForExit(12000) -or $p.ExitCode -ne 0){ throw 'GUI did not exit normally' }
        Write-Output 'PASS native Windows launcher, isolated normal startup and close'
        $output.window=$true
    }
    if ($DatabaseTests) {
        $python=Join-Path $image 'python\python.exe'
        foreach ($kind in @('h2-tcp','derby-tcp','sqlite','h2','derby')) {
            & $python -I -S -B -X utf8 tests/db_trial.py $image $kind
            if ($LASTEXITCODE) {throw "Isolated database test failed for $kind"}
        }
        & $python -I -S -B -X utf8 tests/ui_trial.py $image --tcp
        if ($LASTEXITCODE) {throw 'Isolated user interface test failed'}
        & $python -I -S -B -X utf8 tests/history_trial.py $image
        if ($LASTEXITCODE) {throw 'Protected history and connection UX tests failed'}
        $output.historyTests=$true
        & $python -I -S -B -X utf8 tests/update_trial.py $image
        if ($LASTEXITCODE) {throw 'Update dialog test failed'}
        $output.updateDialog=$true
        & $python -I -S -B -X utf8 tests/export_trial.py $image
        if ($LASTEXITCODE) {throw 'Export round-trip tests failed'}
        $output.exportTests=$true
        & $python -I -S -B -X utf8 tests/demo_check.py $image
        if ($LASTEXITCODE) {throw 'SQLite demo failed'}
        foreach ($factor in @('1','1.25','1.5','2')) {
            & $python -I -S -B -X utf8 tests/picker_trial.py $image $factor
            if ($LASTEXITCODE) {throw "Picker test failed for $factor"}
        }
        $output.databaseTests=$true
        $output.dropdowns=$true
        $output.demo=$true
    }
    if ($CheckInvalidCache) {
        # A synthetic extra file in our disposable profile only. Leave the original EXE untouched.
        $extra=Join-Path $image 'unexpected-test-file.txt'
        New-Item -ItemType File -Path $extra -Value 'not part of the shipped manifest' | Out-Null
        $negative=Invoke-DBTurboOfflineCheck
        if ($negative.code -ne 65 -or $negative.data.error -ne 'invalid cache') {throw 'Expected altered runtime to fail closed'}
        $output.invalidCache=$true
        Write-Output 'PASS unrecognized runtime file blocked'
    }
    $output | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $root 'build\portable-report.json') -Encoding utf8
    Write-Output "PASS $hash"
} finally {
    foreach ($key in $old.Keys) { [Environment]::SetEnvironmentVariable($key,$old[$key],'Process') }
    Pop-Location
}
