function Get-PdsSecurityReleasePin {
    [CmdletBinding()]
    param ([Parameter(Mandatory)][string]$Id)

    Assert-PdsSecurityArtifactName -Name $Id
    $directory = Open-PdsSecurityDirectory -Path (Get-PdsSecurityDataDirectory)
    try {
        $bytes = Read-PdsSecurityArtifact -Directory $directory -Name 'source-lock.json'
        $manifest = [Text.Encoding]::UTF8.GetString($bytes) | ConvertFrom-Json -ErrorAction Stop
    }
    finally {
        Close-PdsSecurityDirectory -Directory $directory
    }
    if ($manifest.schema_version -ne 1) {
        throw 'Unsupported security source lock schema.'
    }
    $pins = @($manifest.assets | Where-Object { $_.id -ceq $Id })
    if ($pins.Count -ne 1) {
        throw "No independently pinned release asset: $Id"
    }
    $pin = $pins[0]
    if ($pin.source -cne 'github-release' -or $pin.repository -cnotmatch '^[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*$' -or
        $pin.release -cnotmatch '^[A-Za-z0-9][A-Za-z0-9._-]*$' -or $pin.sha256 -cnotmatch '^[a-f0-9]{64}$') {
        throw 'Invalid pinned GitHub release identity.'
    }
    Assert-PdsSecurityArtifactName -Name $pin.filename
    $pin
}

function Assert-PdsSecurityReleaseContent {
    [CmdletBinding()]
    param (
        [Parameter(Mandatory)][psobject]$Pin,
        [Parameter(Mandatory)][AllowEmptyCollection()][byte[]]$Content
    )

    if ($Pin.sha256 -cnotmatch '^[a-f0-9]{64}$') {
        throw 'Expected an exact SHA-256 pin.'
    }
    if ($Content.LongLength -gt 512MB) {
        throw 'Release asset exceeds the acquisition limit.'
    }
    $algorithm = [Security.Cryptography.SHA256]::Create()
    try {
        $digest = ([BitConverter]::ToString($algorithm.ComputeHash($Content))).Replace('-', '').ToLowerInvariant()
    }
    finally {
        $algorithm.Dispose()
    }
    if ($digest -cne $Pin.sha256) {
        throw "$($Pin.id): release does not match the pinned SHA-256."
    }
}

function Save-PdsSecurityReleaseAsset {
    [CmdletBinding(SupportsShouldProcess)]
    param (
        [Parameter(Mandatory)][string]$Id,
        [Parameter(Mandatory)][psobject]$Destination,
        [string]$OfflineDirectory
    )

    $pin = Get-PdsSecurityReleasePin -Id $Id
    Assert-PdsSecurityDirectoryCurrent -Directory $Destination
    if (-not $Destination.Private) { throw 'Release acquisition requires a private destination.' }
    $path = Join-Path $Destination.Path $pin.filename
    if (-not $PSCmdlet.ShouldProcess($path, "Acquire pinned release $($pin.release)")) { return }

    if ($PSBoundParameters.ContainsKey('OfflineDirectory')) {
        $offline = Open-PdsSecurityDirectory -Path $OfflineDirectory
        try {
            $content = Read-PdsSecurityArtifact -Directory $offline -Name $pin.filename -MaxBytes 512MB
        }
        finally { Close-PdsSecurityDirectory -Directory $offline }
    }
    else {
        Add-Type -AssemblyName System.Net.Http
        $client = [Net.Http.HttpClient]::new()
        try {
            $client.Timeout = [TimeSpan]::FromSeconds(60)
            $client.MaxResponseContentBufferSize = 512MB
            $uri = "https://github.com/$($pin.repository)/releases/download/$($pin.release)/$($pin.filename)"
            $content = $client.GetByteArrayAsync($uri).GetAwaiter().GetResult()
        }
        finally { $client.Dispose() }
    }
    Assert-PdsSecurityReleaseContent -Pin $pin -Content $content
    Write-PdsSecurityArtifact -Directory $Destination -Name $pin.filename -Content $content
    $pin.filename
}
