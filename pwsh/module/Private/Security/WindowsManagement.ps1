function Initialize-PdsSecurityNativeDevicePolicy {
    if (-not ('Pds.Security.NativeDevicePolicy' -as [type])) {
        Add-Type -Path (Join-Path $PSScriptRoot 'NativeDevicePolicy.cs') -ErrorAction Stop
    }
}

function Get-PdsSecurityDomainJoinState {
    Initialize-PdsSecurityNativeDevicePolicy
    switch ([Pds.Security.NativeDevicePolicy]::ReadDomainJoinStatus()) {
        0 { 'unknown' }
        1 { 'unjoined' }
        2 { 'workgroup' }
        3 { 'domain' }
    }
}

function Get-PdsSecurityMdmRegistrationState {
    Initialize-PdsSecurityNativeDevicePolicy
    [Pds.Security.NativeDevicePolicy]::ReadMdmRegistration()
}

function Get-PdsSecurityWindowsProductType {
    (Get-CimInstance -ClassName Win32_OperatingSystem -ErrorAction Stop).ProductType
}

function Get-PdsSecurityWindowsManagementEvidence {
    [CmdletBinding()]
    param ()
    $domain = 'unknown'
    $mdm = 'unknown'
    try { $domain = Get-PdsSecurityDomainJoinState }
    catch { Write-Verbose 'The native domain join status is unavailable.' }
    try {
        $productType = Get-PdsSecurityWindowsProductType
        if ($productType -eq 1) {
            $mdm = if (Get-PdsSecurityMdmRegistrationState) { 'registered' } else { 'not_registered' }
        }
        elseif ($productType -in @(2, 3)) {
            # The documented MDM registration API is supported on Windows
            # clients. Server policy ownership requires other native evidence.
            $mdm = 'unsupported_server'
        }
    }
    catch { Write-Verbose 'The native MDM registration status is unavailable.' }
    [pscustomobject]@{
        domain_join = $domain
        mdm         = $mdm
        # Domain or MDM membership alone cannot establish the owner of an
        # individual security setting, even if its effective value is known.
        ownership   = 'unknown'
    }
}

function Get-PdsSecurityFirewallLocalEvidence {
    [CmdletBinding()]
    param ()
    $active = @(Get-PdsSecurityFirewallProfileState)
    $local = @(NetSecurity\Get-NetFirewallProfile -PolicyStore PersistentStore -ErrorAction Stop)
    if ($local.Count -ne 3 -or @(($local.Name | Sort-Object -Unique)).Count -ne 3) {
        throw 'The local firewall profile inventory is ambiguous.'
    }
    foreach ($firewallProfile in $active) {
        $match = @($local | Where-Object Name -EQ $firewallProfile.name)
        if ($match.Count -ne 1 -or [string]$match[0].Enabled -notin @('True', 'False', 'NotConfigured')) {
            throw 'The local firewall policy value is ambiguous.'
        }
        $configured = if ([string]$match[0].Enabled -eq 'NotConfigured') { $null } else { [string]$match[0].Enabled -eq 'True' }
        [pscustomobject]@{
            name      = $firewallProfile.name
            effective = $firewallProfile.enabled
            local     = $configured
            divergent = $null -ne $configured -and $configured -ne $firewallProfile.enabled
            # Identical local and effective values can still be controlled by
            # a higher-precedence policy. Report divergence independently.
            ownership = 'unknown'
        }
    }
}
