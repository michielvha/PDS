function Get-PdsSecuritySourceManifest {
    [CmdletBinding()]
    param ()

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
    $manifest
}

function Get-PdsSecurityReleasePin {
    [CmdletBinding()]
    param ([Parameter(Mandatory)][string]$Id)

    Assert-PdsSecurityArtifactName -Name $Id
    $manifest = Get-PdsSecuritySourceManifest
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

function Get-PdsSecurityRepositoryFilePin {
    [CmdletBinding()]
    param ([Parameter(Mandatory)][string]$Id, [Parameter(Mandatory)][string]$SourcePath)

    Assert-PdsSecurityArtifactName -Name $Id
    foreach ($component in $SourcePath.Split('/')) {
        Assert-PdsSecurityArtifactName -Name $component
    }
    $manifest = Get-PdsSecuritySourceManifest
    $repositories = @($manifest.repositories | Where-Object { $_.id -ceq $Id })
    if ($repositories.Count -ne 1) { throw "No independently pinned source repository: $Id" }
    $repository = $repositories[0]
    if ($repository.source -cne 'github-tag' -or $repository.repository -cnotmatch '^[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*$' -or
        $repository.release -cnotmatch '^[A-Za-z0-9][A-Za-z0-9._-]*$' -or $repository.commit -cnotmatch '^[a-f0-9]{40}$') {
        throw 'Invalid pinned Git repository identity.'
    }
    $pins = @($repository.files | Where-Object { $_.path -ceq $SourcePath })
    if ($pins.Count -ne 1) { throw "No independently pinned repository file: $SourcePath" }
    $pin = $pins[0]
    if ($pin.sha256 -cnotmatch '^[a-f0-9]{64}$' -or $pin.blob -cnotmatch '^[a-f0-9]{40}$') {
        throw 'Invalid pinned Git file identity.'
    }
    $identity = [pscustomobject]@{
        id          = $Id
        source      = 'github-raw'
        repository  = $repository.repository
        release     = $repository.release
        commit      = $repository.commit
        source_path = $SourcePath
        filename    = $SourcePath.Split('/')[-1]
        blob        = $pin.blob
        sha256      = $pin.sha256
    }
    if ($pin.PSObject.Properties['authenticode_sha256']) {
        if ($pin.authenticode_sha256 -cnotmatch '^[a-f0-9]{64}$') {
            throw 'Invalid pinned Authenticode certificate identity.'
        }
        $identity | Add-Member -NotePropertyName authenticode_sha256 -NotePropertyValue $pin.authenticode_sha256
    }
    $identity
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
    if ($Pin.PSObject.Properties['blob']) {
        if ($Pin.blob -cnotmatch '^[a-f0-9]{40}$') { throw 'Invalid pinned Git blob identity.' }
        # Git uses SHA-1 for object identity. The independent SHA-256 check above
        # establishes the artifact's integrity before checking its Git identity.
        $gitHeader = [Text.Encoding]::ASCII.GetBytes("blob $($Content.Length)`0")
        $gitAlgorithm = [Security.Cryptography.SHA1]::Create()
        try {
            $bytes = [byte[]]($gitHeader + $Content)
            $gitDigest = ([BitConverter]::ToString($gitAlgorithm.ComputeHash($bytes))).Replace('-', '').ToLowerInvariant()
        }
        finally { $gitAlgorithm.Dispose() }
        if ($gitDigest -cne $Pin.blob) { throw "$($Pin.id): source does not match the pinned Git blob." }
    }
}

function Save-PdsSecurityReleaseAsset {
    [CmdletBinding(SupportsShouldProcess)]
    param (
        [Parameter(Mandatory)][string]$Id,
        [Parameter(Mandatory)][psobject]$Destination,
        [string]$OfflineDirectory,
        [ValidateNotNullOrEmpty()][string]$SourcePath
    )

    $pin = if ($PSBoundParameters.ContainsKey('SourcePath')) {
        Get-PdsSecurityRepositoryFilePin -Id $Id -SourcePath $SourcePath
    }
    else { Get-PdsSecurityReleasePin -Id $Id }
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
            $uri = if ($pin.source -eq 'github-raw') {
                "https://raw.githubusercontent.com/$($pin.repository)/$($pin.commit)/$($pin.source_path)"
            }
            else { "https://github.com/$($pin.repository)/releases/download/$($pin.release)/$($pin.filename)" }
            $content = $client.GetByteArrayAsync($uri).GetAwaiter().GetResult()
        }
        finally { $client.Dispose() }
    }
    Assert-PdsSecurityReleaseContent -Pin $pin -Content $content
    Write-PdsSecurityArtifact -Directory $Destination -Name $pin.filename -Content $content
    $pin.filename
}

function Get-PdsSecuritySignedFileIdentity {
    [CmdletBinding()]
    param (
        [Parameter(Mandatory)][string]$Id,
        [Parameter(Mandatory)][string]$SourcePath,
        [Parameter(Mandatory)][psobject]$Directory
    )

    $pin = Get-PdsSecurityRepositoryFilePin -Id $Id -SourcePath $SourcePath
    if (-not $pin.PSObject.Properties['authenticode_sha256']) {
        throw 'No independently pinned Authenticode certificate identity for this source.'
    }
    Assert-PdsSecurityDirectoryCurrent -Directory $Directory
    if (-not $Directory.Private) { throw 'Signature verification requires a private source directory.' }
    $path = Join-Path $Directory.Path $pin.filename
    $handle = [Pds.Security.NativePath]::OpenInput($path, $false)
    try {
        $content = Read-PdsSecurityArtifact -Directory $Directory -Name $pin.filename -MaxBytes 512MB
        Assert-PdsSecurityReleaseContent -Pin $pin -Content $content
        $signature = Microsoft.PowerShell.Security\Get-AuthenticodeSignature -LiteralPath $path -ErrorAction Stop
        if ($signature.Status -ne 'Valid' -or -not $signature.SignerCertificate) {
            throw "Pinned release Authenticode signature validation failed: $($signature.Status)."
        }
        $algorithm = [Security.Cryptography.SHA256]::Create()
        try {
            $certificateDigest = ([BitConverter]::ToString($algorithm.ComputeHash($signature.SignerCertificate.RawData))).Replace('-', '').ToLowerInvariant()
        }
        finally { $algorithm.Dispose() }
        if ($certificateDigest -cne $pin.authenticode_sha256) {
            throw 'Release signer does not match the pinned Authenticode certificate.'
        }
        Assert-PdsSecurityDirectoryCurrent -Directory $Directory
        [pscustomobject]@{
            id             = $pin.id
            release        = $pin.release
            content_sha256 = $pin.sha256
            signer_sha256  = $certificateDigest
            status         = 'Valid'
        }
    }
    finally { $handle.Dispose() }
}

function ConvertFrom-PdsSecurityHardeningKittyList {
    [CmdletBinding()]
    param (
        [Parameter(Mandatory)][byte[]]$Content,
        [Parameter(Mandatory)][psobject]$Pin,
        [Parameter(Mandatory)][ValidateSet('machine', 'user')][string]$Scope,
        [Parameter(Mandatory)][ValidateRange(1, 100000)][int]$ExpectedCount
    )

    Assert-PdsSecurityReleaseContent -Pin $Pin -Content $Content
    $text = [Text.UTF8Encoding]::new($false, $true).GetString($Content).TrimStart([char]0xFEFF)
    $columns = 'ID,Category,Name,Method,MethodArgument,RegistryPath,RegistryItem,RegistryPathIntune,RegistryPathDCP,RegistryItemIntune,ClassName,Namespace,Property,DefaultValue,DefaultValueIntune,RecommendedValue,RecommendedValueIntune,Operator,OperatorIntune,Severity,Filter'
    if (($text -split '\r?\n', 2)[0] -cne $columns -or $text.Contains([char]0)) {
        throw 'Unexpected HardeningKitty source list format.'
    }
    $rows = @(ConvertFrom-Csv -InputObject $text -ErrorAction Stop)
    if ($rows.Count -ne $ExpectedCount) { throw 'HardeningKitty list differs from the pinned inventory count.' }
    $counts = @{}
    foreach ($row in $rows) {
        if ($row.ID -cnotmatch '^[0-9]{1,20}$' -or -not $row.Name -or -not $row.Method) {
            throw 'Invalid HardeningKitty source rule identity.'
        }
        $counts[$row.ID]++
    }
    $seen = [Collections.Generic.HashSet[string]]::new([StringComparer]::Ordinal)
    $algorithm = [Security.Cryptography.SHA256]::Create()
    try {
        $ordinal = 0
        $inventory = foreach ($row in $rows) {
            $ordinal++
            $ruleId = "${Scope}:$($row.ID)"
            if ($counts[$row.ID] -gt 1) {
                # Duplicate native IDs can describe different settings. Bind them
                # to the setting identity, excluding the expected value and severity.
                $setting = @($row.Name, $row.Method, $row.MethodArgument, $row.RegistryPath, $row.RegistryItem,
                    $row.RegistryPathIntune, $row.RegistryPathDCP, $row.RegistryItemIntune, $row.ClassName,
                    $row.Namespace, $row.Property, $row.Filter) -join "`0"
                $digest = ([BitConverter]::ToString($algorithm.ComputeHash([Text.Encoding]::UTF8.GetBytes($setting)))).Replace('-', '').ToLowerInvariant()
                $ruleId += "@$digest"
            }
            if (-not $seen.Add($ruleId)) { throw 'Ambiguous duplicate HardeningKitty source setting.' }
            [pscustomobject]@{
                id         = $ruleId
                native_id  = $row.ID
                scope      = $Scope
                name       = $row.Name
                method     = $row.Method
                source_row = $ordinal
            }
        }
        $inventory
    }
    finally { $algorithm.Dispose() }
}

function Get-PdsSecurityHardeningKittyInventory {
    [CmdletBinding()]
    param (
        [Parameter(Mandatory)][psobject]$List,
        [Parameter(Mandatory)][psobject]$Directory
    )

    $pin = Get-PdsSecurityRepositoryFilePin -Id 'hardeningkitty' -SourcePath $List.path
    if ($pin.sha256 -cne $List.sha256 -or $List.scope -cnotin @('machine', 'user') -or
        $pin.filename -cnotmatch "^finding_list_.*_$($List.scope)\.csv$") {
        throw 'HardeningKitty list differs from the pinned source identity.'
    }
    $content = Read-PdsSecurityArtifact -Directory $Directory -Name $pin.filename -MaxBytes 16MB
    ConvertFrom-PdsSecurityHardeningKittyList -Content $content -Pin $pin -Scope $List.scope -ExpectedCount $List.inventory_count
}

function Invoke-PdsSecurityPinnedJq {
    [CmdletBinding()]
    param (
        [Parameter(Mandatory)][string]$Path,
        [Parameter(Mandatory)][string[]]$Arguments,
        [Parameter(Mandatory)][AllowEmptyString()][string]$InputJson
    )

    $pin = Get-PdsSecurityReleasePin -Id 'jq-windows-x64'
    if (-not [IO.Path]::IsPathRooted($Path) -or [IO.Path]::GetFileName($Path) -cne $pin.filename) {
        throw 'A pinned Windows jq executable is required.'
    }
    $directory = Open-PdsSecurityDirectory -Path ([IO.Path]::GetDirectoryName($Path)) -Private
    try {
        $handle = [Pds.Security.NativePath]::OpenInput($Path, $false)
        try {
            # Keep the verified file open without write or delete sharing while jq runs.
            $content = Read-PdsSecurityArtifact -Directory $directory -Name $pin.filename -MaxBytes 512MB
            Assert-PdsSecurityReleaseContent -Pin $pin -Content $content
            Assert-PdsSecurityDirectoryCurrent -Directory $directory
            $OutputEncoding = [Text.UTF8Encoding]::new($false)
            $result = @($InputJson | & $Path @Arguments)
            [pscustomobject]@{ Output = $result; ExitCode = $LASTEXITCODE }
        }
        finally { $handle.Dispose() }
    }
    finally { Close-PdsSecurityDirectory -Directory $directory }
}
