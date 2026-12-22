# Gate an image on its explicitly selected local PDS policy and required coverage.
[CmdletBinding(DefaultParameterSetName = 'Profile')]
param (
    [Parameter(Mandatory, ParameterSetName = 'Profile')][Alias('Profile')][string]$ProfileId,
    [Parameter(Mandatory, ParameterSetName = 'Policy')][string]$PolicyPath,
    [Parameter(Mandatory)][string]$OutputDirectory,
    [Parameter(Mandatory)][string]$HostId,
    [string]$OfflineDirectory,
    [string]$TargetUser
)
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path $PSScriptRoot '../../pwsh/module/PDS.psm1') -DisableNameChecking
$selection = if ($PSCmdlet.ParameterSetName -eq 'Profile') { @{ Profile = $ProfileId } } else { @{ PolicyPath = $PolicyPath } }
$setupArguments = $selection.Clone()
if ($OfflineDirectory) { $setupArguments.OfflineDirectory = $OfflineDirectory }
$setup = Install-PdsSecurityTools @setupArguments
if ($setup.exit_code -ne 0) {
    [Console]::Error.WriteLine(($setup | ConvertTo-Json -Depth 100))
    exit $setup.exit_code
}
$auditArguments = $selection.Clone()
$auditArguments.OutputDirectory = $OutputDirectory
$auditArguments.HostId = $HostId
if ($TargetUser) { $auditArguments.TargetUser = $TargetUser }
$audit = Invoke-PdsSecurityAudit @auditArguments
$audit | ConvertTo-Json -Depth 100
if ($audit.exit_code -ne 0) { exit $audit.exit_code }

# Verify coverage of each selected required rule. Unselected and advisory
# rules can retain partial coverage without blocking the image.
$base = [IO.Path]::GetFullPath($OutputDirectory)
$reportPath = [IO.Path]::GetFullPath((Join-Path $base $audit.artifact))
$relative = [IO.Path]::GetRelativePath($base, $reportPath)
if ($relative -eq '..' -or $relative.StartsWith('..' + [IO.Path]::DirectorySeparatorChar) -or [IO.Path]::IsPathRooted($relative) -or [IO.Path]::GetFileName($reportPath) -ne 'assessment.json') { exit 3 }
$report = Get-Content -LiteralPath $reportPath -Raw | ConvertFrom-Json -Depth 100
$required = @($report.checks | Where-Object { $_.selected -and $_.required })
$covered = @($report.providers | Where-Object coverage -CNE 'unavailable' | Select-Object -ExpandProperty id)
$unqualified = @($required | Where-Object {
        $_.provider -cnotin $covered -or ($_.assessment -cnotin @('pass', 'not_applicable') -and -not ($_.assessment -ceq 'fail' -and $null -ne $_.waiver))
    })
if ($report.policy_outcome -cne 'satisfied' -or $required.Count -eq 0 -or $unqualified.Count -gt 0) {
    [Console]::Error.WriteLine('Image compliance gate requires a satisfied policy and coverage of each required rule.')
    exit 1
}
exit 0
