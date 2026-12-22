function Undo-PdsSecurityPlan {
    <#
    .SYNOPSIS
        Restore a locally recorded security transaction.
    #>
    [CmdletBinding(SupportsShouldProcess)]
    param ([Parameter(Mandatory)][string]$Transaction)
    $private = Join-Path $PSScriptRoot '../../Private/Security'
    foreach ($name in @('OperationResult', 'Profiles', 'Artifacts', 'Dependencies', 'Reports', 'WindowsStore', 'WindowsSctReference', 'WindowsOperations', 'Transactions', 'WindowsRemediation')) {
        . (Join-Path $private "$name.ps1")
    }
    if ($Transaction -cnotmatch '^[A-Za-z0-9][A-Za-z0-9_.:@-]{0,159}$') {
        return (ConvertTo-PdsSecurityOperationResult -Operation rollback -Status invalid -Message 'A valid local transaction identity is required.')
    }
    if (-not $IsWindows) { return (ConvertTo-PdsSecurityOperationResult -Operation rollback -Status unsupported -Message 'Windows security rollback requires Windows.') }
    try {
        if (-not $PSCmdlet.ShouldProcess($Transaction, 'Restore the recorded local security transaction')) {
            return (ConvertTo-PdsSecurityOperationResult -Operation rollback -Status success -Message 'The rollback operation was previewed.' -Data ([pscustomobject]@{ preview = $true }))
        }
        $restored = Invoke-PdsSecurityWindowsPlanOperationInternal -Operation rollback -TransactionId $Transaction -Confirm:$false
        ConvertTo-PdsSecurityOperationResult -Operation rollback -Status success -Message 'The local transaction outcome was independently verified.' -Data ([pscustomobject]@{ transaction_id = $restored.transaction_id; state = $restored.state })
    }
    catch [ArgumentException] { ConvertTo-PdsSecurityOperationResult -Operation rollback -Status invalid -Message 'The transaction identity is invalid.' }
    catch [UnauthorizedAccessException] { ConvertTo-PdsSecurityOperationResult -Operation rollback -Status invalid -Message 'Private elevated Windows machine storage is required.' }
    catch {
        if (Test-PdsSecuritySharingFailure -Exception $_.Exception) { return (ConvertTo-PdsSecurityOperationResult -Operation rollback -Status busy -Message 'Another local operation holds an exclusive resource.') }
        ConvertTo-PdsSecurityOperationResult -Operation rollback -Status conflict -Message 'The local transaction or recovery binding could not be verified.'
    }
}
