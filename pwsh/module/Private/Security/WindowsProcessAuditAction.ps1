function Get-PdsSecurityProcessCreationSnapshot {
    # The native effective read alone cannot establish an individual policy owner.
    $management = Get-PdsSecurityWindowsManagementEvidence
    [pscustomobject]@{
        present  = $true
        value    = Get-PdsSecurityProcessCreationAuditMask
        metadata = [pscustomobject]@{ ownership = 'unknown'; policy_binding = $null; management = $management }
    }
}

function Invoke-PdsSecurityProcessCreationAuditPol {
    [CmdletBinding(SupportsShouldProcess)]
    param ([ValidateRange(1, 3)][int]$Expected, [ValidateRange(1, 3)][int]$Target, [switch]$PreserveFailure)
    # Leave ambiguous empty native representations (0 and 4) in manual review.
    if ((Get-PdsSecurityProcessCreationAuditMask) -ne $Expected) { throw 'The process creation audit options changed.' }
    if ($Expected -eq $Target) { return }
    if ($PreserveFailure -and ($Target -band 2) -ne ($Expected -band 2)) { throw 'The approved action cannot change failure auditing.' }
    if (-not $PSCmdlet.ShouldProcess('Process Creation audit policy', 'Apply the exact approved audit options')) { return }
    $auditpol = Join-Path ([Environment]::GetFolderPath('System')) 'auditpol.exe'
    Assert-PdsSecurityTrustedAcl -Path $auditpol -AdministratorOnly
    if ((Get-Item -LiteralPath $auditpol -ErrorAction Stop).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'The native audit policy tool is a reparse point.' }
    $success = if ($Target -band 1) { 'enable' } else { 'disable' }
    $arguments = @('/set', '/subcategory:{0CCE922B-69AE-11D9-BED3-505054503030}', "/success:$success")
    if (-not $PreserveFailure) {
        $failure = if ($Target -band 2) { 'enable' } else { 'disable' }
        $arguments += "/failure:$failure"
    }
    & $auditpol @arguments | Out-Null
    $exitCode = $LASTEXITCODE
    $observed = Get-PdsSecurityProcessCreationAuditMask
    if ($exitCode -ne 0 -or $observed -ne $Target) { throw "The native process creation audit option change did not verify (exit $exitCode; expected $Target; observed $observed)." }
}

function Enable-PdsSecurityProcessCreationSuccess {
    [CmdletBinding(SupportsShouldProcess)]
    param ([ValidateRange(1, 3)][int]$Original)
    $expected = $Original -bor 1
    if ($PSCmdlet.ShouldProcess('Process Creation audit policy', 'Enable successful events and preserve failure auditing')) {
        Invoke-PdsSecurityProcessCreationAuditPol -Expected $Original -Target $expected -PreserveFailure -Confirm:$false
    }
}

function Restore-PdsSecurityProcessCreationSuccess {
    [CmdletBinding(SupportsShouldProcess)]
    param ([ValidateRange(1, 3)][int]$Applied, [ValidateRange(1, 3)][int]$Original)
    $desired = $Original -bor 1
    if ($Applied -ne $desired) { throw 'The recorded applied state is not the selected process creation hardening action.' }
    if ($PSCmdlet.ShouldProcess('Process Creation audit policy', 'Restore the recorded audit options for this subcategory')) {
        Invoke-PdsSecurityProcessCreationAuditPol -Expected $Applied -Target $Original -Confirm:$false
    }
}

function New-PdsSecurityProcessCreationAdapter {
    [Diagnostics.CodeAnalysis.SuppressMessageAttribute('PSUseShouldProcessForStateChangingFunctions', '', Justification = 'Constructs an in-memory typed action adapter; the approved transaction invokes its mutation callback.')]
    [Diagnostics.CodeAnalysis.SuppressMessageAttribute('PSReviewUnusedParameter', '', Justification = 'The coordinator consumes the fixed callback signatures and captures the supplied native dependencies in closures.')]
    param (
        [scriptblock]$ReadSnapshot = { Get-PdsSecurityProcessCreationSnapshot },
        [scriptblock]$EnableSuccess = { param ($original) Enable-PdsSecurityProcessCreationSuccess -Original $original -Confirm:$false },
        [scriptblock]$RestoreSuccess = { param ($applied, $original) Restore-PdsSecurityProcessCreationSuccess -Applied $applied -Original $original -Confirm:$false }
    )

    $desired = { param ($original) $original -bor 1 }
    [pscustomobject]@{
        Read                 = { param ($action) & $ReadSnapshot }.GetNewClosure()
        Validate             = {
            param ($action)
            if ($action.id -cne 'windows.process-creation-audit' -or $action.controls.Count -ne 1 -or $action.controls[0] -cne $action.id -or
                $action.resource -cne 'windows:audit:process-creation-success' -or $action.desired -isnot [bool] -or -not $action.desired -or
                -not $action.before.present -or ($action.before.value -isnot [int] -and $action.before.value -isnot [long] -and $action.before.value -isnot [uint32]) -or
                $action.before.value -notin @(1, 2, 3)) {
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
    $id = 'windows.process-creation-audit'
    $action = [pscustomobject]@{
        id             = $id
        controls       = @($id)
        resource       = 'windows:audit:process-creation-success'
        before         = & ($Adapter.Read) $null
        desired        = $true
        previous_owner = if ($PreviousOwner) { $PreviousOwner } else { $null }
        privilege      = 'elevated'
        side_effects   = @('Enable successful Process Creation audit events while preserving the previous failure-audit setting')
        recovery       = 'Restore the exact recorded audit options for this subcategory'
        verification   = 'Independent native process creation audit mask readback'
    }
    & ($Adapter.Validate) $action | Out-Null
    $action
}
