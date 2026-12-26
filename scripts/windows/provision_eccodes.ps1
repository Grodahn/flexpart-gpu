<#
.SYNOPSIS
Install the pinned Windows ecCodes package and its build environment for Cargo (#602).

.DESCRIPTION
Installs the packages of eccodes-win-64.lock, each checked against its SHA-256, below
-Destination and changes nothing else on the machine. The script verifies the libraries named in
eccodes-win-64.json and writes env.ps1. Load that file in every shell that calls Cargo:

    powershell -ExecutionPolicy Bypass -File scripts/windows/provision_eccodes.ps1
    . ./.local-eccodes/env.ps1

In GitHub Actions the same variables also go to the later steps of the job.
#>
param(
    [string]$Destination = (Join-Path (Split-Path -Parent (Split-Path -Parent $PSScriptRoot)) '.local-eccodes')
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$MicromambaUrl = 'https://conda.anaconda.org/conda-forge/win-64/micromamba-2.4.0-0.tar.bz2'
$MicromambaSha256 = '5ee99f740cd7ea8e0233766edb181079957caca78ac4d3ee5cbab758a4fa3e32'

function Assert-Sha256([string]$Path, [string]$Expected) {
    $actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $Path).Hash
    if ($actual -ne $Expected) { throw "$Path has SHA-256 $actual, expected $Expected" }
}

function Assert-ExitCode([string]$Command) {
    if ($LASTEXITCODE -ne 0) { throw "$Command failed with exit code $LASTEXITCODE" }
}

# pkg-config splits its output at blanks.
if ($Destination -match '\s') { throw "choose a -Destination without blanks: $Destination" }
$package = Get-Content -Raw -LiteralPath (Join-Path $PSScriptRoot 'eccodes-win-64.json') | ConvertFrom-Json
New-Item -ItemType Directory -Force -Path $Destination | Out-Null
$local = (Resolve-Path -LiteralPath $Destination).Path
$prefix = Join-Path $local 'env'
$complete = Join-Path $local 'installed.lock'
$lock = Join-Path $PSScriptRoot 'eccodes-win-64.lock'

if (Test-Path -LiteralPath $complete) {
    if ((Get-FileHash -LiteralPath $complete).Hash -ne (Get-FileHash -LiteralPath $lock).Hash) {
        throw "$local holds other packages; remove it and run this script again"
    }
}
elseif (Test-Path -LiteralPath $prefix) {
    throw "$local holds an incomplete installation; remove it and run this script again"
}
else {
    $archive = Join-Path $local 'micromamba.tar.bz2'
    Invoke-WebRequest -UseBasicParsing -Uri $MicromambaUrl -OutFile $archive
    Assert-Sha256 $archive $MicromambaSha256
    & "$env:SystemRoot\System32\tar.exe" -xf $archive -C $local 'Library/bin/micromamba.exe'
    Assert-ExitCode 'tar'
    # The lock is explicit: nothing is solved, and a file with another SHA-256 is an error.
    & (Join-Path $local 'Library\bin\micromamba.exe') create --yes --quiet --no-rc `
        --root-prefix (Join-Path $local 'mamba-root') --prefix $prefix --file $lock
    Assert-ExitCode 'micromamba create'
    Copy-Item -LiteralPath $lock -Destination $complete
}

$sdk = (Join-Path $prefix 'Library').Replace('\', '/')
foreach ($library in $package.libraries_sha256.PSObject.Properties) {
    Assert-Sha256 "$sdk/bin/$($library.Name)" $library.Value
}

# The eccodes.pc of the package names import libraries that the package set does not have.
$pkgconfig = Join-Path $local 'pkgconfig'
New-Item -ItemType Directory -Force -Path $pkgconfig | Out-Null
[IO.File]::WriteAllLines((Join-Path $pkgconfig 'eccodes.pc'), [string[]]@(
    "sdk=$sdk"
    'libdir=${sdk}/lib'
    'includedir=${sdk}/include'
    'Name: eccodes'
    'Description: ecCodes Windows DLL and import library'
    "Version: $($package.eccodes_version)"
    'Libs: -L${libdir} -leccodes'
    'Cflags: -I${includedir}'
))

$variables = [ordered]@{
    PKG_CONFIG               = "$sdk/bin/pkg-config.exe"
    PKG_CONFIG_PATH          = $pkgconfig.Replace('\', '/')
    LIBCLANG_PATH            = "$sdk/bin"
    BINDGEN_EXTRA_CLANG_ARGS = '--target=x86_64-pc-windows-msvc'
}
$bin = "$sdk/bin".Replace('/', '\')
$settings = @($variables.GetEnumerator() | ForEach-Object { "`$env:$($_.Key) = '$($_.Value)'" })
$settings += "`$env:PATH = '$bin;' + `$env:PATH"
# eccodes_memfs.dll holds the definitions of the library. These variables would replace them,
# and PowerShell 7.5 no longer removes a variable that gets an empty value.
$settings += 'Remove-Item -ErrorAction SilentlyContinue Env:ECCODES_DEFINITION_PATH, Env:ECCODES_SAMPLES_PATH'
$environment = Join-Path $local 'env.ps1'
[IO.File]::WriteAllLines($environment, [string[]]$settings)
. $environment
if ($env:GITHUB_ENV) {
    $variables.GetEnumerator() |
        ForEach-Object { "$($_.Key)=$($_.Value)" } | Out-File -Append -Encoding utf8 $env:GITHUB_ENV
    $bin | Out-File -Append -Encoding utf8 $env:GITHUB_PATH
}

$version = & $env:PKG_CONFIG --modversion eccodes
Assert-ExitCode 'pkg-config'
$tool = & "$sdk/bin/codes_info.exe" -v
Assert-ExitCode 'codes_info'
$definitions = & "$sdk/bin/codes_info.exe" -d
Assert-ExitCode 'codes_info'
if ("$version".Trim() -ne $package.eccodes_version -or "$tool".Trim() -ne $package.eccodes_version) {
    throw "expected ecCodes $($package.eccodes_version), found $version (pkg-config) and $tool (library)"
}
if ("$definitions" -notlike '*MEMFS*') { throw "unexpected ecCodes definitions: $definitions" }
Write-Output "ecCodes $version with definitions $definitions. Load $environment before calling Cargo."
