function Get-PdsSecurityProcessCreationSnapshot {
    # The native effective read alone cannot establish an individual policy owner.
    $management = Get-PdsSecurityWindowsManagementEvidence
    [pscustomobject]@{
        present  = $true
        value    = Get-PdsSecurityProcessCreationAuditMask
        metadata = [pscustomobject]@{ ownership = 'unknown'; policy_binding = $null; management = $management }
    }
}

function New-PdsSecurityProcessCreationAdapter {
    [Diagnostics.CodeAnalysis.SuppressMessageAttribute('PSUseShouldProcessForStateChangingFunctions', '', Justification = 'Constructs an in-memory typed action adapter; the approved transaction invokes its mutation callback.')]
    [Diagnostics.CodeAnalysis.SuppressMessageAttribute('PSReviewUnusedParameter', '', Justification = 'The coordinator consumes the fixed callback signatures and captures the supplied native dependencies in closures.')]
    param (
        [scriptblock]$ReadSnapshot = { Get-PdsSecurityProcessCreationSnapshot },
        [scriptblock]$EnableSuccess = { param ($original) [Pds.Security.NativeAuditPolicy]::EnableProcessCreationSuccess([uint32]$original) },
        [scriptblock]$RestoreSuccess = { param ($applied, $original) [Pds.Security.NativeAuditPolicy]::RestoreProcessCreationSuccess([uint32]$applied, [uint32]$original) }
    )

    $desired = { param ($original) if ($original -eq 4) { 1 } else { $original -bor 1 } }
    [pscustomobject]@{
        Read                 = { param ($action) & $ReadSnapshot }.GetNewClosure()
        Validate             = {
            param ($action)
            if ($action.id -cne 'windows.process-creation-audit' -or $action.controls.Count -ne 1 -or $action.controls[0] -cne $action.id -or
                $action.resource -cne 'windows:audit:process-creation-success' -or $action.desired -isnot [bool] -or -not $action.desired -or
                -not $action.before.present -or ($action.before.value -isnot [int] -and $action.before.value -isnot [long] -and $action.before.value -isnot [uint32]) -or
                $action.before.value -notin @(1, 2, 3, 4)) {
                throw 'Invalid or nonrestorable process creation audit action.'
            }
            if ($action.before.metadata.ownership -cne 'local' -or $action.before.metadata.policy_binding -cnotmatch '^[a-f0-9]{64}$') {
                throw 'Native local policy ownership for process creation audit is unproven.'
            }
        }.GetNewClosure()
        Satisfied            = {
            param ($action, $snapshot)
            $snapshot.present -and $snapshot.value -eq (& $desired $action.before.value) -and
            (ConvertTo-Json -InputObject $snapshot.metadata -Depth 20 -Compress) -ceq (ConvertTo-Json -InputObject $action.before.metadata -Depth 20 -Compress)
        }.GetNewClosure()
        Apply                = { param ($action, $transactionId) & $EnableSuccess $action.before.value }.GetNewClosure()
        # The effective audit mask alone cannot prove ownership of an interrupted write.
        RecognizeInterrupted = { $false }
        Restore              = { param ($action, $transactionId, $before, $expected) & $RestoreSuccess $expected.value $before.value }.GetNewClosure()
    }
}

function Get-PdsSecurityProcessCreationPlanAction {
    param ([Parameter(Mandatory)][psobject]$Adapter, [AllowNull()][string]$PreviousOwner)
    if (-not $PreviousOwner) { $PreviousOwner = $null }
    $id = 'windows.process-creation-audit'
    $action = [pscustomobject]@{
        id             = $id
        controls       = @($id)
        resource       = 'windows:audit:process-creation-success'
        before         = & ($Adapter.Read) $null
        desired        = $true
        previous_owner = $PreviousOwner
        privilege      = 'elevated'
        side_effects   = @('Enable successful Process Creation audit events while preserving the previous failure-audit setting')
        recovery       = 'Restore the exact recorded audit options for this subcategory'
        verification   = 'Independent native process creation audit mask readback'
    }
    & ($Adapter.Validate) $action | Out-Null
    $action
}
