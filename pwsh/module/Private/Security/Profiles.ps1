function Get-PdsSecurityDataDirectory {
    $moduleData = Join-Path $PSScriptRoot 'data'
    if (Test-Path -LiteralPath $moduleData -PathType Container) {
        return $moduleData
    }
    $checkoutData = Join-Path -Path $PSScriptRoot -ChildPath '../../../../bash/common/security/data'
    if (-not (Test-Path -LiteralPath $checkoutData -PathType Container)) {
        throw 'PDS security policy data is unavailable.'
    }
    (Resolve-Path -LiteralPath $checkoutData).Path
}

function Get-PdsSecurityWindowsHostInfo {
    [pscustomobject]@{
        OperatingSystem        = Get-CimInstance -ClassName Win32_OperatingSystem -ErrorAction Stop
        ProcessorArchitectures = @(Get-CimInstance -ClassName Win32_Processor -ErrorAction Stop | Select-Object -ExpandProperty Architecture -Unique)
        CurrentVersion         = Get-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion' -ErrorAction Stop
    }
}

function Get-PdsSecurityHostIdentity {
    [CmdletBinding()]
    param (
        [Parameter(Mandatory)]
        [ValidateSet('workstation', 'server')]
        [string]$Role,
        [Parameter(Mandatory)]
        [ValidatePattern('^[A-Za-z0-9][A-Za-z0-9_.:@-]{0,159}$')]
        [string]$HostId
    )

    $nativeMetadata = Get-PdsSecurityWindowsHostInfo
    $operatingSystem = $nativeMetadata.OperatingSystem
    $processorArchitectures = @($nativeMetadata.ProcessorArchitectures)
    if ($processorArchitectures.Count -ne 1 -or $processorArchitectures[0] -ne 9) {
        throw 'Unsupported or ambiguous Windows architecture.'
    }
    $metadata = $nativeMetadata.CurrentVersion
    $edition = $null
    $release = $null

    # Major build identifiers from Microsoft Windows release health documentation.
    if ($operatingSystem.ProductType -eq 1 -and $operatingSystem.BuildNumber -eq '26200' -and $metadata.DisplayVersion -eq '25H2' -and $metadata.EditionID -eq 'Professional' -and $Role -eq 'workstation') {
        $release = '25H2'
        $edition = 'Pro'
    }
    elseif ($operatingSystem.ProductType -eq 3 -and $metadata.EditionID -in @('ServerStandard', 'ServerStandardEval') -and $metadata.InstallationType -eq 'Server' -and $Role -eq 'server') {
        switch ($operatingSystem.BuildNumber) {
            '20348' { $release = '2022' }
            '26100' { $release = '2025' }
        }
        $edition = 'Standard Desktop Experience'
    }
    if (-not $release) {
        throw 'Unsupported Windows release, edition or role.'
    }

    [pscustomobject]@{
        id           = $HostId
        family       = 'windows'
        release      = $release
        architecture = 'x64'
        edition      = $edition
        role         = $Role
    }
}

function Get-PdsSecurityScopeResult {
    [CmdletBinding()]
    param (
        [Parameter(Mandatory)][string]$OperatorSid,
        [Parameter(Mandatory)][bool]$Elevated,
        [string]$TargetSid,
        [string]$TargetRecord,
        [bool]$TargetAccessible = $false
    )

    $privilege = 'unprivileged'
    if ($Elevated) {
        $privilege = 'elevated'
    }
    if (-not $TargetSid) {
        return [pscustomobject]@{ kind = 'machine'; principal = $null; privilege = $privilege }
    }
    if (-not $Elevated -and $TargetSid -ne $OperatorSid) {
        throw 'The requested user scope is not accessible without elevation.'
    }
    if (-not $TargetAccessible -or $TargetSid -notmatch '^S-\d+(?:-\d+)+$' -or $TargetRecord -notmatch '^[a-f0-9]{64}$') {
        throw 'The selected user profile is inaccessible or its identity is invalid.'
    }
    [pscustomobject]@{
        kind      = 'user'
        principal = [pscustomobject]@{ kind = 'sid'; id = $TargetSid; record = $TargetRecord }
        privilege = $privilege
    }
}

function Get-PdsSecurityScope {
    [CmdletBinding()]
    param ([string]$TargetUser)

    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    try {
        $principal = [Security.Principal.WindowsPrincipal]::new($identity)
        $elevated = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
        if ([string]::IsNullOrWhiteSpace($TargetUser)) {
            return (Get-PdsSecurityScopeResult -OperatorSid $identity.User.Value -Elevated $elevated)
        }

        if ($TargetUser -match '^S-\d+(?:-\d+)+$') {
            $sid = [Security.Principal.SecurityIdentifier]::new($TargetUser)
        }
        else {
            $account = [Security.Principal.NTAccount]::new($TargetUser)
            $sid = $account.Translate([Security.Principal.SecurityIdentifier])
        }
        $canonicalAccount = $sid.Translate([Security.Principal.NTAccount])
        $roundtripSid = $canonicalAccount.Translate([Security.Principal.SecurityIdentifier])
        if ($sid.Value -ne $roundtripSid.Value) {
            throw 'The target account identity is ambiguous.'
        }
        if (-not $elevated -and $sid.Value -ne $identity.User.Value) {
            throw 'The requested user scope is not accessible without elevation.'
        }
        if (-not (Test-Path -LiteralPath ("Registry::HKEY_USERS\{0}" -f $sid.Value))) {
            throw 'The selected user profile is inaccessible or not loaded.'
        }

        $profiles = @(Get-CimInstance -ClassName Win32_UserProfile -Filter "SID='$($sid.Value)'" -ErrorAction Stop)
        if ($profiles.Count -ne 1 -or $profiles[0].SID -cne $sid.Value -or -not $profiles[0].Loaded -or
            -not [IO.Path]::IsPathRooted([string]$profiles[0].LocalPath)) { throw 'The selected native user profile identity is inaccessible or ambiguous.' }
        $profileRecord = [IO.Path]::GetFullPath([string]$profiles[0].LocalPath).ToLowerInvariant()
        $algorithm = [Security.Cryptography.SHA256]::Create()
        try {
            $bytes = [Text.Encoding]::UTF8.GetBytes("$($sid.Value)|$($canonicalAccount.Value)|$profileRecord")
            $record = ([BitConverter]::ToString($algorithm.ComputeHash($bytes))).Replace('-', '').ToLowerInvariant()
        }
        finally {
            $algorithm.Dispose()
        }
        Get-PdsSecurityScopeResult -OperatorSid $identity.User.Value -Elevated $elevated -TargetSid $sid.Value -TargetRecord $record -TargetAccessible $true
    }
    finally {
        $identity.Dispose()
    }
}

function Get-PdsSecurityProviderCandidate {
    param ([psobject]$Provider, [string]$Release, [psobject]$SourceManifest)

    $candidate = $Provider.PSObject.Copy()
    $sourceId = if ($Provider.PSObject.Properties['source_id']) { $Provider.source_id }
    if ($Provider.PSObject.Properties['content_by_release']) {
        $entry = $Provider.content_by_release.PSObject.Properties[$Release]
        if (-not $entry) { throw 'No matching release content.' }
        $candidate.PSObject.Properties.Remove('content_by_release')
        $candidate | Add-Member -NotePropertyName native_content -NotePropertyValue $entry.Value
        $sourceId = $entry.Value.source_id
    }
    if (-not $sourceId) { return $candidate }
    $assets = @($SourceManifest.assets | Where-Object id -CEQ $sourceId)
    $repositories = @($SourceManifest.repositories | Where-Object id -CEQ $sourceId)
    $references = @($SourceManifest.references | Where-Object id -CEQ $sourceId)
    $unqualified = $SourceManifest.unqualified.PSObject.Properties[$sourceId]
    if ($assets.Count -eq 1 -and $repositories.Count -eq 0 -and $references.Count -eq 0 -and -not $unqualified) {
        $identity = [pscustomobject]@{ id = $sourceId; release = $assets[0].release; sha256 = $assets[0].sha256; qualification = 'required' }
    }
    elseif ($repositories.Count -eq 1 -and $assets.Count -eq 0 -and $references.Count -eq 0 -and -not $unqualified) {
        $identity = [pscustomobject]@{ id = $sourceId; release = $repositories[0].release; commit = $repositories[0].commit; qualification = 'required' }
    }
    elseif ($references.Count -eq 1 -and $assets.Count -eq 0 -and $repositories.Count -eq 0 -and -not $unqualified) {
        $identity = [pscustomobject]@{ id = $sourceId; release = $references[0].release; sha256 = $references[0].sha256; qualification = 'required' }
    }
    elseif ($unqualified -and $assets.Count -eq 0 -and $repositories.Count -eq 0 -and $references.Count -eq 0) {
        $identity = [pscustomobject]@{ id = $sourceId; qualification = 'required'; reason = $unqualified.Value }
    }
    else { throw 'Unrecognized or ambiguous provider source.' }
    $candidate | Add-Member -NotePropertyName source_identity -NotePropertyValue $identity
    $candidate
}

function Get-PdsSecurityProfilesInternal {
    [CmdletBinding()]
    param ([Parameter(Mandatory)][psobject]$HostIdentity)

    $dataDirectory = Get-PdsSecurityDataDirectory
    $matrix = Get-Content -LiteralPath (Join-Path $dataDirectory 'support-matrix.json') -Raw -ErrorAction Stop | ConvertFrom-Json -ErrorAction Stop
    $manifest = Get-Content -LiteralPath (Join-Path $dataDirectory 'source-lock.json') -Raw -ErrorAction Stop | ConvertFrom-Json -ErrorAction Stop
    if ($matrix.schema_version -ne 1 -or $manifest.schema_version -ne 1 -or $HostIdentity.family -ne 'windows') {
        throw 'Unsupported security matrix or host family.'
    }
    $targets = @($matrix.targets | Where-Object {
            $_.family -eq 'windows' -and $_.release -ccontains $HostIdentity.release -and
            $_.edition -ccontains $HostIdentity.edition -and $_.architecture -ccontains $HostIdentity.architecture
        })
    if ($targets.Count -ne 1) {
        throw 'Unsupported or ambiguous Windows host combination.'
    }
    $target = $targets[0]
    foreach ($role in $target.roles) {
        [pscustomobject]@{
            id            = ('windows-{0}-{1}-{2}-{3}' -f $HostIdentity.edition.Replace(' ', '-'), $HostIdentity.release, $HostIdentity.architecture, $role)
            family        = 'windows'
            distribution  = $null
            edition       = $HostIdentity.edition
            release       = $HostIdentity.release
            architecture  = $HostIdentity.architecture
            role          = $role
            providers     = @($target.providers | ForEach-Object { Get-PdsSecurityProviderCandidate -Provider $_ -Release $HostIdentity.release -SourceManifest $manifest })
            qualification = 'required'
        }
    }
}

function Read-PdsSecurityPolicyDocument {
    param ([Parameter(Mandatory)][string]$Path, [switch]$WithDigest)

    if (-not [IO.Path]::IsPathRooted($Path)) { throw 'A trusted, absolute policy input path is required.' }
    $directory = Open-PdsSecurityDirectory -Path ([IO.Path]::GetDirectoryName($Path))
    try {
        $content = Read-PdsSecurityArtifact -Directory $directory -Name ([IO.Path]::GetFileName($Path))
        $text = [Text.Encoding]::UTF8.GetString($content).TrimStart([char]0xFEFF)
        $text | ConvertFrom-Json -ErrorAction Stop | Out-Null
        if ($WithDigest) {
            $algorithm = [Security.Cryptography.SHA256]::Create()
            try {
                $digest = ([BitConverter]::ToString($algorithm.ComputeHash($content))).Replace('-', '').ToLowerInvariant()
            }
            finally { $algorithm.Dispose() }
            return [pscustomobject]@{ Content = $text; Sha256 = $digest }
        }
        $text
    }
    finally { Close-PdsSecurityDirectory -Directory $directory }
}

function Resolve-PdsSecurityPolicyInternal {
    [CmdletBinding()]
    param (
        [Parameter(Mandatory)][string]$PolicyPath,
        [Parameter(Mandatory)][string]$HostPath,
        [Parameter(Mandatory)][string]$JqExecutable,
        [string]$ExceptionsPath,
        [string]$Date = ([DateTime]::UtcNow.ToString('yyyy-MM-dd'))
    )

    $dataDirectory = Get-PdsSecurityDataDirectory
    $directory = Open-PdsSecurityDirectory -Path $dataDirectory
    $filters = [System.Collections.Generic.List[Microsoft.Win32.SafeHandles.SafeFileHandle]]::new()
    try {
        foreach ($name in @('support.jq', 'resolve-policy.jq')) {
            $filter = Join-Path $directory.Path $name
            $filters.Add([Pds.Security.NativePath]::OpenInput($filter, $false))
            Assert-PdsSecurityTrustedAcl -Path $filter
        }
        if (-not $ExceptionsPath) { $ExceptionsPath = Join-Path $directory.Path 'empty-exceptions.json' }
        $catalogue = Read-PdsSecurityPolicyDocument -Path (Join-Path $directory.Path 'controls.json') -WithDigest
        $documents = [ordered]@{
            matrix           = Read-PdsSecurityPolicyDocument -Path (Join-Path $directory.Path 'support-matrix.json')
            catalogue        = $catalogue.Content
            catalogue_digest = (ConvertTo-Json -InputObject $catalogue.Sha256 -Compress)
            sources          = Read-PdsSecurityPolicyDocument -Path (Join-Path $directory.Path 'source-lock.json')
            host             = Read-PdsSecurityPolicyDocument -Path $HostPath
            policy           = Read-PdsSecurityPolicyDocument -Path $PolicyPath
            exceptions       = Read-PdsSecurityPolicyDocument -Path $ExceptionsPath
            today            = (ConvertTo-Json -InputObject $Date -Compress)
        }
        $members = @($documents.GetEnumerator() | ForEach-Object { '"{0}":{1}' -f $_.Key, $_.Value })
        $payload = '{' + ($members -join ',') + '}'
        Assert-PdsSecurityDirectoryCurrent -Directory $directory
        $nativeArguments = @('-ae', '-L', $directory.Path, '-f', (Join-Path $directory.Path 'resolve-policy.jq'))
        $result = Invoke-PdsSecurityPinnedJq -Path $JqExecutable -Arguments $nativeArguments -InputJson $payload
        if ($result.ExitCode -in @(4, 5)) {
            throw [ArgumentException]::new('The security policy or exceptions are invalid or incompatible.')
        }
        if ($result.ExitCode -ne 0) { throw 'The verified policy resolver could not complete.' }
        ($result.Output -join "`n") | ConvertFrom-Json -ErrorAction Stop
    }
    finally {
        foreach ($filter in $filters) { $filter.Dispose() }
        Close-PdsSecurityDirectory -Directory $directory
    }
}
