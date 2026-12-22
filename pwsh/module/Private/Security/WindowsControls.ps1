function Get-PdsSecurityInactivityRegistryValue {
    param ([Parameter(Mandatory)][Microsoft.Win32.RegistryKey]$Key)
    if ('InactivityTimeoutSecs' -notin $Key.GetValueNames()) {
        return [pscustomobject]@{ present = $false; value = $null; kind = $null }
    }
    [pscustomobject]@{
        present = $true
        value   = $Key.GetValue('InactivityTimeoutSecs', $null, [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
        kind    = $Key.GetValueKind('InactivityTimeoutSecs').ToString()
    }
}

function Get-PdsSecurityInactivityState {
    [CmdletBinding()]
    param ()

    $baseKey = [Microsoft.Win32.RegistryKey]::OpenBaseKey([Microsoft.Win32.RegistryHive]::LocalMachine, [Microsoft.Win32.RegistryView]::Registry64)
    try {
        $key = $baseKey.OpenSubKey('SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System', $false)
        if (-not $key) { return [pscustomobject]@{ present = $false; value = $null; kind = $null } }
        try { Get-PdsSecurityInactivityRegistryValue -Key $key }
        finally { $key.Dispose() }
    }
    finally { $baseKey.Dispose() }
}

function Get-PdsSecurityFirewallProfileState {
    [CmdletBinding()]
    param ()

    $profiles = @(NetSecurity\Get-NetFirewallProfile -PolicyStore ActiveStore -ErrorAction Stop)
    if ($profiles.Count -ne 3 -or @(($profiles.Name | Sort-Object -Unique)).Count -ne 3 -or
        @($profiles | Where-Object { $_.Name -notin @('Domain', 'Private', 'Public') }).Count) {
        throw 'The effective firewall profile inventory is ambiguous.'
    }
    foreach ($firewallProfile in $profiles) {
        if ([string]$firewallProfile.Enabled -notin @('True', 'False')) {
            throw 'The effective firewall profile enabled state is ambiguous.'
        }
        [pscustomobject]@{ name = [string]$firewallProfile.Name; enabled = ([string]$firewallProfile.Enabled -eq 'True') }
    }
}

function Get-PdsSecurityProcessCreationAuditMask {
    [CmdletBinding()]
    param ()

    if (-not ('Pds.Security.NativeAuditPolicy' -as [type])) {
        Add-Type -Path (Join-Path $PSScriptRoot 'NativeAuditPolicy.cs') -ErrorAction Stop
    }
    [Pds.Security.NativeAuditPolicy]::ReadProcessCreationFlags()
}

function Get-PdsSecurityWindowsControlEvidence {
    [CmdletBinding()]
    param ([ValidateRange(1, 900)][int]$InactivityLimit = 900)

    $checks = [Collections.Generic.List[object]]::new()
    $native = [ordered]@{}
    try {
        $state = Get-PdsSecurityInactivityState
        if ($state.present -and ($state.kind -ne 'DWord' -or $state.value -isnot [int] -or $state.value -lt 0)) {
            throw 'Invalid inactivity limit registry value type or data.'
        }
        $native.inactivity = $state
        $assessment = if ($state.present -and $state.value -gt 0 -and $state.value -le $InactivityLimit) { 'pass' } else { 'fail' }
        $observed = $state.value
    }
    catch {
        $native.inactivity = [pscustomobject]@{ error = $_.Exception.GetType().Name }
        $assessment, $observed = 'error', $null
    }
    $checks.Add([pscustomobject]@{ id = 'windows.logon-inactivity'; assessment = $assessment; remediation = 'manual';
            expected = $InactivityLimit; observed = $observed; evidence = $null
        })

    try {
        $profiles = @(Get-PdsSecurityFirewallProfileState)
        $native.firewall = $profiles
        $observed = @($profiles | Where-Object { -not $_.enabled }).Count -eq 0
        $assessment = if ($observed) { 'pass' } else { 'fail' }
    }
    catch {
        $native.firewall = [pscustomobject]@{ error = $_.Exception.GetType().Name }
        $assessment, $observed = 'error', $null
    }
    $checks.Add([pscustomobject]@{ id = 'windows.firewall-enabled'; assessment = $assessment; remediation = 'manual';
            expected = $true; observed = $observed; evidence = $null
        })

    try {
        $flags = Get-PdsSecurityProcessCreationAuditMask
        if ($flags -notin @(0, 1, 2, 3, 4)) { throw 'Unexpected system audit policy flags.' }
        $native.process_creation = [pscustomobject]@{ flags = $flags; success = (($flags -band 1) -ne 0); failure = (($flags -band 2) -ne 0) }
        $observed = $native.process_creation.success
        $assessment = if ($observed) { 'pass' } else { 'fail' }
    }
    catch {
        $native.process_creation = [pscustomobject]@{ error = $_.Exception.GetType().Name }
        $assessment, $observed = 'error', $null
    }
    $checks.Add([pscustomobject]@{ id = 'windows.process-creation-audit'; assessment = $assessment; remediation = 'manual';
            expected = $true; observed = $observed; evidence = $null
        })

    [pscustomobject]@{ native = $native; checks = @($checks.ToArray()) }
}
