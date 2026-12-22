function Read-PdsSecurityWindowsPlanEvidence {
    param ([psobject]$Directory, [psobject]$Report, [string]$Name)
    $entry = @($Report.artifacts | Where-Object path -CEQ "native/$Name")
    $raw = Read-PdsSecurityArtifact -Directory $Directory -Name $Name -MaxBytes 64MB
    if ($entry.Count -ne 1 -or $entry[0].sha256 -cne (Get-PdsSecurityByteDigest -Content $raw)) {
        throw 'The assessment evidence binding changed.'
    }
    [Text.Encoding]::UTF8.GetString($raw) | ConvertFrom-Json -ErrorAction Stop
}

function Assert-PdsSecurityWindowsPlanProviderIdentity {
    param ([psobject]$HostIdentity, [psobject]$Resolved, [psobject]$Report, [psobject]$ToolDirectory)
    if ($Report.providers.Count -ne $Resolved.policy.providers.Count) { throw 'The assessed provider inventory changed.' }
    foreach ($reference in $Resolved.policy.providers) {
        $observed = @($Report.providers | Where-Object id -CEQ $reference.id)
        if ($observed.Count -ne 1 -or $observed[0].content_digest -cne $reference.digest -or $observed[0].profile -cne $reference.profile) {
            throw 'An assessed native provider identity changed.'
        }
        if ($reference.id -ceq 'pds') {
            $catalogue = Read-PdsSecurityPolicyDocument -Path (Join-Path (Get-PdsSecurityDataDirectory) 'controls.json') -WithDigest
            if ($catalogue.Sha256 -cne $reference.digest -or $observed[0].version -cne $reference.version) { throw 'The PDS control catalogue changed.' }
        }
        elseif ($reference.id -ceq 'hardeningkitty') {
            $candidate = @(Get-PdsSecurityProfilesInternal -HostIdentity $HostIdentity | Where-Object role -CEQ $HostIdentity.role)[0].providers | Where-Object id -CEQ 'hardeningkitty'
            if ($candidate.native_content.sha256 -cne $reference.digest -or $candidate.native_content.source_release -cne $reference.version -or
                $observed[0].version -cne ($reference.version -replace '^v\.?', '')) { throw 'The selected HardeningKitty content changed.' }
            $source = Open-PdsSecurityDirectory -Path (Join-Path $ToolDirectory.Path 'hardeningkitty') -Private -AdministratorOnly
            $lists = $null
            try {
                $lists = Open-PdsSecurityDirectory -Path (Join-Path $source.Path 'lists') -Private -AdministratorOnly
                $null = Get-PdsSecuritySignedFileIdentity -Id hardeningkitty -SourcePath 'HardeningKitty.psm1' -Directory $source
                foreach ($path in @('lists/hardeningkitty_lists_manifest.psd1', 'lists/hardeningkitty_lists_manifest.psd1.p7s')) {
                    $pin = Get-PdsSecurityRepositoryFilePin -Id hardeningkitty -SourcePath $path
                    Assert-PdsSecurityReleaseContent -Pin $pin -Content (Read-PdsSecurityArtifact -Directory $lists -Name $pin.filename -MaxBytes 16MB)
                }
                foreach ($list in $candidate.native_content.lists) { $null = @(Get-PdsSecurityHardeningKittyInventory -List $list -Directory $lists) }
            }
            finally {
                if ($lists) { Close-PdsSecurityDirectory -Directory $lists }
                Close-PdsSecurityDirectory -Directory $source
            }
        }
        elseif ($reference.id -ceq 'microsoft-sct') {
            $candidate = @(Get-PdsSecurityProfilesInternal -HostIdentity $HostIdentity | Where-Object role -CEQ $HostIdentity.role)[0].providers | Where-Object id -CEQ 'microsoft-sct'
            $pin = Get-PdsSecurityMicrosoftBaselinePin -Id $candidate.native_content.source_id
            if ($pin.policy_sha256 -cne $reference.digest -or $pin.release -cne $reference.version -or $pin.release -cne $observed[0].version) {
                throw 'The selected Microsoft reference content changed.'
            }
            $source = Open-PdsSecurityDirectory -Path (Join-Path $ToolDirectory.Path 'microsoft-sct') -Private -AdministratorOnly
            try { $null = Get-PdsSecurityMicrosoftBaselineInventory -Pin $pin -Directory $source }
            finally { Close-PdsSecurityDirectory -Directory $source }
        }
        else { throw 'The assessed provider has no qualified Windows plan adapter.' }
    }
}

function Get-PdsSecurityWindowsRecoveryContext {
    param ([psobject]$Directory)
    $scope = Get-PdsSecurityScope
    if ($scope.kind -cne 'machine' -or $scope.privilege -cne 'elevated') { throw 'An elevated Windows machine scope is required.' }
    [pscustomobject]@{ host_binding = Get-PdsSecurityWindowsHostBinding -Directory $Directory; scope = $scope }
}

function Get-PdsSecurityWindowsPlanContext {
    param ([string]$ReportPath, [psobject]$Directory, [psobject]$ToolDirectory)
    if ([IO.Path]::GetFileName($ReportPath) -cne 'assessment.json') { throw 'A completed assessment report is required.' }
    $recovery = Get-PdsSecurityWindowsRecoveryContext -Directory $Directory
    $jq = Join-Path $ToolDirectory.Path (Get-PdsSecurityReleasePin -Id 'jq-windows-x64').filename
    $run = Open-PdsSecurityDirectory -Path ([IO.Path]::GetDirectoryName($ReportPath)) -Private -AdministratorOnly
    $native = $null
    try {
        $sealed = Read-PdsSecurityAssessmentReport -Path $ReportPath -JqExecutable $jq
        $report = $sealed.Report
        $hostIdentity = Get-PdsSecurityHostIdentity -Role $report.host.role -HostId $report.host.id
        if (-not (Test-PdsSecurityTransactionEquality $report.scope $recovery.scope) -or
            -not (Test-PdsSecurityTransactionEquality $report.host $hostIdentity) -or $report.pds_revision -cne (Get-PdsSecurityWindowsRuntimeRevision)) {
            throw 'The elevated machine, selected role or PDS source revision changed.'
        }
        $native = Open-PdsSecurityDirectory -Path (Join-Path $run.Path 'native') -Private -AdministratorOnly
        $binding = Read-PdsSecurityWindowsPlanEvidence -Directory $native -Report $report -Name 'host-binding.json'
        if ($binding.schema_version -ne 1 -or $binding.binding -cne $recovery.host_binding) { throw 'The private administrative host binding changed.' }
        $recordedHost = Read-PdsSecurityWindowsPlanEvidence -Directory $native -Report $report -Name 'host.json'
        if (-not (Test-PdsSecurityTransactionEquality $recordedHost $hostIdentity)) { throw 'The sealed assessment target changed.' }
        $resolved = Read-PdsSecurityWindowsPlanEvidence -Directory $native -Report $report -Name 'resolved-policy.json'
        $inputs = Read-PdsSecurityWindowsPlanEvidence -Directory $native -Report $report -Name 'policy-input-binding.json'
        if ($inputs.schema_version -ne 1 -or -not [IO.Path]::IsPathRooted($inputs.policy.path) -or -not [IO.Path]::IsPathRooted($inputs.exceptions.path)) {
            throw 'The private consumer policy references are invalid.'
        }
        $canonical = Invoke-PdsSecurityPinnedJq -Path $jq -Arguments @('-cS', '.') -InputJson ($resolved.policy | ConvertTo-Json -Depth 100 -Compress)
        if ($canonical.ExitCode -ne 0 -or $report.policy.id -cne $resolved.policy.id -or $report.policy.revision -cne $resolved.policy.revision -or
            $report.policy.digest -cne (Get-PdsSecurityByteDigest -Content ([Text.Encoding]::UTF8.GetBytes(($canonical.Output -join "`n"))))) {
            throw 'The sealed policy reference differs from the assessment.'
        }
        $current = Resolve-PdsSecurityPolicyInternal -PolicyPath $inputs.policy.path -HostPath (Join-Path $native.Path 'host.json') -JqExecutable $jq -ExceptionsPath $inputs.exceptions.path
        if (-not (Test-PdsSecurityTransactionEquality $resolved $current) -or
            (Read-PdsSecurityPolicyDocument -Path $inputs.policy.path -WithDigest).Sha256 -cne $inputs.policy.sha256 -or
            (Read-PdsSecurityPolicyDocument -Path $inputs.exceptions.path -WithDigest).Sha256 -cne $inputs.exceptions.sha256) {
            throw 'The assessed policy or exceptions are no longer current.'
        }
        Assert-PdsSecurityWindowsPlanProviderIdentity -HostIdentity $hostIdentity -Resolved $resolved -Report $report -ToolDirectory $ToolDirectory
        $digest = Get-PdsSecurityByteDigest -Content ([Text.Encoding]::UTF8.GetBytes($sealed.Content))
        if ((Get-PdsSecurityByteDigest -Content (Read-PdsSecurityArtifact -Directory $run -Name 'assessment.json' -MaxBytes 64MB)) -cne $digest) {
            throw 'The completed assessment changed after verification.'
        }
        [pscustomobject]@{
            Context = [pscustomobject]@{
                host_binding = $recovery.host_binding; scope = $recovery.scope; policy = $report.policy; report_id = $report.run_id; report_digest = $digest
                tools = @($report.providers | Select-Object id, version, content_digest)
            }
            Report  = $report
        }
    }
    finally {
        if ($native) { Close-PdsSecurityDirectory -Directory $native }
        Close-PdsSecurityDirectory -Directory $run
    }
}

function Get-PdsSecurityWindowsManualFinding {
    param ([psobject]$Report)
    # The current Windows native evidence cannot establish individual local
    # policy ownership. Every unresolved selected finding requires review.
    $Report.checks | Where-Object { $_.selected -and $null -eq $_.waiver -and $_.assessment -cnotin @('pass', 'not_applicable') } |
        Select-Object provider, id
}

function Invoke-PdsSecurityWindowsPlanOperationInternal {
    [CmdletBinding(SupportsShouldProcess)]
    param (
        [Parameter(Mandatory)][ValidateSet('plan', 'apply', 'rollback')][string]$Operation,
        [string]$ReportPath, [string]$OutputPath, [string]$PlanPath, [string]$ApprovedDigest, [string]$TransactionId
    )
    $scope = Get-PdsSecurityScope
    if ($scope.kind -cne 'machine' -or $scope.privilege -cne 'elevated') { throw [UnauthorizedAccessException]::new('Windows machine planning requires elevation.') }
    $paths = Get-PdsSecurityWindowsStorePath
    $lock = Open-PdsSecurityOperationLock -Path $paths.Lock
    $windowsState = $null
    $windowsTools = $null
    $export = $null
    try {
        $windowsState = Open-PdsSecurityDirectory -Path $paths.Transactions -Private -AdministratorOnly
        $recoveryContext = { Get-PdsSecurityWindowsRecoveryContext -Directory $windowsState }
        # No production Windows action has qualified native policy ownership.
        $adapter = { throw 'No qualified Windows automated action matches this plan.' }
        if ($Operation -ceq 'rollback') {
            $store = Get-PdsSecurityTransactionStoreInternal -Directory $windowsState -LockHandle $lock.Handle -Context $recoveryContext -AdapterFor $adapter
            if ($PSCmdlet.ShouldProcess($TransactionId, 'Restore the locally recorded transaction')) {
                Undo-PdsSecurityPlanInternal -Store $store -TransactionId $TransactionId -Confirm:$false
            }
            return
        }
        $windowsTools = Open-PdsSecurityWindowsToolStore -Elevated
        $windowsReport = $ReportPath
        if ($Operation -ceq 'apply') {
            $export = Open-PdsSecurityDirectory -Path ([IO.Path]::GetDirectoryName($PlanPath)) -Private -AdministratorOnly
            $raw = Read-PdsSecurityArtifact -Directory $export -Name ([IO.Path]::GetFileName($PlanPath)) -MaxBytes 64MB
            if ((Get-PdsSecurityByteDigest -Content $raw) -cne $ApprovedDigest) { throw 'The supplied digest does not approve the exact plan bytes.' }
            $plan = [Text.Encoding]::UTF8.GetString($raw) | ConvertFrom-Json -ErrorAction Stop
            Assert-PdsSecurityTransactionIdentity -Identity $plan.plan_id
            $reference = [Text.Encoding]::UTF8.GetString((Read-PdsSecurityArtifact -Directory $windowsState -Name "context-$($plan.plan_id).json" -MaxBytes 16KB)) | ConvertFrom-Json -ErrorAction Stop
            if ($reference.schema_version -ne 1 -or @($reference.PSObject.Properties).Count -ne 3 -or $reference.tools -cne $windowsTools.Path -or
                -not [IO.Path]::IsPathRooted($reference.report)) { throw 'The locally registered plan context changed.' }
            $windowsReport = $reference.report
        }
        $context = { (Get-PdsSecurityWindowsPlanContext -ReportPath $windowsReport -Directory $windowsState -ToolDirectory $windowsTools).Context }
        $store = Get-PdsSecurityTransactionStoreInternal -Directory $windowsState -LockHandle $lock.Handle -Context $context -AdapterFor $adapter -RecoveryContext $recoveryContext
        if ($Operation -ceq 'apply') {
            if ($PSCmdlet.ShouldProcess($plan.plan_id, 'Apply the exact reviewed plan')) {
                Invoke-PdsSecurityPlanInternal -Store $store -PlanId $plan.plan_id -ApprovedDigest $ApprovedDigest -Confirm:$false
            }
            return
        }
        $name = [IO.Path]::GetFileName($OutputPath)
        $export = Open-PdsSecurityDirectory -Path ([IO.Path]::GetDirectoryName($OutputPath)) -Private -AdministratorOnly
        Assert-PdsSecurityArtifactName -Name $name
        if (Test-Path -LiteralPath $OutputPath) { throw 'The selected plan output already exists.' }
        $prepared = Get-PdsSecurityWindowsPlanContext -ReportPath $windowsReport -Directory $windowsState -ToolDirectory $windowsTools
        $approved = [pscustomobject]@{
            schema_version = 1; plan_id = 'plan-' + [Guid]::NewGuid().ToString('N'); created_at = [DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ss.ffffffZ')
            host_binding = $prepared.Context.host_binding; scope = $prepared.Context.scope; policy = $prepared.Context.policy
            report_id = $prepared.Context.report_id; report_digest = $prepared.Context.report_digest; tools = $prepared.Context.tools; actions = @()
        }
        if ($PSCmdlet.ShouldProcess($OutputPath, 'Register and export the exact reviewed plan')) {
            $digest = Register-PdsSecurityPlanInternal -Store $store -Plan $approved
            $reference = [pscustomobject]@{ schema_version = 1; report = $windowsReport; tools = $windowsTools.Path }
            Write-PdsSecurityArtifact -Directory $windowsState -Name "context-$($approved.plan_id).json" -Content (ConvertTo-PdsSecurityTransactionContent -Record $reference)
            Write-PdsSecurityArtifact -Directory $export -Name $name -Content (ConvertTo-PdsSecurityTransactionContent -Record $approved)
            [pscustomobject]@{ plan_id = $approved.plan_id; digest = $digest; actions = 0; manual = @(Get-PdsSecurityWindowsManualFinding -Report $prepared.Report) }
        }
    }
    finally {
        foreach ($directory in @($export, $windowsTools, $windowsState)) {
            if ($directory) { Close-PdsSecurityDirectory -Directory $directory }
        }
        $lock.Handle.Dispose()
        Close-PdsSecurityDirectory -Directory $lock.Directory
    }
}
