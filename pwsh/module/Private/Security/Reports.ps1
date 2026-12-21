function Get-PdsSecurityByteDigest {
    param ([Parameter(Mandatory)][AllowEmptyCollection()][byte[]]$Content)
    $algorithm = [Security.Cryptography.SHA256]::Create()
    try { ([BitConverter]::ToString($algorithm.ComputeHash($Content))).Replace('-', '').ToLowerInvariant() }
    finally { $algorithm.Dispose() }
}

function Invoke-PdsSecurityReportContract {
    [CmdletBinding()]
    param (
        [Parameter(Mandatory)][ValidateSet('compare-assessments.jq', 'assessment-policy.jq')][string]$Filter,
        [Parameter(Mandatory)][string]$JqExecutable,
        [Parameter(Mandatory)][string]$InputJson
    )
    $directory = Open-PdsSecurityDirectory -Path (Get-PdsSecurityDataDirectory)
    $handles = [Collections.Generic.List[Microsoft.Win32.SafeHandles.SafeFileHandle]]::new()
    try {
        foreach ($name in @('support.jq', 'assessment-common.jq', $Filter)) {
            $path = Join-Path $directory.Path $name
            $handles.Add([Pds.Security.NativePath]::OpenInput($path, $false))
            Assert-PdsSecurityTrustedAcl -Path $path
        }
        Assert-PdsSecurityDirectoryCurrent -Directory $directory
        $result = Invoke-PdsSecurityPinnedJq -Path $JqExecutable -Arguments @('-ae', '-L', $directory.Path, '-f', (Join-Path $directory.Path $Filter)) -InputJson $InputJson
        if ($result.ExitCode -ne 0) { throw 'PDS assessment validation or comparison failed.' }
        ($result.Output -join "`n") | ConvertFrom-Json -ErrorAction Stop
    }
    finally {
        foreach ($handle in $handles) { $handle.Dispose() }
        Close-PdsSecurityDirectory -Directory $directory
    }
}

function Get-PdsSecurityReportArtifactInventory {
    [CmdletBinding()]
    param ([Parameter(Mandatory)][psobject]$RunDirectory)
    if (-not $RunDirectory.Private) { throw 'Private assessment evidence storage is required.' }
    $pending = [Collections.Generic.Stack[object]]::new()
    $pending.Push([pscustomobject]@{ name = 'native'; path = Join-Path $RunDirectory.Path 'native'; depth = 1 })
    $inventory = [Collections.Generic.SortedDictionary[string, string]]::new([StringComparer]::Ordinal)
    $entries = 0
    while ($pending.Count -gt 0) {
        Assert-PdsSecurityDirectoryCurrent -Directory $RunDirectory
        $next = $pending.Pop()
        $directory = Open-PdsSecurityDirectory -Path $next.path -Private
        try {
            foreach ($item in Get-ChildItem -LiteralPath $directory.Path -Force -ErrorAction Stop) {
                Assert-PdsSecurityArtifactName -Name $item.Name
                $entries++
                if ($entries -gt 8192 -or $next.depth -ge 24) { throw 'Private assessment evidence inventory exceeds its limit.' }
                if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Reparse points are not assessment artifacts.' }
                $relative = "$($next.name)/$($item.Name)"
                if ($item.PSIsContainer) {
                    $pending.Push([pscustomobject]@{ name = $relative; path = $item.FullName; depth = $next.depth + 1 })
                }
                else {
                    $raw = Read-PdsSecurityArtifact -Directory $directory -Name $item.Name -MaxBytes 256MB
                    $inventory.Add($relative, (Get-PdsSecurityByteDigest -Content $raw))
                }
            }
            Assert-PdsSecurityDirectoryCurrent -Directory $directory
        }
        finally { Close-PdsSecurityDirectory -Directory $directory }
    }
    Assert-PdsSecurityDirectoryCurrent -Directory $RunDirectory
    foreach ($entry in $inventory.GetEnumerator()) {
        [pscustomobject]@{ path = $entry.Key; sha256 = $entry.Value }
    }
}

function Write-PdsSecurityAssessmentReport {
    [CmdletBinding()]
    param (
        [Parameter(Mandatory)][psobject]$RunDirectory,
        [Parameter(Mandatory)][psobject]$Report,
        [Parameter(Mandatory)][string]$JqExecutable
    )
    if (-not $RunDirectory.Private -or $Report.run_id -cne [IO.Path]::GetFileName($RunDirectory.Path) -or $Report.PSObject.Properties['artifacts']) {
        throw 'Assessment report identity and evidence inventory must bind the private run.'
    }
    $inventory = @(Get-PdsSecurityReportArtifactInventory -RunDirectory $RunDirectory)
    $document = [ordered]@{}
    foreach ($property in $Report.PSObject.Properties) { $document[$property.Name] = $property.Value }
    $document.artifacts = $inventory
    $json = ConvertTo-Json -InputObject $document -Depth 100 -Compress
    $validated = Invoke-PdsSecurityReportContract -Filter 'compare-assessments.jq' -JqExecutable $JqExecutable -InputJson ('{"validate":' + $json + '}')
    if ($validated -ne $true) { throw 'Malformed PDS assessment report.' }
    $raw = [Text.Encoding]::UTF8.GetBytes($json)
    if ($raw.Length -gt 64MB) { throw 'Assessment report exceeds its size limit.' }
    $manifest = [ordered]@{
        schema_version = 1
        report         = [ordered]@{ path = 'assessment.json'; sha256 = Get-PdsSecurityByteDigest -Content $raw }
        artifacts      = $inventory
    }
    Write-PdsSecurityArtifact -Directory $RunDirectory -Name 'assessment.json' -Content $raw
    $current = @(Get-PdsSecurityReportArtifactInventory -RunDirectory $RunDirectory)
    if ((ConvertTo-Json -InputObject $current -Depth 10 -Compress) -cne (ConvertTo-Json -InputObject $inventory -Depth 10 -Compress)) {
        throw 'Native evidence changed before report sealing.'
    }
    Write-PdsSecurityArtifact -Directory $RunDirectory -Name 'integrity.json' -Content ([Text.Encoding]::UTF8.GetBytes((ConvertTo-Json -InputObject $manifest -Depth 10 -Compress)))
    Join-Path $RunDirectory.Path 'assessment.json'
}

function Read-PdsSecurityAssessmentReport {
    [CmdletBinding()]
    param (
        [Parameter(Mandatory)][string]$Path,
        [Parameter(Mandatory)][string]$JqExecutable
    )
    if (-not [IO.Path]::IsPathRooted($Path) -or [IO.Path]::GetFileName($Path) -cne 'assessment.json') {
        throw 'Expected the canonical completed assessment path.'
    }
    $directory = Open-PdsSecurityDirectory -Path ([IO.Path]::GetDirectoryName($Path)) -Private
    try {
        $manifestRaw = Read-PdsSecurityArtifact -Directory $directory -Name 'integrity.json' -MaxBytes 64MB
        $raw = Read-PdsSecurityArtifact -Directory $directory -Name 'assessment.json' -MaxBytes 64MB
        $manifest = [Text.Encoding]::UTF8.GetString($manifestRaw) | ConvertFrom-Json -ErrorAction Stop
        $json = [Text.Encoding]::UTF8.GetString($raw)
        $report = $json | ConvertFrom-Json -ErrorAction Stop
        if (@($manifest.PSObject.Properties).Count -ne 3 -or @($manifest.report.PSObject.Properties).Count -ne 2 -or
            $manifest.schema_version -ne 1 -or $manifest.report.path -cne 'assessment.json' -or
            $manifest.report.sha256 -cne (Get-PdsSecurityByteDigest -Content $raw) -or
            $report.run_id -cne [IO.Path]::GetFileName($directory.Path)) {
            throw 'The assessment report digest or identity does not match its completed manifest.'
        }
        $validated = Invoke-PdsSecurityReportContract -Filter 'compare-assessments.jq' -JqExecutable $JqExecutable -InputJson ('{"validate":' + $json + '}')
        if ($validated -ne $true) { throw 'Malformed PDS assessment report.' }
        $inventory = @(Get-PdsSecurityReportArtifactInventory -RunDirectory $directory)
        $expected = ConvertTo-Json -InputObject @($manifest.artifacts) -Depth 10 -Compress
        if ((ConvertTo-Json -InputObject @($report.artifacts) -Depth 10 -Compress) -cne $expected -or
            (ConvertTo-Json -InputObject $inventory -Depth 10 -Compress) -cne $expected) {
            throw 'Assessment evidence differs from its completed inventory.'
        }
        if ((Get-PdsSecurityByteDigest -Content (Read-PdsSecurityArtifact -Directory $directory -Name 'integrity.json' -MaxBytes 64MB)) -cne (Get-PdsSecurityByteDigest -Content $manifestRaw) -or
            (Get-PdsSecurityByteDigest -Content (Read-PdsSecurityArtifact -Directory $directory -Name 'assessment.json' -MaxBytes 64MB)) -cne (Get-PdsSecurityByteDigest -Content $raw)) {
            throw 'Completed assessment changed during verification.'
        }
        [pscustomobject]@{ Content = $json; Report = $report }
    }
    finally { Close-PdsSecurityDirectory -Directory $directory }
}

function Compare-PdsSecurityAssessmentReportInternal {
    [CmdletBinding()]
    param (
        [Parameter(Mandatory)][string]$Before,
        [Parameter(Mandatory)][string]$After,
        [Parameter(Mandatory)][string]$JqExecutable
    )
    $first = Read-PdsSecurityAssessmentReport -Path $Before -JqExecutable $JqExecutable
    $second = Read-PdsSecurityAssessmentReport -Path $After -JqExecutable $JqExecutable
    Invoke-PdsSecurityReportContract -Filter 'compare-assessments.jq' -JqExecutable $JqExecutable -InputJson ('{"before":' + $first.Content + ',"after":' + $second.Content + '}')
}

function Complete-PdsSecurityAssessmentReport {
    [CmdletBinding()]
    param (
        [Parameter(Mandatory)][psobject]$RunDirectory,
        [Parameter(Mandatory)][psobject]$Resolved,
        [Parameter(Mandatory)][psobject]$HostIdentity,
        [Parameter(Mandatory)][psobject]$Scope,
        [Parameter(Mandatory)][psobject[]]$Providers,
        [Parameter(Mandatory)][string]$JqExecutable,
        [Parameter(Mandatory)][string]$Revision,
        [Parameter(Mandatory)][string]$StartedAt,
        [Parameter(Mandatory)][string]$FinishedAt
    )
    $policy = $Resolved.policy
    $target = @($policy.target.PSObject.Properties)
    $identity = @($HostIdentity.PSObject.Properties | Where-Object Name -CNE 'id')
    if ($target.Count -ne $identity.Count) { throw 'Resolved policy target differs from the assessed host.' }
    foreach ($property in $target) {
        if (-not $HostIdentity.PSObject.Properties[$property.Name] -or $HostIdentity.($property.Name) -cne $property.Value) {
            throw 'Resolved policy target differs from the assessed host.'
        }
    }
    $payload = ConvertTo-Json -InputObject ([ordered]@{ resolved = $Resolved; providers = $Providers }) -Depth 100 -Compress
    $normalized = Invoke-PdsSecurityReportContract -Filter 'assessment-policy.jq' -JqExecutable $JqExecutable -InputJson $payload
    $policyJson = ConvertTo-Json -InputObject $policy -Depth 100 -Compress
    $canonical = Invoke-PdsSecurityPinnedJq -Path $JqExecutable -Arguments @('-cS', '.') -InputJson $policyJson
    if ($canonical.ExitCode -ne 0) { throw 'The verified policy identity cannot be serialized.' }
    $digest = Get-PdsSecurityByteDigest -Content ([Text.Encoding]::UTF8.GetBytes(($canonical.Output -join "`n")))
    $report = [pscustomobject]@{
        schema_version = 1
        run_id         = [IO.Path]::GetFileName($RunDirectory.Path)
        started_at     = $StartedAt
        finished_at    = $FinishedAt
        pds_revision   = $Revision
        host           = $HostIdentity
        scope          = $Scope
        policy         = [pscustomobject]@{ id = $policy.id; revision = $policy.revision; digest = $digest }
        providers      = @($normalized.providers)
        checks         = @($normalized.checks)
        policy_outcome = $normalized.policy_outcome
    }
    Write-PdsSecurityAssessmentReport -RunDirectory $RunDirectory -Report $report -JqExecutable $JqExecutable
}
