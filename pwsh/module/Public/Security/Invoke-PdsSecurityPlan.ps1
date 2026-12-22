function Invoke-PdsSecurityPlan {
    <#
    .SYNOPSIS
        Apply an exact locally registered and explicitly approved security plan.
    #>
    [CmdletBinding(SupportsShouldProcess)]
    param ([Parameter(Mandatory)][string]$Plan, [Parameter(Mandatory)][string]$ApprovedDigest)
    $private = Join-Path $PSScriptRoot '../../Private/Security'
    foreach ($name in @('OperationResult', 'Profiles', 'Artifacts', 'Dependencies', 'Reports', 'WindowsStore', 'WindowsSctReference', 'WindowsOperations', 'Transactions', 'WindowsRemediation')) {
        . (Join-Path $private "$name.ps1")
    }
    if ($ApprovedDigest -cnotmatch '^[a-f0-9]{64}$') {
        return (ConvertTo-PdsSecurityOperationResult -Operation apply -Status invalid -Message 'An exact SHA-256 plan approval digest is required.')
    }
    if (-not $IsWindows) { return (ConvertTo-PdsSecurityOperationResult -Operation apply -Status unsupported -Message 'Windows security plan application requires Windows.') }
    try {
        $planFile = [IO.Path]::GetFullPath($Plan)
        if (-not $PSCmdlet.ShouldProcess($planFile, 'Apply the exact reviewed security plan')) {
            return (ConvertTo-PdsSecurityOperationResult -Operation apply -Status success -Message 'The approved plan operation was previewed.' -Data ([pscustomobject]@{ preview = $true }))
        }
        $transaction = Invoke-PdsSecurityWindowsPlanOperationInternal -Operation apply -PlanPath $planFile -ApprovedDigest $ApprovedDigest -Confirm:$false
        ConvertTo-PdsSecurityOperationResult -Operation apply -Status success -Message 'The local transaction outcome was independently verified.' -Data ([pscustomobject]@{ transaction_id = $transaction.transaction_id; state = $transaction.state })
    }
    catch [ArgumentException] { ConvertTo-PdsSecurityOperationResult -Operation apply -Status invalid -Message 'The plan path or digest is invalid.' }
    catch [UnauthorizedAccessException] { ConvertTo-PdsSecurityOperationResult -Operation apply -Status invalid -Message 'Private elevated Windows machine storage is required.' }
    catch {
        if (Test-PdsSecuritySharingFailure -Exception $_.Exception) { return (ConvertTo-PdsSecurityOperationResult -Operation apply -Status busy -Message 'Another local operation holds an exclusive resource.') }
        ConvertTo-PdsSecurityOperationResult -Operation apply -Status conflict -Message 'The exact local approval, policy or transaction state could not be verified.'
    }
}
