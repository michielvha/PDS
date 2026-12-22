function Compare-PdsSecurityReport {
    <#
    .SYNOPSIS
        Verify two completed local assessments and return their structured comparison.
    #>
    [CmdletBinding()]
    param (
        [Parameter(Mandatory)][string]$Before,
        [Parameter(Mandatory)][string]$After
    )

    $private = Join-Path $PSScriptRoot '../../Private/Security'
    . (Join-Path $private 'OperationResult.ps1')
    if ([IO.Path]::GetFileName($Before) -cne 'assessment.json' -or [IO.Path]::GetFileName($After) -cne 'assessment.json') {
        return (ConvertTo-PdsSecurityOperationResult -Operation diff -Status invalid -Message 'Both inputs must identify completed assessment.json reports.')
    }
    if (-not $IsWindows) {
        return (ConvertTo-PdsSecurityOperationResult -Operation diff -Status unsupported -Message 'The Windows security report operation requires Windows.')
    }
    if (-not $env:PDS_SECURITY_TOOL_DIRECTORY) {
        return (ConvertTo-PdsSecurityOperationResult -Operation diff -Status engine_error -Message 'The verified JSON tool directory must be provisioned before comparison.')
    }
    . (Join-Path $private 'Profiles.ps1')
    . (Join-Path $private 'Artifacts.ps1')
    . (Join-Path $private 'Dependencies.ps1')
    . (Join-Path $private 'Reports.ps1')
    try {
        $pin = Get-PdsSecurityReleasePin -Id 'jq-windows-x64'
        $jq = Join-Path $env:PDS_SECURITY_TOOL_DIRECTORY $pin.filename
        $comparison = Compare-PdsSecurityAssessmentReportInternal -Before ([IO.Path]::GetFullPath($Before)) -After ([IO.Path]::GetFullPath($After)) -JqExecutable $jq
        ConvertTo-PdsSecurityOperationResult -Operation diff -Status success -Message 'Saved assessments verified and compared.' -Data $comparison
    }
    catch {
        ConvertTo-PdsSecurityOperationResult -Operation diff -Status integrity_error -Message 'The saved evidence or verified comparison tool could not be validated.'
    }
}
