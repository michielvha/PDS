function ConvertFrom-PdsSecurityHardeningKittyReport {
    [CmdletBinding()]
    param (
        [Parameter(Mandatory)][psobject[]]$Inventory,
        [Parameter(Mandatory)][AllowEmptyCollection()][byte[]]$Content,
        [Parameter(Mandatory)][int]$ExitCode,
        [Parameter(Mandatory)][bool]$Elevated,
        [Parameter(Mandatory)][bool]$ListVerified
    )

    $source = [Collections.Generic.Dictionary[string, object]]::new([StringComparer]::Ordinal)
    foreach ($rule in $Inventory) {
        $key = "$($rule.native_id)`0$($rule.name)"
        if ($source.ContainsKey($key)) { throw 'Ambiguous source rule in native report correlation.' }
        $source.Add($key, $rule)
    }
    $observations = [Collections.Generic.Dictionary[string, object]]::new([StringComparer]::Ordinal)
    $errors = [Collections.Generic.HashSet[string]]::new([StringComparer]::Ordinal)
    if (-not $ListVerified) { $null = $errors.Add('native_list_signature_unverified') }
    if ($ExitCode -ne 0) { $null = $errors.Add('engine_failure') }
    if (-not $Elevated) { $null = $errors.Add('insufficient_privilege') }
    if ($Content.Length -gt 0) {
        $text = [Text.UTF8Encoding]::new($false, $true).GetString($Content).TrimStart([char]0xFEFF)
        $header = '"ID","Category","Name","Severity","Result","Recommended","TestResult","SeverityFinding","DefaultValue","Filter"'
        if (($text -split '\r?\n', 2)[0] -cne $header) {
            $null = $errors.Add('unexpected_native_report_header')
        }
        else {
            foreach ($row in @(ConvertFrom-Csv -InputObject $text -ErrorAction Stop)) {
                $key = "$($row.ID)`0$($row.Name)"
                if (-not $source.ContainsKey($key)) {
                    $null = $errors.Add('unexpected_native_result')
                }
                elseif ($observations.ContainsKey($key)) {
                    $observations[$key] = $null
                    $null = $errors.Add('duplicate_native_result')
                }
                else { $observations.Add($key, $row) }
            }
        }
    }
    else { $null = $errors.Add('missing_native_report') }

    $checks = @(
        foreach ($rule in $Inventory) {
            $key = "$($rule.native_id)`0$($rule.name)"
            $assessment = 'not_checked'
            $nativeResult = $null
            $nativeDefault = $null
            if ($observations.ContainsKey($key)) {
                $row = $observations[$key]
                if (-not $row -or $row.TestResult -cnotin @('Passed', 'Failed') -or $row.DefaultValue -cnotin @('True', 'False')) {
                    $assessment = 'error'
                    $null = $errors.Add('ambiguous_native_result')
                }
                else {
                    $nativeResult = $row.TestResult
                    $nativeDefault = $row.DefaultValue -ceq 'True'
                    # Defaults inserted by the scanner and ambiguous empty
                    # observations cannot establish an effective host value.
                    if ($ListVerified -and -not $nativeDefault -and -not [string]::IsNullOrWhiteSpace($row.Result)) {
                        $assessment = if ($nativeResult -ceq 'Passed') { 'pass' } else { 'fail' }
                    }
                }
            }
            else { $null = $errors.Add('missing_source_rule') }
            [pscustomobject]@{
                id             = $rule.id
                native_id      = $rule.native_id
                native_result  = $nativeResult
                native_default = $nativeDefault
                assessment     = $assessment
                remediation    = 'manual'
            }
        }
    )
    $known = @($checks | Where-Object assessment -In @('pass', 'fail'))
    $coverage = if ($known.Count -eq $checks.Count -and $errors.Count -eq 0) { 'complete' } elseif ($known.Count -gt 0) { 'partial' } else { 'unavailable' }
    $outcome = if ($coverage -ne 'complete') { 'incomplete' } elseif (@($known | Where-Object assessment -EQ 'fail').Count -gt 0) { 'unsatisfied' } else { 'satisfied' }
    [pscustomobject]@{
        coverage = $coverage
        outcome  = $outcome
        checks   = $checks
        errors   = @($errors | Sort-Object)
    }
}

function Invoke-PdsSecurityHardeningKittyAudit {
    [CmdletBinding()]
    param (
        [Parameter(Mandatory)][psobject]$Source,
        [Parameter(Mandatory)][psobject]$Lists,
        [Parameter(Mandatory)][psobject]$List,
        [Parameter(Mandatory)][psobject]$OutputDirectory,
        [psobject]$ExecutionDirectory
    )

    if ($List.scope -cne 'machine' -or -not $Source.Private -or -not $Lists.Private -or -not $OutputDirectory.Private -or
        $Lists.Path -cne (Join-Path $Source.Path 'lists')) {
        throw 'A private machine-scope audit source and output are required.'
    }
    Assert-PdsSecurityDirectoryCurrent -Directory $Source
    Assert-PdsSecurityDirectoryCurrent -Directory $Lists
    Assert-PdsSecurityDirectoryCurrent -Directory $OutputDirectory
    if (-not $ExecutionDirectory) { $ExecutionDirectory = $OutputDirectory }
    if (-not $ExecutionDirectory.Private) { throw "A private scanner execution directory is required." }
    Assert-PdsSecurityDirectoryCurrent -Directory $ExecutionDirectory
    $paths = [Collections.Generic.List[object]]::new()
    $temporary = $null
    $process = $null
    try {
        $modulePin = Get-PdsSecurityRepositoryFilePin -Id hardeningkitty -SourcePath 'HardeningKitty.psm1'
        $modulePath = Join-Path $Source.Path $modulePin.filename
        $paths.Add([Pds.Security.NativePath]::OpenInput($modulePath, $false))
        $proof = Get-PdsSecuritySignedFileIdentity -Id hardeningkitty -SourcePath 'HardeningKitty.psm1' -Directory $Source
        # Hold every exact verified list input against replacement throughout
        # execution, including the native scanner's detached signed manifest.
        foreach ($sourcePath in @('lists/hardeningkitty_lists_manifest.psd1', 'lists/hardeningkitty_lists_manifest.psd1.p7s', $List.path)) {
            $pin = Get-PdsSecurityRepositoryFilePin -Id hardeningkitty -SourcePath $sourcePath
            $path = Join-Path $Lists.Path $pin.filename
            $paths.Add([Pds.Security.NativePath]::OpenInput($path, $false))
            Assert-PdsSecurityReleaseContent -Pin $pin -Content (Read-PdsSecurityArtifact -Directory $Lists -Name $pin.filename -MaxBytes 16MB)
        }
        $listPin = Get-PdsSecurityRepositoryFilePin -Id hardeningkitty -SourcePath $List.path
        $inventory = @(Get-PdsSecurityHardeningKittyInventory -List $List -Directory $Lists)
        $temporary = New-PdsSecurityRunDirectory -Directory $ExecutionDirectory -Name ('hardeningkitty-' + [Guid]::NewGuid().ToString('N')) -Confirm:$false
        $reportFile = Join-Path $OutputDirectory.Path 'report.csv'
        $logFile = Join-Path $OutputDirectory.Path 'audit.log'
        if (Test-Path -LiteralPath $reportFile) { throw 'An existing native report would be overwritten.' }
        if (Test-Path -LiteralPath $logFile) { throw 'An existing native audit log would be overwritten.' }

        $script = @'
$ErrorActionPreference = 'Stop'
Import-Module -Name $env:PDS_HK_MODULE -Scope Local -ErrorAction Stop
$ErrorActionPreference = 'Continue'
HardeningKitty\Invoke-HardeningKitty -Mode Audit -Source GPO -Log -LogFile $env:PDS_HK_LOG -Report -ReportFile $env:PDS_HK_REPORT -FileFindingList $env:PDS_HK_LIST -SkipMachineInformation -SkipUserInformation
'@
        $engineName = if ($PSVersionTable.PSEdition -eq 'Core') { 'pwsh.exe' } else { 'powershell.exe' }
        $start = [Diagnostics.ProcessStartInfo]::new()
        $start.FileName = Join-Path $PSHOME $engineName
        $start.Arguments = '-NoLogo -NoProfile -NonInteractive -EncodedCommand ' + [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($script))
        $start.WorkingDirectory = $OutputDirectory.Path
        $start.UseShellExecute = $false
        $start.CreateNoWindow = $true
        $start.RedirectStandardOutput = $true
        $start.RedirectStandardError = $true
        $system = [Environment]::GetFolderPath('System')
        $start.EnvironmentVariables['PATH'] = "$system;$PSHOME"
        $start.EnvironmentVariables['PSModulePath'] = "$(Join-Path $PSHOME 'Modules');$(Join-Path $system 'WindowsPowerShell\v1.0\Modules')"
        $start.EnvironmentVariables['TEMP'] = $temporary.Path
        $start.EnvironmentVariables['TMP'] = $temporary.Path
        $start.EnvironmentVariables['PDS_HK_MODULE'] = $modulePath
        $start.EnvironmentVariables['PDS_HK_LIST'] = Join-Path $Lists.Path $listPin.filename
        $start.EnvironmentVariables['PDS_HK_REPORT'] = $reportFile
        $start.EnvironmentVariables['PDS_HK_LOG'] = $logFile
        Assert-PdsSecurityDirectoryCurrent -Directory $OutputDirectory
        $process = [Diagnostics.Process]::Start($start)
        $standardOutput = $process.StandardOutput.ReadToEndAsync()
        $standardError = $process.StandardError.ReadToEndAsync()
        if (-not $process.WaitForExit(360000)) {
            $process.Kill()
            $process.WaitForExit()
        }
        Write-PdsSecurityArtifact -Directory $OutputDirectory -Name 'stdout.txt' -Content ([Text.Encoding]::UTF8.GetBytes($standardOutput.GetAwaiter().GetResult()))
        Write-PdsSecurityArtifact -Directory $OutputDirectory -Name 'stderr.txt' -Content ([Text.Encoding]::UTF8.GetBytes($standardError.GetAwaiter().GetResult()))
        $content = [byte[]]@()
        $listVerified = $false
        if (Test-Path -LiteralPath $reportFile) { $content = Read-PdsSecurityArtifact -Directory $OutputDirectory -Name 'report.csv' -MaxBytes 64MB }
        if (Test-Path -LiteralPath $logFile) {
            $log = [Text.Encoding]::UTF8.GetString((Read-PdsSecurityArtifact -Directory $OutputDirectory -Name 'audit.log' -MaxBytes 64MB))
            $listVerified = $log.Contains("Finding list verified as official (signature valid). SHA-256: $($listPin.sha256.ToUpperInvariant())")
        }
        $elevated = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
        $report = ConvertFrom-PdsSecurityHardeningKittyReport -Inventory $inventory -Content $content -ExitCode $process.ExitCode -Elevated $elevated -ListVerified $listVerified
        $report | Add-Member -NotePropertyName source_sha256 -NotePropertyValue $listPin.sha256
        $report | Add-Member -NotePropertyName module_sha256 -NotePropertyValue $proof.content_sha256
        $report | Add-Member -NotePropertyName native_list_verified -NotePropertyValue $listVerified
        Write-PdsSecurityArtifact -Directory $OutputDirectory -Name 'normalized.json' -Content ([Text.Encoding]::UTF8.GetBytes(($report | ConvertTo-Json -Depth 10 -Compress)))
        Assert-PdsSecurityDirectoryCurrent -Directory $OutputDirectory
        $report
    }
    finally {
        if ($process) { $process.Dispose() }
        if ($temporary) { Close-PdsSecurityDirectory -Directory $temporary }
        foreach ($handle in $paths) { $handle.Dispose() }
    }
}
