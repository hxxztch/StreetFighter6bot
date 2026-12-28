# Build a local Edge WebView2 window. No machine settings or global packages are changed.
[CmdletBinding()]
param([string]$Package)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.IO.Compression.FileSystem
$root = Split-Path -Parent $PSScriptRoot
$source = Join-Path $PSScriptRoot 'buckler_view\Program.cs'
$revision = (Get-FileHash -LiteralPath $source -Algorithm SHA256).Hash.Substring(0,16).ToLowerInvariant()
$dest = Join-Path $root "build\buckler_view\$revision"
$version = '1.0.4402.50'
$sha = 'CE932A5FC2E49A050839434EEC3D31F8FF0B7CB8E2FFCC79CB541B256F4B1F2B'
$compiler = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path -LiteralPath $compiler)) { throw 'Requires 64-bit Windows and .NET Framework 4.8.' }
if (-not $Package) {
    $cache = Join-Path $env:LOCALAPPDATA 'SF6-QQ-Bot\packages'
    [void](New-Item -ItemType Directory -Path $cache -Force)
    $file = "microsoft.web.webview2.$version.nupkg"
    $Package = Join-Path $cache $file
    if (-not (Test-Path -LiteralPath $Package)) {
        Invoke-WebRequest -UseBasicParsing -Uri "https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/$version/$file" -OutFile $Package -TimeoutSec 90
    }
}
if ((Get-FileHash -LiteralPath $Package -Algorithm SHA256).Hash -ne $sha) { throw 'Unexpected WebView2 package hash.' }
[void](New-Item -ItemType Directory -Path $dest -Force)
$packageFile = [IO.Compression.ZipFile]::OpenRead((Resolve-Path -LiteralPath $Package).Path)
try {
    foreach ($entry in 'lib/net462/Microsoft.Web.WebView2.Core.dll','lib/net462/Microsoft.Web.WebView2.WinForms.dll','runtimes/win-x64/native/WebView2Loader.dll') {
        $target = Join-Path $dest ([IO.Path]::GetFileName($entry))
        [IO.Compression.ZipFileExtensions]::ExtractToFile($packageFile.GetEntry($entry),$target,$true)
        $signature = Get-AuthenticodeSignature -LiteralPath $target
        if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch 'O=Microsoft Corporation,') {
            throw 'Expected a signed Microsoft WebView2 binary.'
        }
    }
} finally {
    $packageFile.Dispose()
}
$exe = Join-Path $dest 'BucklerView.exe'
& $compiler /nologo /target:winexe /platform:x64 /optimize+ /codepage:65001 "/out:$exe" /r:System.dll /r:System.Web.Extensions.dll /r:System.Windows.Forms.dll /r:System.Drawing.dll "/r:$dest\Microsoft.Web.WebView2.Core.dll" "/r:$dest\Microsoft.Web.WebView2.WinForms.dll" $source
if ($LASTEXITCODE -ne 0) { throw 'WebView2 build failed.' }
Write-Output "Built build\buckler_view\$revision\BucklerView.exe. Run python setup_session.py --browser-login."
