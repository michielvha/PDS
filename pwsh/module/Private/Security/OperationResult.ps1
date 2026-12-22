function ConvertTo-PdsSecurityOperationResult {
    param (
        [Parameter(Mandatory)][string]$Operation,
        [Parameter(Mandatory)][string]$Status,
        [Parameter(Mandatory)][string]$Message,
        [psobject]$Data,
        [string]$Artifact
    )
    $codes = @{ success = 0; unsatisfied = 1; invalid = 2; unsupported = 2; engine_error = 3; integrity_error = 3;
        busy = 4; interrupted = 4; recovery_required = 4; conflict = 4
    }
    if (-not $codes.ContainsKey($Status)) { throw 'Unknown PDS security outcome.' }
    $result = [ordered]@{
        schema_version = 1
        operation      = $Operation
        status         = $Status
        exit_code      = $codes[$Status]
        artifact       = $null
        message        = $Message
    }
    if ($PSBoundParameters.ContainsKey('Data')) { $result.data = $Data }
    if ($PSBoundParameters.ContainsKey('Artifact')) { $result.artifact = $Artifact }
    [pscustomobject]$result
}
