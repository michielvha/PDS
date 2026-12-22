# Headless checkout entry point. The module returns the outcome without exiting its caller.
$ErrorActionPreference = 'Stop'
$modulePath = Join-Path $PSScriptRoot '../module/PDS.psm1'
. (Join-Path $PSScriptRoot '../module/Private/Security/OperationResult.ps1')
$arguments = @($args | Where-Object { $_ -cne '--json' })
if ($arguments.Count -eq 0 -or $arguments[0] -cnotin @('profiles', 'diff')) {
    [Console]::Error.WriteLine('Usage: security.ps1 profiles | diff --before <report> --after <report> [--json]')
    exit 2
}
$operation = $arguments[0]
if ($operation -eq 'profiles') {
    if ($arguments.Count -ne 1) {
        $result = ConvertTo-PdsSecurityOperationResult -Operation $operation -Status invalid -Message 'Invalid arguments for the requested security operation.'
    }
    else {
        Import-Module -Name $modulePath -DisableNameChecking -WarningAction SilentlyContinue -ErrorAction Stop
        $result = Get-PdsSecurityProfile
    }
}
else {
    $values = @{}
    for ($index = 1; $index -lt $arguments.Count; $index += 2) {
        $name = $arguments[$index]
        if ($name -cnotin @('--before', '--after') -or $values.ContainsKey($name) -or $index + 1 -ge $arguments.Count) { break }
        $values[$name] = $arguments[$index + 1]
    }
    if ($index -ne $arguments.Count -or $values.Count -ne 2 -or
        [string]::IsNullOrWhiteSpace($values['--before']) -or [string]::IsNullOrWhiteSpace($values['--after'])) {
        $result = ConvertTo-PdsSecurityOperationResult -Operation $operation -Status invalid -Message 'Invalid arguments for the requested security operation.'
    }
    else {
        Import-Module -Name $modulePath -DisableNameChecking -WarningAction SilentlyContinue -ErrorAction Stop
        $result = Compare-PdsSecurityReport -Before $values['--before'] -After $values['--after']
    }
}
$result | ConvertTo-Json -Depth 100
exit $result.exit_code
