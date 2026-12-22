function Invoke-PdsSecurityAudit {
    <#
    .SYNOPSIS
        Collect verified local Windows assessment evidence for a custom machine policy.
    #>
    [CmdletBinding(DefaultParameterSetName = 'Policy')]
    param (
        [Parameter(Mandatory, ParameterSetName = 'Profile')][Alias('Profile')][string]$ProfileId,
        [Parameter(Mandatory, ParameterSetName = 'Policy')][string]$PolicyPath,
        [Parameter(Mandatory)][string]$OutputDirectory,
        [string]$ExceptionsPath,
        [string]$HostId,
        [string]$TargetUser
    )
    $private = Join-Path $PSScriptRoot '../../Private/Security'
    foreach ($name in @('OperationResult', 'Profiles', 'Artifacts', 'Dependencies', 'Reports', 'WindowsStore', 'WindowsSctReference', 'WindowsProfileMaterialization', 'WindowsOperations', 'WindowsControls', 'WindowsManagement', 'HardeningKitty', 'WindowsAssessment')) {
        . (Join-Path $private "$name.ps1")
    }
    if (-not $IsWindows) {
        return (ConvertTo-PdsSecurityOperationResult -Operation audit -Status unsupported -Message 'The selected native policy or target-principal scope requires its qualified assessment adapter.')
    }
    if ($PSBoundParameters.ContainsKey('TargetUser') -and [string]::IsNullOrWhiteSpace($TargetUser)) {
        return (ConvertTo-PdsSecurityOperationResult -Operation audit -Status invalid -Message 'An explicit native target user is required.')
    }
    try {
        if (-not $HostId) {
            $HostId = 'pds-' + ([BitConverter]::ToString((Get-PdsSecurityWindowsApplicationIdentity))).Replace('-', '').ToLowerInvariant()
        }
        $profileCandidate = $null
        if ($ProfileId) {
            $target = Get-PdsSecurityWindowsProfileTarget -ProfileId $ProfileId -HostId $HostId
            $identity = $target.HostIdentity
            $profileCandidate = $target.Profile
        }
        else {
            $policyFile = [IO.Path]::GetFullPath($PolicyPath)
            $identity = Get-PdsSecurityWindowsPolicyTarget -PolicyPath $policyFile -HostId $HostId
        }
        $output = [IO.Path]::GetFullPath($OutputDirectory)
        $exceptionsFile = if ($ExceptionsPath) { [IO.Path]::GetFullPath($ExceptionsPath) } else { $null }
        if ($TargetUser) { $null = Get-PdsSecurityScope -TargetUser $TargetUser }
    }
    catch [ArgumentException] {
        return (ConvertTo-PdsSecurityOperationResult -Operation audit -Status invalid -Message 'The custom policy, local host identity or output path is invalid.')
    }
    catch {
        return (ConvertTo-PdsSecurityOperationResult -Operation audit -Status unsupported -Message 'The native Windows release or custom target is unsupported.')
    }
    try {
        if ($profileCandidate) {
            $scope = Get-PdsSecurityScope
            $tools = Open-PdsSecurityWindowsToolStore -Elevated:($scope.privilege -ceq 'elevated')
            try {
                $jq = Join-Path $tools.Path (Get-PdsSecurityReleasePin -Id 'jq-windows-x64').filename
                $policyFile = Get-PdsSecurityWindowsMaterializedPolicyPath -HostIdentity $identity -ProfileCandidate $profileCandidate -Tools $tools -JqExecutable $jq
            }
            finally { Close-PdsSecurityDirectory -Directory $tools }
        }
        $data = Invoke-PdsSecurityWindowsAssessmentInternal -PolicyPath $policyFile -HostIdentity $identity -OutputDirectory $output -ExceptionsPath $exceptionsFile -TargetUser $TargetUser
        $status = switch ($data.policy_outcome) { 'satisfied' { 'success' } 'unsatisfied' { 'unsatisfied' } default { 'engine_error' } }
        ConvertTo-PdsSecurityOperationResult -Operation audit -Status $status -Message 'The local assessment evidence was sealed and verified.' -Artifact $data.artifact -Data ([pscustomobject]@{ policy_outcome = $data.policy_outcome; run_id = $data.run_id })
    }
    catch [ArgumentException] { ConvertTo-PdsSecurityOperationResult -Operation audit -Status invalid -Message 'The policy or exceptions are invalid or incompatible.' }
    catch [NotSupportedException] { ConvertTo-PdsSecurityOperationResult -Operation audit -Status unsupported -Message 'A requested native provider is unsupported.' }
    catch {
        if (Test-PdsSecuritySharingFailure -Exception $_.Exception) { return (ConvertTo-PdsSecurityOperationResult -Operation audit -Status busy -Message 'A local security operation holds an exclusive resource.') }
        ConvertTo-PdsSecurityOperationResult -Operation audit -Status engine_error -Message 'The local assessment or evidence verification could not be completed.'
    }
}
