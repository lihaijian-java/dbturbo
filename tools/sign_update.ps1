#requires -Version 7.4
[CmdletBinding()]
param(
    [Parameter(Mandatory)]
    [ValidateSet('Initialize','Sign','Verify')]
    [string]$Action
)
# Only a maintainer runs this tool. No signing key or credentials enter a client build.
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$trust = Join-Path $root 'launcher/updater/release.pub'
$ascii = [Text.Encoding]::ASCII
$algorithm = [Security.Cryptography.HashAlgorithmName]::SHA256
$format = [Security.Cryptography.DSASignatureFormat]::Rfc3279DerSequence
$context = $ascii.GetBytes('DBTurbo release signing v1')
$e = [Security.Cryptography.ECDsa]::Create([Security.Cryptography.ECCurve+NamedCurves]::nistP256)
$secret = $null

function Assert-DBTurboRegular([string]$Path) {
    $file = Get-Item -LiteralPath $Path -Force
    if ($file.Attributes -band [IO.FileAttributes]::ReparsePoint -or $file.FullName -ine [IO.Path]::GetFullPath($Path)) {
        throw 'Linked or redirected release path'
    }
}

function Write-DBTurboNew([string]$Path,[byte[]]$Data) {
    $s = [IO.File]::Open($Path,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::None)
    try {
        $s.Write($Data,0,$Data.Length)
        $s.Flush($true)
    } finally { $s.Dispose() }
}

try {
    if ($Action -ne 'Verify') {
        if (-not $IsWindows) {throw 'Publishing requires the original Windows user and machine.'}
        $base = [Environment]::GetFolderPath('LocalApplicationData')
        if (-not $base -or -not [IO.Path]::IsPathFullyQualified($base)) { throw 'Missing local user profile' }
        Assert-DBTurboRegular $base
        $homeDir = Join-Path $base 'DBTurboPublisher'
        $private = Join-Path $homeDir 'update-v1.dpapi'
        if ($homeDir.StartsWith($root+[IO.Path]::DirectorySeparatorChar,[StringComparison]::OrdinalIgnoreCase)) {
            throw 'Publisher storage must be outside the source tree'
        }
    }
    if ($Action -eq 'Initialize') {
        if ((Test-Path -LiteralPath $homeDir) -or (Test-Path -LiteralPath $trust)) {
            throw 'A publisher folder or trust anchor already exists. Refusing to replace either.'
        }
        Assert-DBTurboRegular (Split-Path -Parent $trust)
        $acl = [Security.AccessControl.DirectorySecurity]::new()
        $acl.SetAccessRuleProtection($true,$false)
        $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User
        $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
            $sid,'FullControl','ContainerInherit, ObjectInherit','None','Allow'))
        [IO.FileSystemAclExtensions]::Create([IO.DirectoryInfo]::new($homeDir),$acl)
        Assert-DBTurboRegular $homeDir
        $secret = $e.ExportPkcs8PrivateKey()
        $sealed = [Security.Cryptography.ProtectedData]::Protect($secret,$context,'CurrentUser')
        Write-DBTurboNew $private $sealed
        $pub = [Convert]::ToBase64String($e.ExportSubjectPublicKeyInfo())
        Write-DBTurboNew $trust $ascii.GetBytes($pub+[char]10)
        'Created the local publisher key. Commit only launcher/updater/release.pub.'
    }
    Assert-DBTurboRegular $trust
    $public = [Convert]::FromBase64String([IO.File]::ReadAllText($trust).Trim())
    $consumed = 0
    if ($Action -eq 'Verify') {
        $e.ImportSubjectPublicKeyInfo($public,[ref]$consumed)
        if ($consumed -ne $public.Length) {throw 'Invalid verification key'}
    } else {
        if ($null -ne $secret) { [Array]::Clear($secret) }
        Assert-DBTurboRegular $homeDir
        Assert-DBTurboRegular $private
        $secret = [Security.Cryptography.ProtectedData]::Unprotect([IO.File]::ReadAllBytes($private),$context,'CurrentUser')
        $e.ImportPkcs8PrivateKey($secret,[ref]$consumed)
        if ($consumed -ne $secret.Length -or
            [Convert]::ToBase64String($public) -cne [Convert]::ToBase64String($e.ExportSubjectPublicKeyInfo())) {
            throw 'Publisher key does not match the client'
        }
    }
    if ($e.KeySize -ne 256) {throw 'Wrong key size'}
    if ($Action -eq 'Initialize') {
        $probe = $e.SignData($context,$algorithm,$format)
        if (-not $e.VerifyData($context,$probe,$algorithm,$format)) { throw 'Signer self-check failed' }
        'Local key verified. Public fingerprint ' + [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($public))
        return
    }
    $version = [IO.File]::ReadAllText((Join-Path $root 'VERSION')).Trim()
    if ($version -cnotmatch '^(0|[1-9][0-9]{0,4})(\.(0|[1-9][0-9]{0,4})){2}$') {throw 'Invalid release version'}
    if ($version.Split('.') | Where-Object { [int]$_ -gt 65535 }) {throw 'Version part exceeds 65535'}
    $dist = Join-Path $root "dist/public/$version"
    foreach ($folder in @('dist','dist/public',"dist/public/$version")) {Assert-DBTurboRegular (Join-Path $root $folder)}
    $sums = Join-Path $dist 'SHA256SUMS.txt'
    Assert-DBTurboRegular $sums
    $checks = [IO.File]::ReadAllLines($sums)
    $manifest = Join-Path $dist 'DBTurbo-update-v1.txt'
    if ($Action -eq 'Sign') {
        $acceptance = Join-Path $dist 'Windows验收.json'
        Assert-DBTurboRegular $acceptance
        $receipt = [IO.File]::ReadAllText($acceptance) | ConvertFrom-Json
        if ($receipt.package.edition -cne 'public' -or $receipt.runtime.version -cne $version -or
            $receipt.updateProbe -ne $true -or $receipt.updateDialog -ne $true -or
            $checks -cnotcontains "$($receipt.sha256)  DBTurbo-windows-x64.exe") {
            throw 'Missing matching acceptance record for the public version'
        }
    }
    $body = "dbturbo/release/v1"+[char]10+"version $version"+[char]10
    foreach ($name in @('DBTurbo-windows-x64.exe','DBTurbo-macos-arm64.zip','DBTurbo-macos-x64.zip')) {
        $path = Join-Path $dist $name
        Assert-DBTurboRegular $path
        $size = (Get-Item -LiteralPath $path).Length
        if ($size -lt 1048576 -or $size -gt 1073741824) {throw "Unexpected package size for $name"}
        $sum = (Get-FileHash -Algorithm SHA256 -LiteralPath $path).Hash.ToLowerInvariant()
        if ($checks -cnotcontains "$sum  $name") {throw "Unreviewed package $name"}
        $body += "$sum $size $name"+[char]10
    }
    $data = $ascii.GetBytes($body)
    if ($Action -eq 'Sign') {
        $signature = $e.SignData($data,$algorithm,$format)
        $file = $body+'signature '+[Convert]::ToBase64String($signature)+[char]10
        Write-DBTurboNew $manifest $ascii.GetBytes($file)
    }
    Assert-DBTurboRegular $manifest
    $text = $ascii.GetString([IO.File]::ReadAllBytes($manifest))
    if (-not $text.StartsWith($body,[StringComparison]::Ordinal) -or
        $text.Substring($body.Length) -cnotmatch '\Asignature ([a-zA-Z0-9+/]{80,100}={0,2})\n\z') {
        throw 'The release statement or packages differ'
    }
    if (-not $e.VerifyData($data,[Convert]::FromBase64String($Matches[1]),$algorithm,$format)) {
        throw 'Signature verification failed'
    }
    "Verified DBTurbo $version and all three public package digests."
} finally {
    if ($null -ne $secret) { [Array]::Clear($secret) }
    $e.Dispose()
}
