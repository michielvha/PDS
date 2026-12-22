function Get-PdsSecurityWindowsProfileTarget {
    param ([Parameter(Mandatory)][string]$ProfileId, [Parameter(Mandatory)][string]$HostId)
    foreach ($role in @('workstation', 'server')) {
        try { $identity = Get-PdsSecurityHostIdentity -Role $role -HostId $HostId }
        catch { continue }
        $profiles = @(Get-PdsSecurityProfilesInternal -HostIdentity $identity | Where-Object id -CEQ $ProfileId)
        if ($profiles.Count -eq 1) { return [pscustomobject]@{ HostIdentity = $identity; Profile = $profiles[0] } }
    }
    throw [NotSupportedException]::new('The built-in security profile does not match the local Windows target.')
}

function Get-PdsSecurityWindowsMaterializedPolicy {
    param ([psobject]$HostIdentity, [psobject]$ProfileCandidate, [psobject]$Tools, [string]$JqExecutable)
    if ($ProfileCandidate.role -cne $HostIdentity.role) { throw 'The verified profile role differs from the native host.' }
    $rules = [Collections.Generic.List[object]]::new()
    $providers = [Collections.Generic.List[object]]::new()
    foreach ($candidate in $ProfileCandidate.providers) {
        if ($candidate.id -ceq 'pds') {
            $catalogue = Read-PdsSecurityPolicyDocument -Path (Join-Path (Get-PdsSecurityDataDirectory) 'controls.json') -WithDigest
            $native = $catalogue.Content | ConvertFrom-Json -ErrorAction Stop
            $providers.Add([pscustomobject]@{ id = 'pds'; profile = $HostIdentity.role; version = [string]$native.schema_version; digest = $catalogue.Sha256 })
            foreach ($control in @($native.controls | Where-Object platform -CEQ 'windows')) {
                $rules.Add([pscustomobject]@{ provider = 'pds'; id = $control.id; selected = $true; required = $true; expected = $control.expected })
            }
        }
        elseif ($candidate.id -ceq 'hardeningkitty') {
            $content = $candidate.native_content
            $source = Open-PdsSecurityDirectory -Path (Join-Path $Tools.Path 'hardeningkitty') -Private -AdministratorOnly:$Tools.AdministratorOnly
            $lists = $null
            try {
                $lists = Open-PdsSecurityDirectory -Path (Join-Path $source.Path 'lists') -Private -AdministratorOnly:$Tools.AdministratorOnly
                $null = Get-PdsSecuritySignedFileIdentity -Id hardeningkitty -SourcePath 'HardeningKitty.psm1' -Directory $source
                foreach ($path in @('lists/hardeningkitty_lists_manifest.psd1', 'lists/hardeningkitty_lists_manifest.psd1.p7s')) {
                    $pin = Get-PdsSecurityRepositoryFilePin -Id hardeningkitty -SourcePath $path
                    Assert-PdsSecurityReleaseContent -Pin $pin -Content (Read-PdsSecurityArtifact -Directory $lists -Name $pin.filename -MaxBytes 16MB)
                }
                $bytes = [Collections.Generic.List[byte]]::new()
                foreach ($list in $content.lists) {
                    foreach ($rule in @(Get-PdsSecurityHardeningKittyInventory -List $list -Directory $lists)) {
                        $rules.Add([pscustomobject]@{ provider = 'hardeningkitty'; id = $rule.id; selected = $true; required = $true; expected = $null })
                    }
                    for ($offset = 0; $offset -lt $list.sha256.Length; $offset += 2) { $bytes.Add([Convert]::ToByte($list.sha256.Substring($offset, 2), 16)) }
                }
                if ((Get-PdsSecurityByteDigest -Content $bytes.ToArray()) -cne $content.sha256) { throw 'The complete HardeningKitty reference list content changed.' }
                $providers.Add([pscustomobject]@{ id = 'hardeningkitty'; profile = $candidate.profile; version = $content.source_release; digest = $content.sha256 })
            }
            finally {
                if ($lists) { Close-PdsSecurityDirectory -Directory $lists }
                Close-PdsSecurityDirectory -Directory $source
            }
        }
        elseif ($candidate.id -ceq 'microsoft-sct') {
            $pin = Get-PdsSecurityMicrosoftBaselinePin -Id $candidate.native_content.source_id
            if ($pin.policy_sha256 -cne $candidate.native_content.sha256 -or $pin.release -cne $candidate.native_content.source_release) {
                throw 'The Microsoft reference baseline differs from the selected profile.'
            }
            $source = Open-PdsSecurityDirectory -Path (Join-Path $Tools.Path 'microsoft-sct') -Private -AdministratorOnly:$Tools.AdministratorOnly
            try {
                $reference = Get-PdsSecurityMicrosoftBaselineInventory -Pin $pin -Directory $source
                $selected = @(Get-PdsSecurityMicrosoftBaselinePolicyName -Pin $pin -Role $HostIdentity.role)
                foreach ($rule in $reference.rules) {
                    $included = $rule.policy -cin $selected
                    $rules.Add([pscustomobject]@{ provider = 'microsoft-sct'; id = $rule.id; selected = $included; required = $included; expected = $null })
                }
                $providers.Add([pscustomobject]@{ id = 'microsoft-sct'; profile = $candidate.profile; version = $pin.release; digest = $pin.policy_sha256 })
            }
            finally { Close-PdsSecurityDirectory -Directory $source }
        }
        else { throw [NotSupportedException]::new('The built-in provider lacks its verified local inventory adapter.') }
    }
    $target = [ordered]@{}
    foreach ($property in @($HostIdentity.PSObject.Properties | Where-Object Name -CNE 'id')) { $target[$property.Name] = $property.Value }
    $policy = [ordered]@{ schema_version = 1; id = $ProfileCandidate.id; target = $target; providers = $providers.ToArray(); rules = $rules.ToArray() }
    $canonical = Invoke-PdsSecurityPinnedJq -Path $JqExecutable -Arguments @('-cS', '.') -InputJson ($policy | ConvertTo-Json -Depth 100 -Compress)
    if ($canonical.ExitCode -ne 0) { throw 'The exact built-in Windows policy identity cannot be serialized.' }
    $policy.revision = 'sha256-' + (Get-PdsSecurityByteDigest -Content ([Text.Encoding]::UTF8.GetBytes(($canonical.Output -join "`n"))))
    [pscustomobject]$policy
}

function Get-PdsSecurityWindowsMaterializedPolicyPath {
    [CmdletBinding(SupportsShouldProcess)]
    param ([psobject]$HostIdentity, [psobject]$ProfileCandidate, [psobject]$Tools, [string]$JqExecutable, [switch]$Provision)
    $policy = Get-PdsSecurityWindowsMaterializedPolicy -HostIdentity $HostIdentity -ProfileCandidate $ProfileCandidate -Tools $Tools -JqExecutable $JqExecutable
    $raw = [Text.Encoding]::UTF8.GetBytes(($policy | ConvertTo-Json -Depth 100 -Compress))
    $name = "$($ProfileCandidate.id)-$(Get-PdsSecurityByteDigest -Content $raw).json"
    Assert-PdsSecurityArtifactName -Name $name
    $directory = if ($Provision) { Get-PdsSecurityPrivateChildDirectory -Directory $Tools -Name 'profiles' -Confirm:$false }
    else { Open-PdsSecurityDirectory -Path (Join-Path $Tools.Path 'profiles') -Private -AdministratorOnly:$Tools.AdministratorOnly }
    try {
        if (Test-Path -LiteralPath (Join-Path $directory.Path $name)) {
            if ((Get-PdsSecurityByteDigest -Content (Read-PdsSecurityArtifact -Directory $directory -Name $name -MaxBytes 64MB)) -cne (Get-PdsSecurityByteDigest -Content $raw)) {
                throw 'The cached built-in Windows policy differs from its verified materialization.'
            }
        }
        elseif ($Provision) {
            if ($PSCmdlet.ShouldProcess($name, 'Register immutable built-in Windows policy')) {
                Write-PdsSecurityArtifact -Directory $directory -Name $name -Content $raw
            }
        }
        else { throw 'Explicit setup must provision the exact built-in Windows profile.' }
        Join-Path $directory.Path $name
    }
    finally { Close-PdsSecurityDirectory -Directory $directory }
}
