# Fetch public pages with the system HTTP client. The bot never runs this file.
[CmdletBinding()]
param([switch] $Write)

$ErrorActionPreference = 'Stop'
$tool = Join-Path -Path $PSScriptRoot -ChildPath 'sync_sf6_data.py'
$sources = & python -B -X utf8 $tool --sources
if ($LASTEXITCODE -ne 0) { throw 'Could not load the SF6 source list.' }
$pages = ($sources | ConvertFrom-Json).PSObject.Properties
$mode = if ($Write) { '--write' } else { '--check' }

$pages | ForEach-Object {
    $url = [Uri]$_.Value
    if ($url.Scheme -ne 'https' -or $url.Host -ne 'www.streetfighter.com' -or
        !$url.AbsolutePath.StartsWith('/6/') -or $url.UserInfo -or $url.Query -or $url.Fragment) {
        throw 'Unexpected SF6 source.'
    }
    $response = Invoke-WebRequest -UseBasicParsing -Uri $url -MaximumRedirection 0 -TimeoutSec 25
    if ($response.StatusCode -ne 200 -or $response.RawContentLength -gt 8MB) {
        throw "Invalid page $($_.Name)"
    }
    $_.Name + ' ' + [Convert]::ToBase64String($response.RawContentStream.ToArray())
} | & python -B -X utf8 $tool --stdin $mode

if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
