# Headless checkout entry point. The module returns the outcome without exiting its caller.
$ErrorActionPreference = 'Stop'
$modulePath = Join-Path $PSScriptRoot '../module/PDS.psm1'
. (Join-Path $PSScriptRoot '../module/Private/Security/OperationResult.ps1')
$arguments = @($args | Where-Object { $_ -cne '--json' })
$accepted = @{
    profiles = @()
    setup    = @('--profile', '--policy', '--offline')
    audit    = @('--profile', '--policy', '--output', '--exceptions', '--host-id', '--target-user')
    diff     = @('--before', '--after')
    plan     = @('--report', '--output')
    apply    = @('--plan', '--approve')
    rollback = @('--transaction')
}
$parameters = @{
    '--profile'     = 'Profile'
    '--policy'      = 'PolicyPath'
    '--offline'     = 'OfflineDirectory'
    '--output'      = 'OutputDirectory'
    '--exceptions'  = 'ExceptionsPath'
    '--host-id'     = 'HostId'
    '--target-user' = 'TargetUser'
    '--before'      = 'Before'
    '--after'       = 'After'
    '--report'      = 'Report'
    '--plan'        = 'Plan'
    '--approve'     = 'ApprovedDigest'
    '--transaction' = 'Transaction'
}
if ($arguments.Count -eq 0 -or $arguments[0] -cnotin @($accepted.Keys)) {
    [Console]::Error.WriteLine('Usage: security.ps1 profiles | setup | audit | diff | plan | apply | rollback [operation arguments] [--json]')
    exit 2
}
$operation = $arguments[0]
$values = @{}
$invalid = $false
for ($index = 1; $index -lt $arguments.Count; $index += 2) {
    $name = $arguments[$index]
    if ($name -cnotin $accepted[$operation] -or $index + 1 -ge $arguments.Count) {
        $invalid = $true
        break
    }
    $parameter = if ($operation -ceq 'plan' -and $name -ceq '--output') { 'OutputPath' } else { $parameters[$name] }
    if ($values.ContainsKey($parameter) -or [string]::IsNullOrWhiteSpace($arguments[$index + 1])) {
        $invalid = $true
        break
    }
    $values[$parameter] = $arguments[$index + 1]
}
if ($operation -in @('setup', 'audit') -and ($values.ContainsKey('Profile') -eq $values.ContainsKey('PolicyPath'))) { $invalid = $true }
if ($operation -eq 'audit' -and -not $values.ContainsKey('OutputDirectory')) { $invalid = $true }
if ($operation -in @('diff', 'plan', 'apply') -and $values.Count -ne 2) { $invalid = $true }
if ($operation -ceq 'rollback' -and $values.Count -ne 1) { $invalid = $true }
if ($invalid) {
    $result = ConvertTo-PdsSecurityOperationResult -Operation $operation -Status invalid -Message 'Invalid arguments for the requested security operation.'
}
else {
    Import-Module -Name $modulePath -DisableNameChecking -WarningAction SilentlyContinue -ErrorAction Stop
    $result = switch ($operation) {
        'profiles' { Get-PdsSecurityProfile }
        'setup' { Install-PdsSecurityTools @values }
        'audit' { Invoke-PdsSecurityAudit @values }
        'diff' { Compare-PdsSecurityReport @values }
        'plan' { New-PdsSecurityPlan @values }
        'apply' { Invoke-PdsSecurityPlan @values }
        'rollback' { Undo-PdsSecurityPlan @values }
    }
}
$result | ConvertTo-Json -Depth 100
exit $result.exit_code
