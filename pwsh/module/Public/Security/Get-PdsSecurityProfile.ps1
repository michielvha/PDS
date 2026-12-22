function Get-PdsSecurityProfile {
    <#
    .SYNOPSIS
        Discover the local Windows security profile candidates and qualification state.
    #>
    [CmdletBinding()]
    param ()

    $private = Join-Path $PSScriptRoot '../../Private/Security'
    . (Join-Path $private 'OperationResult.ps1')
    if (-not $IsWindows) {
        return (ConvertTo-PdsSecurityOperationResult -Operation profiles -Status unsupported -Message 'The Windows security profile operation requires Windows.')
    }
    . (Join-Path $private 'Profiles.ps1')
    . (Join-Path $private 'Artifacts.ps1')
    try {
        $native = Get-PdsSecurityWindowsHostInfo
        $role = if ($native.OperatingSystem.ProductType -eq 1) { 'workstation' } else { 'server' }
        $identity = Get-PdsSecurityHostIdentity -Role $role -HostId local
    }
    catch {
        return (ConvertTo-PdsSecurityOperationResult -Operation profiles -Status unsupported -Message 'The local Windows release, edition or architecture has no matching policy candidates.')
    }
    $directory = $null
    $handles = [Collections.Generic.List[object]]::new()
    try {
        $directory = Open-PdsSecurityDirectory -Path (Get-PdsSecurityDataDirectory)
        foreach ($name in @('support-matrix.json', 'source-lock.json')) {
            $path = Join-Path $directory.Path $name
            $handles.Add([Pds.Security.NativePath]::OpenInput($path, $false))
            Assert-PdsSecurityTrustedAcl -Path $path
        }
        $candidates = @(Get-PdsSecurityProfilesInternal -HostIdentity $identity)
        Assert-PdsSecurityDirectoryCurrent -Directory $directory
        ConvertTo-PdsSecurityOperationResult -Operation profiles -Status success -Message 'Local profile candidates and their qualification requirements.' -Data ([pscustomobject]@{ profiles = $candidates })
    }
    catch {
        ConvertTo-PdsSecurityOperationResult -Operation profiles -Status integrity_error -Message 'The trusted security support and source data could not be validated.'
    }
    finally {
        foreach ($handle in $handles) { $handle.Dispose() }
        if ($directory) { Close-PdsSecurityDirectory -Directory $directory }
    }
}
