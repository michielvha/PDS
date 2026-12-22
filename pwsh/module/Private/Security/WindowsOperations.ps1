function Get-PdsSecurityWindowsToolPath {
    param ([switch]$Elevated)
    if ($env:PDS_SECURITY_TOOL_DIRECTORY) { return [IO.Path]::GetFullPath($env:PDS_SECURITY_TOOL_DIRECTORY) }
    if ($Elevated) { return (Get-PdsSecurityWindowsStorePath).Tools }
    Join-Path (Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'PDS-Security') 'tools'
}

function Get-PdsSecurityPrivateChildDirectory {
    [CmdletBinding(SupportsShouldProcess)]
    param ([Parameter(Mandatory)][psobject]$Directory, [Parameter(Mandatory)][string]$Name)
    Assert-PdsSecurityArtifactName -Name $Name
    $path = Join-Path $Directory.Path $Name
    if (Test-Path -LiteralPath $path) {
        return (Open-PdsSecurityDirectory -Path $path -Private -AdministratorOnly:$Directory.AdministratorOnly)
    }
    if ($PSCmdlet.ShouldProcess($path, 'Create private security tool storage')) {
        New-PdsSecurityRunDirectory -Directory $Directory -Name $Name -Confirm:$false
    }
}

function Open-PdsSecurityWindowsToolStore {
    [CmdletBinding(SupportsShouldProcess)]
    param ([switch]$Elevated, [switch]$Provision)
    $path = Get-PdsSecurityWindowsToolPath -Elevated:$Elevated
    if ($Elevated -or $env:PDS_SECURITY_TOOL_DIRECTORY -or -not $Provision) {
        return (Open-PdsSecurityDirectory -Path $path -Private -AdministratorOnly:$Elevated)
    }
    $appData = Open-PdsSecurityDirectory -Path ([Environment]::GetFolderPath('LocalApplicationData'))
    $root = $null
    try {
        if ($PSCmdlet.ShouldProcess($path, 'Prepare private ordinary-user security tools')) {
            $root = Get-PdsSecurityPrivateChildDirectory -Directory $appData -Name 'PDS-Security' -Confirm:$false
            Get-PdsSecurityPrivateChildDirectory -Directory $root -Name 'tools' -Confirm:$false
        }
    }
    finally {
        if ($root) { Close-PdsSecurityDirectory -Directory $root }
        Close-PdsSecurityDirectory -Directory $appData
    }
}

function Initialize-PdsSecurityReleaseAsset {
    [CmdletBinding(SupportsShouldProcess)]
    param ([Parameter(Mandatory)][string]$Id, [Parameter(Mandatory)][psobject]$Directory,
        [string]$SourcePath, [string]$OfflineDirectory)
    $pin = if ($SourcePath) { Get-PdsSecurityRepositoryFilePin -Id $Id -SourcePath $SourcePath } else { Get-PdsSecurityReleasePin -Id $Id }
    if (Test-Path -LiteralPath (Join-Path $Directory.Path $pin.filename)) {
        Assert-PdsSecurityReleaseContent -Pin $pin -Content (Read-PdsSecurityArtifact -Directory $Directory -Name $pin.filename -MaxBytes 512MB)
        return $pin.filename
    }
    if (-not $PSCmdlet.ShouldProcess($pin.filename, 'Acquire the exact verified security source')) { return }
    $parameters = @{ Id = $Id; Destination = $Directory; Confirm = $false }
    if ($SourcePath) { $parameters.SourcePath = $SourcePath }
    if ($OfflineDirectory) { $parameters.OfflineDirectory = $OfflineDirectory }
    Save-PdsSecurityReleaseAsset @parameters
}

function Get-PdsSecurityWindowsPolicyTarget {
    param ([Parameter(Mandatory)][string]$PolicyPath, [Parameter(Mandatory)][string]$HostId)
    $policy = (Read-PdsSecurityPolicyDocument -Path $PolicyPath) | ConvertFrom-Json -ErrorAction Stop
    if ($policy.target.family -cne 'windows' -or $policy.target.role -cnotin @('workstation', 'server')) { throw [ArgumentException]::new('The custom policy must identify a supported Windows role.') }
    Get-PdsSecurityHostIdentity -Role $policy.target.role -HostId $HostId
}

function Initialize-PdsSecurityWindowsPolicyToolset {
    [CmdletBinding(SupportsShouldProcess, DefaultParameterSetName = 'Policy')]
    param (
        [Parameter(Mandatory, ParameterSetName = 'Policy')][string]$PolicyPath,
        [Parameter(Mandatory, ParameterSetName = 'Profile')][psobject]$ProfileCandidate,
        [Parameter(Mandatory)][psobject]$HostIdentity,
        [string]$OfflineDirectory
    )
    $scope = Get-PdsSecurityScope
    $elevated = $scope.privilege -ceq 'elevated'
    $paths = Get-PdsSecurityWindowsStorePath
    $selection = if ($ProfileCandidate) { $ProfileCandidate.id } else { $PolicyPath }
    if (-not $PSCmdlet.ShouldProcess($selection, 'Prepare verified local assessment dependencies')) { return }
    if ($elevated) { $null = Initialize-PdsSecurityWindowsHostStore -Confirm:$false }
    $lock = Open-PdsSecurityOperationLock -Path $paths.Lock
    $tools = $null
    $run = $null
    try {
        $tools = Open-PdsSecurityWindowsToolStore -Elevated:$elevated -Provision -Confirm:$false
        $jqName = Initialize-PdsSecurityReleaseAsset -Id 'jq-windows-x64' -Directory $tools -OfflineDirectory $OfflineDirectory -Confirm:$false
        $jq = Join-Path $tools.Path $jqName
        $run = New-PdsSecurityRunDirectory -Directory $tools -Name ('setup-' + [Guid]::NewGuid().ToString('N')) -Confirm:$false
        Write-PdsSecurityArtifact -Directory $run -Name 'host.json' -Content ([Text.Encoding]::UTF8.GetBytes(($HostIdentity | ConvertTo-Json -Compress)))
        $resolved = $null
        if ($ProfileCandidate) { $selected = @($ProfileCandidate.providers.id) }
        else {
            $resolved = Resolve-PdsSecurityPolicyInternal -PolicyPath $PolicyPath -HostPath (Join-Path $run.Path 'host.json') -JqExecutable $jq
            $selected = @($resolved.policy.providers.id)
        }
        if (@($selected | Where-Object { $_ -cnotin @('pds', 'hardeningkitty', 'microsoft-sct') }).Count) { throw [NotSupportedException]::new('A selected assessment provider has no qualified Windows setup adapter.') }
        if ($selected -ccontains 'hardeningkitty') {
            $candidate = @(Get-PdsSecurityProfilesInternal -HostIdentity $HostIdentity | Where-Object role -CEQ $HostIdentity.role)[0].providers | Where-Object id -CEQ 'hardeningkitty'
            $source = Get-PdsSecurityPrivateChildDirectory -Directory $tools -Name 'hardeningkitty' -Confirm:$false
            $lists = $null
            try {
                $lists = Get-PdsSecurityPrivateChildDirectory -Directory $source -Name 'lists' -Confirm:$false
                $null = Initialize-PdsSecurityReleaseAsset -Id hardeningkitty -SourcePath 'HardeningKitty.psm1' -Directory $source -OfflineDirectory $OfflineDirectory -Confirm:$false
                $null = Get-PdsSecuritySignedFileIdentity -Id hardeningkitty -SourcePath 'HardeningKitty.psm1' -Directory $source
                foreach ($path in @('lists/hardeningkitty_lists_manifest.psd1', 'lists/hardeningkitty_lists_manifest.psd1.p7s') + @($candidate.native_content.lists.path)) {
                    $null = Initialize-PdsSecurityReleaseAsset -Id hardeningkitty -SourcePath $path -Directory $lists -OfflineDirectory $OfflineDirectory -Confirm:$false
                }
                foreach ($list in $candidate.native_content.lists) { $null = @(Get-PdsSecurityHardeningKittyInventory -List $list -Directory $lists) }
            }
            finally {
                if ($lists) { Close-PdsSecurityDirectory -Directory $lists }
                Close-PdsSecurityDirectory -Directory $source
            }
        }
        if ($selected -ccontains 'microsoft-sct') {
            $candidate = @(Get-PdsSecurityProfilesInternal -HostIdentity $HostIdentity | Where-Object role -CEQ $HostIdentity.role)[0].providers | Where-Object id -CEQ 'microsoft-sct'
            $source = Get-PdsSecurityPrivateChildDirectory -Directory $tools -Name 'microsoft-sct' -Confirm:$false
            try {
                $pin = Get-PdsSecurityMicrosoftBaselinePin -Id $candidate.native_content.source_id
                $null = Initialize-PdsSecurityMicrosoftBaselineReference -Pin $pin -Directory $source -OfflineDirectory $OfflineDirectory -Confirm:$false
            }
            finally { Close-PdsSecurityDirectory -Directory $source }
        }
        if ($ProfileCandidate) {
            $materialized = Get-PdsSecurityWindowsMaterializedPolicyPath -HostIdentity $HostIdentity -ProfileCandidate $ProfileCandidate -Tools $tools -JqExecutable $jq -Provision -Confirm:$false
            $resolved = Resolve-PdsSecurityPolicyInternal -PolicyPath $materialized -HostPath (Join-Path $run.Path 'host.json') -JqExecutable $jq
        }
        [pscustomobject]@{ policy = $resolved.policy.id; providers = @($selected | Sort-Object) }
    }
    finally {
        if ($run) { Close-PdsSecurityDirectory -Directory $run }
        if ($tools) { Close-PdsSecurityDirectory -Directory $tools }
        $lock.Handle.Dispose()
        Close-PdsSecurityDirectory -Directory $lock.Directory
    }
}

function Get-PdsSecurityWindowsRuntimeRevision {
    $hashes = [Collections.Generic.List[string]]::new()
    foreach ($path in @($PSScriptRoot, (Get-PdsSecurityDataDirectory))) {
        $directory = Open-PdsSecurityDirectory -Path $path
        try {
            foreach ($file in Get-ChildItem -LiteralPath $directory.Path -File | Sort-Object Name -CaseSensitive) {
                $hashes.Add("$($file.Name):$(Get-PdsSecurityByteDigest -Content (Read-PdsSecurityArtifact -Directory $directory -Name $file.Name -MaxBytes 8MB))")
            }
        }
        finally { Close-PdsSecurityDirectory -Directory $directory }
    }
    'sha256-' + (Get-PdsSecurityByteDigest -Content ([Text.Encoding]::UTF8.GetBytes(($hashes -join "`n"))))
}

function Invoke-PdsSecurityWindowsAssessmentInternal {
    [CmdletBinding()]
    param (
        [Parameter(Mandatory)][string]$PolicyPath,
        [Parameter(Mandatory)][psobject]$HostIdentity,
        [Parameter(Mandatory)][string]$OutputDirectory,
        [string]$ExceptionsPath,
        [string]$TargetUser
    )
    $scope = Get-PdsSecurityScope -TargetUser $TargetUser
    $elevated = $scope.privilege -ceq 'elevated'
    if (-not $ExceptionsPath) { $ExceptionsPath = Join-Path (Get-PdsSecurityDataDirectory) 'empty-exceptions.json' }
    $paths = Get-PdsSecurityWindowsStorePath
    $lock = Open-PdsSecurityOperationLock -Path $paths.Lock
    $output = $null
    $tools = $null
    $run = $null
    $native = $null
    $execution = $null
    $state = $null
    try {
        $output = Open-PdsSecurityDirectory -Path $OutputDirectory -Private -AdministratorOnly:$elevated
        $tools = Open-PdsSecurityWindowsToolStore -Elevated:$elevated
        $jq = Join-Path $tools.Path (Get-PdsSecurityReleasePin -Id 'jq-windows-x64').filename
        $run = New-PdsSecurityRunDirectory -Directory $output -Name ('audit-' + [Guid]::NewGuid().ToString('N')) -Confirm:$false
        $native = New-PdsSecurityRunDirectory -Directory $run -Name 'native' -Confirm:$false
        $execution = New-PdsSecurityRunDirectory -Directory $run -Name 'execution' -Confirm:$false
        $started = [DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')
        $binding = $null
        $inputBinding = $null
        if ($elevated) {
            $state = Open-PdsSecurityDirectory -Path $paths.Transactions -Private -AdministratorOnly
            $binding = Get-PdsSecurityWindowsHostBinding -Directory $state
            $inputBinding = [ordered]@{
                schema_version = 1
                policy         = @{ path = $PolicyPath; sha256 = (Read-PdsSecurityPolicyDocument -Path $PolicyPath -WithDigest).Sha256 }
                exceptions     = @{ path = $ExceptionsPath; sha256 = (Read-PdsSecurityPolicyDocument -Path $ExceptionsPath -WithDigest).Sha256 }
            }
            Write-PdsSecurityArtifact -Directory $native -Name 'policy-input-binding.json' -Content ([Text.Encoding]::UTF8.GetBytes(($inputBinding | ConvertTo-Json -Depth 10 -Compress)))
            Write-PdsSecurityArtifact -Directory $native -Name 'host-binding.json' -Content ([Text.Encoding]::UTF8.GetBytes((@{ schema_version = 1; binding = $binding } | ConvertTo-Json -Compress)))
        }
        Write-PdsSecurityArtifact -Directory $native -Name 'host.json' -Content ([Text.Encoding]::UTF8.GetBytes(($HostIdentity | ConvertTo-Json -Compress)))
        $resolved = Resolve-PdsSecurityPolicyInternal -PolicyPath $PolicyPath -HostPath (Join-Path $native.Path 'host.json') -JqExecutable $jq -ExceptionsPath $ExceptionsPath
        Write-PdsSecurityArtifact -Directory $native -Name 'resolved-policy.json' -Content ([Text.Encoding]::UTF8.GetBytes(($resolved | ConvertTo-Json -Depth 100 -Compress)))
        if ($scope.kind -ceq 'user' -and $resolved.policy.providers.id -cnotcontains 'microsoft-sct') {
            throw [NotSupportedException]::new('The selected user scope requires an explicit Microsoft reference provider.')
        }
        $targetSid = if ($scope.kind -ceq 'user') { $scope.principal.id } else { $null }
        $candidates = @(Get-PdsSecurityProfilesInternal -HostIdentity $HostIdentity | Where-Object role -CEQ $HostIdentity.role)[0].providers
        $providers = [Collections.Generic.List[object]]::new()
        foreach ($reference in $resolved.policy.providers) {
            $directory = New-PdsSecurityRunDirectory -Directory $native -Name $reference.id -Confirm:$false
            try {
                if ($reference.id -ceq 'pds') {
                    $limitRule = @($resolved.policy.rules | Where-Object { $_.provider -ceq 'pds' -and $_.id -ceq 'windows.logon-inactivity' })
                    $limit = if ($limitRule.Count -eq 1) { [int]$limitRule[0].expected } else { 900 }
                    $providers.Add((Get-PdsSecurityWindowsPdsProvider -Directory $directory -Role $HostIdentity.role -InactivityLimit $limit))
                }
                elseif ($reference.id -ceq 'hardeningkitty') {
                    $source = Open-PdsSecurityDirectory -Path (Join-Path $tools.Path 'hardeningkitty') -Private -AdministratorOnly:$elevated
                    $lists = $null
                    try {
                        $lists = Open-PdsSecurityDirectory -Path (Join-Path $source.Path 'lists') -Private -AdministratorOnly:$elevated
                        $candidate = $candidates | Where-Object id -CEQ 'hardeningkitty'
                        $providers.Add((Get-PdsSecurityHardeningKittyProvider -Source $source -Lists $lists -Candidate $candidate -Directory $directory -ExecutionDirectory $execution))
                    }
                    finally {
                        if ($lists) { Close-PdsSecurityDirectory -Directory $lists }
                        Close-PdsSecurityDirectory -Directory $source
                    }
                }
                elseif ($reference.id -ceq 'microsoft-sct') {
                    $source = Open-PdsSecurityDirectory -Path (Join-Path $tools.Path 'microsoft-sct') -Private -AdministratorOnly:$elevated
                    try {
                        $candidate = $candidates | Where-Object id -CEQ 'microsoft-sct'
                        $providers.Add((Get-PdsSecurityMicrosoftBaselineProvider -Source $source -Candidate $candidate -Directory $directory -Role $HostIdentity.role -TargetSid $targetSid))
                    }
                    finally { Close-PdsSecurityDirectory -Directory $source }
                }
                else { throw [NotSupportedException]::new('A requested Windows native assessment provider has no qualified adapter.') }
            }
            finally { Close-PdsSecurityDirectory -Directory $directory }
        }
        if ($scope.kind -ceq 'user' -and (ConvertTo-Json -InputObject (Get-PdsSecurityScope -TargetUser $TargetUser) -Depth 10 -Compress) -cne (ConvertTo-Json -InputObject $scope -Depth 10 -Compress)) {
            throw 'The selected native Windows user profile changed during assessment.'
        }
        if ($binding) {
            if ((Get-PdsSecurityWindowsHostBinding -Directory $state) -cne $binding) { throw 'The Windows administrative host binding changed during assessment.' }
            if ((Read-PdsSecurityPolicyDocument -Path $PolicyPath -WithDigest).Sha256 -cne $inputBinding.policy.sha256 -or
                (Read-PdsSecurityPolicyDocument -Path $ExceptionsPath -WithDigest).Sha256 -cne $inputBinding.exceptions.sha256) {
                throw 'The consumer policy or exceptions changed during Windows assessment.'
            }
        }
        $finished = [DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')
        $path = Complete-PdsSecurityAssessmentReport -RunDirectory $run -Resolved $resolved -HostIdentity $HostIdentity -Scope $scope -Providers $providers.ToArray() -JqExecutable $jq -Revision (Get-PdsSecurityWindowsRuntimeRevision) -StartedAt $started -FinishedAt $finished
        $report = (Read-PdsSecurityAssessmentReport -Path $path -JqExecutable $jq).Report
        [pscustomobject]@{ artifact = "$($report.run_id)/assessment.json"; policy_outcome = $report.policy_outcome; run_id = $report.run_id }
    }
    finally {
        foreach ($directory in @($state, $execution, $native, $run, $tools, $output)) {
            if ($directory) { Close-PdsSecurityDirectory -Directory $directory }
        }
        $lock.Handle.Dispose()
        Close-PdsSecurityDirectory -Directory $lock.Directory
    }
}
