function New-PdsSecurityPlan {
    <#
    .SYNOPSIS
        Register an integrity-bound plan from a completed local assessment.
    #>
    [CmdletBinding(SupportsShouldProcess)]
    param ([Parameter(Mandatory)][string]$Report, [Parameter(Mandatory)][string]$OutputPath)
    $private = Join-Path $PSScriptRoot '../../Private/Security'
    foreach ($name in @('OperationResult', 'Profiles', 'Artifacts', 'Dependencies', 'Reports', 'WindowsStore', 'WindowsSctReference', 'WindowsOperations', 'Transactions', 'WindowsRemediation')) {
        . (Join-Path $private "$name.ps1")
    }
    if ([IO.Path]::GetFileName($Report) -cne 'assessment.json' -or [IO.Path]::GetFileName($OutputPath) -cnotmatch '^[A-Za-z0-9][A-Za-z0-9_.-]{0,159}$' -or
        [IO.Path]::GetFileName($OutputPath) -ceq 'assessment.json') {
        return (ConvertTo-PdsSecurityOperationResult -Operation plan -Status invalid -Message 'A completed report and separate new plan filename are required.')
    }
    if (-not $IsWindows) { return (ConvertTo-PdsSecurityOperationResult -Operation plan -Status unsupported -Message 'Windows security planning requires Windows.') }
    try {
        $reportFile = [IO.Path]::GetFullPath($Report)
        $outputFile = [IO.Path]::GetFullPath($OutputPath)
        if (-not $PSCmdlet.ShouldProcess($outputFile, 'Register and export a local security plan')) {
            return (ConvertTo-PdsSecurityOperationResult -Operation plan -Status success -Message 'Plan preparation was previewed.' -Data ([pscustomobject]@{ preview = $true }))
        }
        $data = Invoke-PdsSecurityWindowsPlanOperationInternal -Operation plan -ReportPath $reportFile -OutputPath $outputFile -Confirm:$false
        ConvertTo-PdsSecurityOperationResult -Operation plan -Status success -Message 'The exact local plan was registered for review.' -Data $data -Artifact ([IO.Path]::GetFileName($outputFile))
    }
    catch [ArgumentException] { ConvertTo-PdsSecurityOperationResult -Operation plan -Status invalid -Message 'The assessment or plan path is invalid.' }
    catch [UnauthorizedAccessException] { ConvertTo-PdsSecurityOperationResult -Operation plan -Status invalid -Message 'Private elevated Windows machine storage is required.' }
    catch {
        if (Test-PdsSecuritySharingFailure -Exception $_.Exception) { return (ConvertTo-PdsSecurityOperationResult -Operation plan -Status busy -Message 'Another local operation holds an exclusive resource.') }
        ConvertTo-PdsSecurityOperationResult -Operation plan -Status conflict -Message 'The local completed assessment, policy or plan storage could not be verified.'
    }
}
