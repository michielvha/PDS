function Install-PdsSecurityTools {
    <#
    .SYNOPSIS
        Explicitly prepare verified dependencies for a local Windows security policy.
    #>
    [CmdletBinding(SupportsShouldProcess, DefaultParameterSetName = 'Policy')]
    [Diagnostics.CodeAnalysis.SuppressMessageAttribute('PSUseSingularNouns', '', Justification = 'The accepted public command is Install-PdsSecurityTools.')]
    param (
        [Parameter(Mandatory, ParameterSetName = 'Profile')][Alias('Profile')][string]$ProfileId,
        [Parameter(Mandatory, ParameterSetName = 'Policy')][string]$PolicyPath,
        [ValidateNotNullOrEmpty()][string]$OfflineDirectory
    )
    $private = Join-Path $PSScriptRoot '../../Private/Security'
    foreach ($name in @('OperationResult', 'Profiles', 'Artifacts', 'Dependencies', 'Reports', 'WindowsStore', 'WindowsSctReference', 'WindowsProfileMaterialization', 'WindowsOperations')) {
        . (Join-Path $private "$name.ps1")
    }
    if (-not $IsWindows) {
        return (ConvertTo-PdsSecurityOperationResult -Operation setup -Status unsupported -Message 'The selected native Windows policy or built-in inventory is unavailable.')
    }
    try {
        $parameters = @{ OfflineDirectory = $OfflineDirectory; Confirm = $false }
        if ($ProfileId) {
            $profileTarget = Get-PdsSecurityWindowsProfileTarget -ProfileId $ProfileId -HostId setup
            $parameters.HostIdentity = $profileTarget.HostIdentity
            $parameters.ProfileCandidate = $profileTarget.Profile
            $selection = $ProfileId
        }
        else {
            $policyFile = [IO.Path]::GetFullPath($PolicyPath)
            $parameters.PolicyPath = $policyFile
            $parameters.HostIdentity = Get-PdsSecurityWindowsPolicyTarget -PolicyPath $policyFile -HostId setup
            $selection = $policyFile
        }
    }
    catch [ArgumentException] {
        return (ConvertTo-PdsSecurityOperationResult -Operation setup -Status invalid -Message 'The custom security policy is invalid.')
    }
    catch {
        return (ConvertTo-PdsSecurityOperationResult -Operation setup -Status unsupported -Message 'The local Windows target or supplied policy is unsupported.')
    }
    if (-not $PSCmdlet.ShouldProcess($selection, 'Explicitly prepare verified Windows security dependencies')) {
        return (ConvertTo-PdsSecurityOperationResult -Operation setup -Status success -Message 'The dependency setup was previewed.' -Data ([pscustomobject]@{ preview = $true }))
    }
    try {
        $data = Initialize-PdsSecurityWindowsPolicyToolset @parameters
        ConvertTo-PdsSecurityOperationResult -Operation setup -Status success -Message 'The selected policy dependencies were verified.' -Data $data
    }
    catch [ArgumentException] { ConvertTo-PdsSecurityOperationResult -Operation setup -Status invalid -Message 'The custom policy is invalid or incompatible.' }
    catch [NotSupportedException] { ConvertTo-PdsSecurityOperationResult -Operation setup -Status unsupported -Message 'A selected native provider is unsupported.' }
    catch {
        if (Test-PdsSecuritySharingFailure -Exception $_.Exception) { return (ConvertTo-PdsSecurityOperationResult -Operation setup -Status busy -Message 'A local security operation holds an exclusive resource.') }
        ConvertTo-PdsSecurityOperationResult -Operation setup -Status engine_error -Message 'The verified local dependency setup could not be completed.'
    }
}
