function Get-PdsSecurityWindowsPdsProvider {
    [CmdletBinding()]
    param (
        [Parameter(Mandatory)][psobject]$Directory,
        [Parameter(Mandatory)][ValidateSet('workstation', 'server')][string]$Role,
        [ValidateRange(1, 900)][int]$InactivityLimit = 900
    )
    $catalogue = Read-PdsSecurityPolicyDocument -Path (Join-Path (Get-PdsSecurityDataDirectory) 'controls.json') -WithDigest
    $source = $catalogue.Content | ConvertFrom-Json -ErrorAction Stop
    if ($source.schema_version -ne 1) { throw 'Unsupported PDS control catalogue.' }
    $evidence = Get-PdsSecurityWindowsControlEvidence -InactivityLimit $InactivityLimit
    $evidence.native.management = Get-PdsSecurityWindowsManagementEvidence
    try { $evidence.native.firewall_policy = @(Get-PdsSecurityFirewallLocalEvidence) }
    catch { $evidence.native.firewall_policy = [pscustomobject]@{ error = $_.Exception.GetType().Name } }
    Write-PdsSecurityArtifact -Directory $Directory -Name 'observations.json' -Content ([Text.Encoding]::UTF8.GetBytes(($evidence.native | ConvertTo-Json -Depth 20 -Compress)))
    $expected = @($source.controls | Where-Object platform -EQ 'windows' | Select-Object -ExpandProperty id)
    $checks = @($evidence.checks)
    if ((($checks.id | Sort-Object -CaseSensitive) -join ',') -cne (($expected | Sort-Object -CaseSensitive) -join ',')) {
        throw 'PDS native assessment does not cover its exact Windows catalogue.'
    }
    foreach ($check in $checks) { $check.evidence = 'native/pds/observations.json' }
    $known = @($checks | Where-Object assessment -In @('pass', 'fail', 'not_applicable'))
    $coverage = if ($known.Count -eq $checks.Count) { 'complete' } elseif ($known.Count -gt 0) { 'partial' } else { 'unavailable' }
    $outcome = if ($coverage -ne 'complete') { 'incomplete' } elseif (@($known | Where-Object assessment -EQ 'fail').Count -gt 0) { 'unsatisfied' } else { 'satisfied' }
    [pscustomobject]@{
        id             = 'pds'
        version        = [string]$source.schema_version
        source_version = [string]$source.schema_version
        profile        = $Role
        content_digest = $catalogue.Sha256
        outcome        = $outcome
        coverage       = $coverage
        checks         = $checks
    }
}

function Get-PdsSecurityHardeningKittyProvider {
    [CmdletBinding()]
    param (
        [Parameter(Mandatory)][psobject]$Source,
        [Parameter(Mandatory)][psobject]$Lists,
        [Parameter(Mandatory)][psobject]$Candidate,
        [Parameter(Mandatory)][psobject]$Directory,
        [Parameter(Mandatory)][psobject]$ExecutionDirectory
    )
    $content = $Candidate.native_content
    $machineList = @($content.lists | Where-Object scope -CEQ 'machine')
    if ($machineList.Count -ne 1) { throw 'The verified Windows machine baseline is ambiguous.' }
    $result = Invoke-PdsSecurityHardeningKittyAudit -Source $Source -Lists $Lists -List $machineList[0] -OutputDirectory $Directory -ExecutionDirectory $ExecutionDirectory
    if ($result.source_sha256 -cne $machineList[0].sha256) { throw 'Native result does not match the selected source list.' }
    $bytes = [Collections.Generic.List[byte]]::new()
    $checks = [Collections.Generic.List[object]]::new()
    $scopeRecords = [Collections.Generic.List[object]]::new()
    foreach ($list in $content.lists) {
        $inventory = @(Get-PdsSecurityHardeningKittyInventory -List $list -Directory $Lists)
        for ($offset = 0; $offset -lt $list.sha256.Length; $offset += 2) { $bytes.Add([Convert]::ToByte($list.sha256.Substring($offset, 2), 16)) }
        if ($list.scope -ceq 'machine') {
            if (($result.checks.id -join ',') -cne ($inventory.id -join ',')) { throw 'Native audit rule inventory differs from the verified source list.' }
            foreach ($check in $result.checks) {
                $checks.Add([pscustomobject]@{ id = $check.id; assessment = $check.assessment; remediation = $check.remediation; expected = $null; observed = $null;
                        evidence = 'native/hardeningkitty/normalized.json'
                    })
            }
            $scopeRecords.Add([pscustomobject]@{ scope = 'machine'; source_sha256 = $list.sha256; coverage = $result.coverage })
        }
        else {
            # A machine-scoped scan cannot establish settings in a selected
            # user's registry. Keep all verified user source rule identities.
            foreach ($rule in $inventory) {
                $checks.Add([pscustomobject]@{ id = $rule.id; assessment = 'not_checked'; remediation = 'manual'; expected = $null; observed = $null;
                        evidence = 'native/hardeningkitty/scope.json'
                    })
            }
            $scopeRecords.Add([pscustomobject]@{ scope = 'user'; source_sha256 = $list.sha256; coverage = 'unavailable' })
        }
    }
    $digest = Get-PdsSecurityByteDigest -Content ($bytes.ToArray())
    if ($digest -cne $content.sha256) { throw 'The complete verified finding list identity differs from the native profile.' }
    Write-PdsSecurityArtifact -Directory $Directory -Name 'scope.json' -Content ([Text.Encoding]::UTF8.GetBytes((ConvertTo-Json -InputObject @($scopeRecords.ToArray()) -Depth 10 -Compress)))
    $coverage = if ($content.lists.Count -gt 1 -and $result.coverage -eq 'complete') { 'partial' } else { $result.coverage }
    [pscustomobject]@{
        id             = 'hardeningkitty'
        version        = $content.source_release -replace '^v\.?', ''
        source_version = $content.source_release
        profile        = $Candidate.profile
        content_digest = $digest
        outcome        = if ($coverage -eq 'complete') { $result.outcome } else { 'incomplete' }
        coverage       = $coverage
        checks         = @($checks.ToArray())
    }
}
