function Get-PdsSecurityInactivitySnapshot {
    $base = [Microsoft.Win32.RegistryKey]::OpenBaseKey([Microsoft.Win32.RegistryHive]::LocalMachine, [Microsoft.Win32.RegistryView]::Registry64)
    try {
        $key = $base.OpenSubKey('SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System', $false)
        if (-not $key) {
            $value = [pscustomobject]@{ present = $false; kind = $null; value = $null }
        }
        else {
            try { $value = Get-PdsSecurityInactivityRegistryValue -Key $key }
            finally { $key.Dispose() }
        }
        [pscustomobject]@{
            present  = $value.present
            value    = $value.value
            metadata = [pscustomobject]@{ key_present = $null -ne $key; kind = $value.kind; ownership = 'unknown'; policy_binding = $null }
        }
    }
    finally { $base.Dispose() }
}

function Assert-PdsSecurityInactivityRegistryState {
    param ([Microsoft.Win32.RegistryKey]$Key, [psobject]$Recorded)
    $value = Get-PdsSecurityInactivityRegistryValue -Key $Key
    if ($value.present -ne $Recorded.present -or $value.kind -cne $Recorded.metadata.kind -or
        (ConvertTo-Json -InputObject $value.value -Compress) -cne (ConvertTo-Json -InputObject $Recorded.value -Compress)) {
        throw 'The native inactivity registry value changed.'
    }
}

function Set-PdsSecurityInactivityControl {
    [CmdletBinding(SupportsShouldProcess)]
    param ([Parameter(Mandatory)][psobject]$Before, [ValidateRange(1, 900)][int]$Limit)
    if (-not $Before.metadata.key_present -or ($Before.present -and ($Before.metadata.kind -cne 'DWord' -or $Before.value -lt 0))) {
        throw 'The native inactivity setting cannot be exactly restored.'
    }
    if (-not $PSCmdlet.ShouldProcess('Local inactivity timeout', 'Apply the approved maximum inactivity limit')) { return }
    $base = [Microsoft.Win32.RegistryKey]::OpenBaseKey([Microsoft.Win32.RegistryHive]::LocalMachine, [Microsoft.Win32.RegistryView]::Registry64)
    try {
        $key = $base.OpenSubKey('SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System', $true)
        if (-not $key) { throw 'The native inactivity registry key is absent.' }
        try {
            Assert-PdsSecurityInactivityRegistryState -Key $key -Recorded $Before
            if ($Before.present -and $Before.value -gt 0 -and $Before.value -le $Limit) { return }
            $key.SetValue('InactivityTimeoutSecs', $Limit, [Microsoft.Win32.RegistryValueKind]::DWord)
        }
        finally { $key.Dispose() }
    }
    finally { $base.Dispose() }
}

function Restore-PdsSecurityInactivityControl {
    [CmdletBinding(SupportsShouldProcess)]
    param ([Parameter(Mandatory)][psobject]$Before, [Parameter(Mandatory)][psobject]$Expected)
    if (-not $Before.metadata.key_present -or -not $Expected.present -or $Expected.metadata.kind -cne 'DWord' -or
        $Expected.value -lt 1 -or $Expected.value -gt 900 -or
        ($Before.present -and ($Before.metadata.kind -cne 'DWord' -or $Before.value -lt 0))) {
        throw 'The recorded inactivity restoration state is invalid.'
    }
    if (-not $PSCmdlet.ShouldProcess('Local inactivity timeout', 'Restore the exact recorded registry value or its absence')) { return }
    $base = [Microsoft.Win32.RegistryKey]::OpenBaseKey([Microsoft.Win32.RegistryHive]::LocalMachine, [Microsoft.Win32.RegistryView]::Registry64)
    try {
        $key = $base.OpenSubKey('SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System', $true)
        if (-not $key) { throw 'The native inactivity registry key is absent.' }
        try {
            Assert-PdsSecurityInactivityRegistryState -Key $key -Recorded $Expected
            if ($Before.present) { $key.SetValue('InactivityTimeoutSecs', [int]$Before.value, [Microsoft.Win32.RegistryValueKind]::DWord) }
            else { $key.DeleteValue('InactivityTimeoutSecs', $true) }
        }
        finally { $key.Dispose() }
    }
    finally { $base.Dispose() }
}

function New-PdsSecurityInactivityAdapter {
    [Diagnostics.CodeAnalysis.SuppressMessageAttribute('PSUseShouldProcessForStateChangingFunctions', '', Justification = 'Constructs an in-memory typed action adapter; the approved transaction invokes its mutation callback.')]
    [Diagnostics.CodeAnalysis.SuppressMessageAttribute('PSReviewUnusedParameter', '', Justification = 'The coordinator consumes the fixed callback signatures and captured native dependencies.')]
    param (
        [scriptblock]$ReadSnapshot = { Get-PdsSecurityInactivitySnapshot },
        [scriptblock]$SetLimit = { param ($before, $limit) Set-PdsSecurityInactivityControl -Before $before -Limit $limit -Confirm:$false },
        [scriptblock]$RestoreLimit = { param ($before, $expected) Restore-PdsSecurityInactivityControl -Before $before -Expected $expected -Confirm:$false }
    )
    [pscustomobject]@{
        Read                 = { & $ReadSnapshot }.GetNewClosure()
        Validate             = {
            param ($action)
            if ($action.id -cne 'windows.logon-inactivity' -or $action.controls.Count -ne 1 -or $action.controls[0] -cne $action.id -or
                $action.resource -cne 'windows:local-policy:logon-inactivity' -or ($action.desired -isnot [int] -and $action.desired -isnot [long]) -or
                $action.desired -lt 1 -or $action.desired -gt 900 -or -not $action.before.metadata.key_present -or
                ($action.before.present -and ($action.before.metadata.kind -cne 'DWord' -or ($action.before.value -isnot [int] -and $action.before.value -isnot [long]) -or $action.before.value -lt 0))) {
                throw 'Invalid or nonrestorable inactivity timeout action.'
            }
            if ($action.before.metadata.ownership -cne 'local' -or $action.before.metadata.policy_binding -cnotmatch '^[a-f0-9]{64}$') {
                throw 'Native local policy ownership for the inactivity timeout is unproven.'
            }
        }.GetNewClosure()
        Satisfied            = {
            param ($action, $snapshot)
            $expected = if ($action.before.present -and $action.before.value -gt 0 -and $action.before.value -le $action.desired) { $action.before.value } else { $action.desired }
            $snapshot.present -and $snapshot.metadata.kind -ceq 'DWord' -and $snapshot.value -eq $expected -and
            $snapshot.metadata.key_present -and $snapshot.metadata.ownership -ceq $action.before.metadata.ownership -and
            $snapshot.metadata.policy_binding -ceq $action.before.metadata.policy_binding
        }.GetNewClosure()
        Apply                = { param ($action, $transactionId) & $SetLimit $action.before $action.desired }.GetNewClosure()
        RecognizeInterrupted = { $false }
        Restore              = { param ($action, $transactionId, $before, $expected) & $RestoreLimit $before $expected }.GetNewClosure()
    }
}

function Get-PdsSecurityInactivityPlanAction {
    param ([Parameter(Mandatory)][psobject]$Adapter, [ValidateRange(1, 900)][int]$Limit, [AllowNull()][string]$PreviousOwner)
    if (-not $PreviousOwner) { $PreviousOwner = $null }
    $id = 'windows.logon-inactivity'
    $action = [pscustomobject]@{
        id             = $id
        controls       = @($id)
        resource       = 'windows:local-policy:logon-inactivity'
        before         = & ($Adapter.Read) $null
        desired        = $Limit
        previous_owner = $PreviousOwner
        privilege      = 'elevated'
        side_effects   = @('Apply the maximum local inactivity timeout while retaining an already stricter nonzero value')
        recovery       = 'Restore the exact prior DWORD inactivity value or remove the value if it was absent'
        verification   = 'Independent native registry read of the inactivity timeout and value type'
    }
    & ($Adapter.Validate) $action | Out-Null
    $action
}
