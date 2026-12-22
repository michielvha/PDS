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
    foreach ($name in @('OperationResult', 'Profiles', 'Artifacts', 'Dependencies', 'Reports', 'WindowsStore', 'WindowsOperations')) {
        . (Join-Path $private "$name.ps1")
    }
    if (-not $IsWindows -or $ProfileId) {
        return (ConvertTo-PdsSecurityOperationResult -Operation setup -Status unsupported -Message 'The selected native Windows policy or built-in inventory is unavailable.')
    }
    try {
        $policyFile = [IO.Path]::GetFullPath($PolicyPath)
        $identity = Get-PdsSecurityWindowsPolicyTarget -PolicyPath $policyFile -HostId setup
    }
    catch [ArgumentException] {
        return (ConvertTo-PdsSecurityOperationResult -Operation setup -Status invalid -Message 'The custom security policy is invalid.')
    }
    catch {
        return (ConvertTo-PdsSecurityOperationResult -Operation setup -Status unsupported -Message 'The local Windows target or supplied policy is unsupported.')
    }
    if (-not $PSCmdlet.ShouldProcess($policyFile, 'Explicitly prepare verified Windows security dependencies')) {
        return (ConvertTo-PdsSecurityOperationResult -Operation setup -Status success -Message 'The dependency setup was previewed.' -Data ([pscustomobject]@{ preview = $true }))
    }
    try {
        $data = Initialize-PdsSecurityWindowsPolicyToolset -PolicyPath $policyFile -HostIdentity $identity -OfflineDirectory $OfflineDirectory -Confirm:$false
        ConvertTo-PdsSecurityOperationResult -Operation setup -Status success -Message 'The selected custom policy dependencies were verified.' -Data $data
    }
    catch [ArgumentException] { ConvertTo-PdsSecurityOperationResult -Operation setup -Status invalid -Message 'The custom policy is invalid or incompatible.' }
    catch [NotSupportedException] { ConvertTo-PdsSecurityOperationResult -Operation setup -Status unsupported -Message 'A selected native provider is unsupported.' }
    catch {
        if (Test-PdsSecuritySharingFailure -Exception $_.Exception) { return (ConvertTo-PdsSecurityOperationResult -Operation setup -Status busy -Message 'A local security operation holds an exclusive resource.') }
        ConvertTo-PdsSecurityOperationResult -Operation setup -Status engine_error -Message 'The verified local dependency setup could not be completed.'
    }
}
