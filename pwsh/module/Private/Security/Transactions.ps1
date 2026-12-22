function ConvertTo-PdsSecurityTransactionContent {
    param ([Parameter(Mandatory)][psobject]$Record)
    Write-Output -NoEnumerate -InputObject ([Text.Encoding]::UTF8.GetBytes((ConvertTo-Json -InputObject $Record -Depth 100 -Compress)))
}

function Test-PdsSecurityTransactionEquality {
    param ([AllowNull()]$First, [AllowNull()]$Second)
    (ConvertTo-Json -InputObject $First -Depth 100 -Compress) -ceq (ConvertTo-Json -InputObject $Second -Depth 100 -Compress)
}

function Assert-PdsSecurityTransactionIdentity {
    param ([Parameter(Mandatory)][string]$Identity)
    if ($Identity -cnotmatch '^[A-Za-z0-9][A-Za-z0-9_.:@-]{0,159}$') { throw 'Invalid security transaction identity.' }
}

function Get-PdsSecurityTransactionStoreInternal {
    [CmdletBinding()]
    param (
        [Parameter(Mandatory)][psobject]$Directory,
        [Parameter(Mandatory)][Microsoft.Win32.SafeHandles.SafeFileHandle]$LockHandle,
        [Parameter(Mandatory)][scriptblock]$Context,
        [Parameter(Mandatory)][scriptblock]$AdapterFor,
        [scriptblock]$RecoveryContext = $Context
    )
    # The lock and adapter registry are created internally by PDS. They are
    # never provided by the plan or policy document.
    if (-not $Directory.Private -or $LockHandle.IsClosed -or $LockHandle.IsInvalid) {
        throw 'A private transaction directory and held operation lock are required.'
    }
    Assert-PdsSecurityDirectoryCurrent -Directory $Directory
    [pscustomobject]@{ Directory = $Directory; LockHandle = $LockHandle; Context = $Context; AdapterFor = $AdapterFor; RecoveryContext = $RecoveryContext }
}

function Get-PdsSecurityTransactionRecord {
    param ([Parameter(Mandatory)][psobject]$Map, [Parameter(Mandatory)][string]$Key)
    $property = $Map.PSObject.Properties[$Key]
    if ($property) { $property.Value }
}

function Set-PdsSecurityTransactionRecord {
    [CmdletBinding(SupportsShouldProcess)]
    param ([Parameter(Mandatory)][psobject]$Map, [Parameter(Mandatory)][string]$Key, [Parameter(Mandatory)][AllowNull()][psobject]$Value)
    if (-not $PSCmdlet.ShouldProcess($Key, "Update transaction ledger record")) { return }
    $property = $Map.PSObject.Properties[$Key]
    if ($null -eq $Value) {
        if ($property) { $Map.PSObject.Properties.Remove($Key) }
    }
    elseif ($property) { $property.Value = $Value }
    else { $Map | Add-Member -NotePropertyName $Key -NotePropertyValue $Value }
}

function Read-PdsSecurityTransactionLedger {
    [CmdletBinding()]
    param ([Parameter(Mandatory)][psobject]$Store)
    if ($Store.LockHandle.IsClosed -or $Store.LockHandle.IsInvalid) { throw 'The operation lock is no longer held.' }
    Assert-PdsSecurityDirectoryCurrent -Directory $Store.Directory
    $name = 'transaction-ledger.json'
    if (-not (Test-Path -LiteralPath (Join-Path $Store.Directory.Path $name))) {
        return [pscustomobject]@{ Raw = $null; Data = [pscustomobject]@{ schema_version = 1; owners = [pscustomobject]@{}; transactions = [pscustomobject]@{} } }
    }
    $raw = Read-PdsSecurityArtifact -Directory $Store.Directory -Name $name -MaxBytes 64MB
    $document = [Text.Encoding]::UTF8.GetString($raw) | ConvertFrom-Json -ErrorAction Stop
    if ($document.schema_version -ne 1 -or $document.owners -isnot [pscustomobject] -or $document.transactions -isnot [pscustomobject] -or
        @($document.PSObject.Properties).Count -ne 3) { throw 'Invalid administrative transaction ledger.' }
    foreach ($record in $document.transactions.PSObject.Properties) {
        $transaction = $record.Value
        if ($transaction.transaction_id -cne $record.Name -or $transaction.state -cnotin @('prepared', 'applying', 'verified', 'rolled_back', 'recovery_required') -or
            $transaction.journal -isnot [array] -or @($transaction.journal | Where-Object state -CNotIn @('prepared', 'applying', 'verified', 'rolled_back', 'recovery_required')).Count) {
            throw 'Invalid administrative transaction record.'
        }
    }
    foreach ($owner in $document.owners.PSObject.Properties) {
        $transaction = Get-PdsSecurityTransactionRecord -Map $document.transactions -Key $owner.Value
        if (-not $transaction -or $transaction.state -ceq 'rolled_back' -or
            -not @($transaction.journal | Where-Object { $_.resource -ceq $owner.Name -and $_.state -cin @('applying', 'verified', 'recovery_required') }).Count) {
            throw 'Invalid administrative resource ownership record.'
        }
    }
    [pscustomobject]@{ Raw = $raw; Data = $document }
}

function Save-PdsSecurityTransactionLedger {
    param ([Parameter(Mandatory)][psobject]$Store, [Parameter(Mandatory)][psobject]$Ledger)
    if ($Store.LockHandle.IsClosed -or $Store.LockHandle.IsInvalid) { throw 'The operation lock is no longer held.' }
    $content = ConvertTo-PdsSecurityTransactionContent -Record $Ledger.Data
    if ($content.Length -gt 64MB) { throw 'Administrative transaction ledger size limit reached.' }
    if ($null -eq $Ledger.Raw) {
        Write-PdsSecurityArtifact -Directory $Store.Directory -Name 'transaction-ledger.json' -Content $content
    }
    else {
        Set-PdsSecurityJournal -Directory $Store.Directory -Name 'transaction-ledger.json' -Expected $Ledger.Raw -Content $content -Confirm:$false
    }
    $Ledger.Raw = $content
}

function Update-PdsSecurityTransactionState {
    [CmdletBinding(SupportsShouldProcess)]
    param ([psobject]$Store, [psobject]$Ledger, [psobject]$Transaction, [string]$State)
    if (-not $PSCmdlet.ShouldProcess($Transaction.transaction_id, "Persist transaction journal")) { return }
    if ($State) { $Transaction.state = $State }
    $Transaction.updated_at = [DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ss.ffffffZ')
    Save-PdsSecurityTransactionLedger -Store $Store -Ledger $Ledger
}

function Assert-PdsSecurityTransactionSnapshot {
    param ([Parameter(Mandatory)][psobject]$Snapshot)
    if ($Snapshot.present -isnot [bool] -or -not $Snapshot.PSObject.Properties['value'] -or
        (-not $Snapshot.present -and $null -ne $Snapshot.value) -or ($Snapshot.PSObject.Properties['metadata'] -and $Snapshot.metadata -isnot [pscustomobject]) -or
        @($Snapshot.PSObject.Properties.Name | Where-Object { $_ -cnotin @('present', 'value', 'metadata') }).Count) {
        throw 'Invalid native action snapshot.'
    }
}

function Assert-PdsSecurityApprovedPlan {
    param ([psobject]$Store, [psobject]$Plan)
    $fields = @('schema_version', 'plan_id', 'created_at', 'host_binding', 'scope', 'policy', 'report_id', 'report_digest', 'tools', 'actions')
    if ($Plan.schema_version -ne 1 -or (($Plan.PSObject.Properties.Name | Sort-Object -CaseSensitive) -join ',') -cne (($fields | Sort-Object -CaseSensitive) -join ',') -or
        $Plan.host_binding -cnotmatch '^[a-f0-9]{64}$' -or $Plan.report_digest -cnotmatch '^[a-f0-9]{64}$' -or $Plan.scope.privilege -cne 'elevated' -or $Plan.actions -isnot [array]) {
        throw 'Invalid approved security plan.'
    }
    Assert-PdsSecurityTransactionIdentity -Identity $Plan.plan_id
    $resources = [Collections.Generic.HashSet[string]]::new([StringComparer]::Ordinal)
    $identities = [Collections.Generic.HashSet[string]]::new([StringComparer]::Ordinal)
    $actionFields = @('id', 'controls', 'resource', 'before', 'desired', 'previous_owner', 'privilege', 'side_effects', 'recovery', 'verification')
    foreach ($action in $Plan.actions) {
        if ((($action.PSObject.Properties.Name | Sort-Object -CaseSensitive) -join ',') -cne (($actionFields | Sort-Object -CaseSensitive) -join ',') -or
            $action.privilege -cne 'elevated' -or -not $action.resource -or -not $resources.Add($action.resource) -or -not $identities.Add($action.id)) {
            throw 'Invalid or duplicate typed action.'
        }
        Assert-PdsSecurityTransactionIdentity -Identity $action.id
        if ($action.previous_owner) { Assert-PdsSecurityTransactionIdentity -Identity $action.previous_owner }
        if ($action.controls -isnot [array] -or -not $action.controls.Count -or @($action.controls | Sort-Object -Unique).Count -ne $action.controls.Count) {
            throw 'Invalid typed control identity list.'
        }
        foreach ($control in $action.controls) { Assert-PdsSecurityTransactionIdentity -Identity $control }
        Assert-PdsSecurityTransactionSnapshot -Snapshot $action.before
        $adapter = & $Store.AdapterFor $action
        & ($adapter.Validate) $action | Out-Null
    }
}

function Assert-PdsSecurityTransactionContext {
    param ([psobject]$Store, [psobject]$Plan, [switch]$Restore)
    $current = if ($Restore) { & $Store.RecoveryContext } else { & $Store.Context }
    $fields = if ($Restore) { @('host_binding', 'scope') } else { @('host_binding', 'scope', 'policy', 'report_id', 'report_digest', 'tools') }
    foreach ($field in $fields) {
        if (-not $current.PSObject.Properties[$field] -or -not (Test-PdsSecurityTransactionEquality $current.$field $Plan.$field)) {
            throw 'The host, principal or approved plan binding changed.'
        }
    }
}

function Assert-PdsSecurityActionPrecondition {
    param ([psobject]$Store, [psobject]$Ledger, [psobject]$Action)
    $owner = Get-PdsSecurityTransactionRecord -Map $Ledger.Data.owners -Key $Action.resource
    if ($owner -cne $Action.previous_owner) { throw 'The approved resource owner changed.' }
    $adapter = & $Store.AdapterFor $Action
    $observed = & ($adapter.Read) $Action
    Assert-PdsSecurityTransactionSnapshot -Snapshot $observed
    if (-not (Test-PdsSecurityTransactionEquality $observed $Action.before)) { throw 'The approved native action precondition changed.' }
}

function Register-PdsSecurityPlanInternal {
    [CmdletBinding()]
    param ([psobject]$Store, [psobject]$Plan)
    Assert-PdsSecurityApprovedPlan -Store $Store -Plan $Plan
    $ledger = Read-PdsSecurityTransactionLedger -Store $Store
    if (@($ledger.Data.transactions.PSObject.Properties | Where-Object { $_.Value.state -cin @('prepared', 'applying', 'recovery_required') }).Count) {
        throw 'An earlier transaction remains unresolved.'
    }
    Assert-PdsSecurityTransactionContext -Store $Store -Plan $Plan
    foreach ($action in $Plan.actions) { Assert-PdsSecurityActionPrecondition -Store $Store -Ledger $ledger -Action $action }
    $raw = ConvertTo-PdsSecurityTransactionContent -Record $Plan
    if ($raw.Length -gt 64MB) { throw 'Approved plan exceeds its size limit.' }
    $name = "plan-$($Plan.plan_id).json"
    if (Test-Path -LiteralPath (Join-Path $Store.Directory.Path $name)) {
        $existing = Read-PdsSecurityArtifact -Directory $Store.Directory -Name $name -MaxBytes 64MB
        if ((Get-PdsSecurityByteDigest -Content $existing) -cne (Get-PdsSecurityByteDigest -Content $raw)) { throw 'The approved plan identity already has different content.' }
    }
    else { Write-PdsSecurityArtifact -Directory $Store.Directory -Name $name -Content $raw }
    Get-PdsSecurityByteDigest -Content $raw
}

function Read-PdsSecurityRegisteredPlan {
    param ([psobject]$Store, [string]$PlanId, [string]$ApprovedDigest)
    Assert-PdsSecurityTransactionIdentity -Identity $PlanId
    if ($ApprovedDigest -cnotmatch '^[a-f0-9]{64}$') { throw 'An exact approved plan digest is required.' }
    $raw = Read-PdsSecurityArtifact -Directory $Store.Directory -Name "plan-$PlanId.json" -MaxBytes 64MB
    if ((Get-PdsSecurityByteDigest -Content $raw) -cne $ApprovedDigest) { throw 'The approved digest does not match the registered plan.' }
    $plan = [Text.Encoding]::UTF8.GetString($raw) | ConvertFrom-Json -ErrorAction Stop
    Assert-PdsSecurityApprovedPlan -Store $Store -Plan $plan
    if ($plan.plan_id -cne $PlanId) { throw 'The registered plan identity changed.' }
    $plan
}

function Assert-PdsSecurityTransactionPlan {
    param ([psobject]$Transaction, [psobject]$Plan, [string]$Digest)
    if ($Transaction.schema_version -ne 1 -or $Transaction.plan_id -cne $Plan.plan_id -or $Transaction.plan_digest -cne $Digest -or
        $Transaction.host_binding -cne $Plan.host_binding -or -not (Test-PdsSecurityTransactionEquality $Transaction.scope $Plan.scope) -or
        $Transaction.journal.Count -ne $Plan.actions.Count) { throw 'The transaction journal does not match its approved plan.' }
    if (($Transaction.state -ceq 'verified' -and @($Transaction.journal | Where-Object state -CNE 'verified').Count) -or
        ($Transaction.state -ceq 'rolled_back' -and @($Transaction.journal | Where-Object state -CIn @('applying', 'verified', 'recovery_required')).Count)) {
        throw 'The transaction journal has an inconsistent terminal state.'
    }
    for ($index = 0; $index -lt $Plan.actions.Count; $index++) {
        $action = $Plan.actions[$index]
        $entry = $Transaction.journal[$index]
        if ($entry.action_id -cne $action.id -or $entry.resource -cne $action.resource -or $entry.previous_owner -cne $action.previous_owner -or
            -not (Test-PdsSecurityTransactionEquality $entry.before $action.before) -or ($entry.state -ceq 'verified' -and $null -eq $entry.after)) {
            throw 'The transaction action does not match its approved plan.'
        }
        if ($null -ne $entry.after) { Assert-PdsSecurityTransactionSnapshot -Snapshot $entry.after }
    }
}

function Restore-PdsSecurityTransactionInternal {
    param ([psobject]$Store, [psobject]$Ledger, [psobject]$Transaction, [psobject]$Plan)
    Assert-PdsSecurityTransactionContext -Store $Store -Plan $Plan -Restore
    $pending = [Collections.Generic.List[object]]::new()
    for ($index = 0; $index -lt $Plan.actions.Count; $index++) {
        $entry = $Transaction.journal[$index]
        if ($entry.state -cin @('applying', 'verified', 'recovery_required')) {
            if ((Get-PdsSecurityTransactionRecord -Map $Ledger.Data.owners -Key $entry.resource) -cne $Transaction.transaction_id) {
                throw 'A later transaction owns an affected resource.'
            }
            $pending.Add([pscustomobject]@{ Action = $Plan.actions[$index]; Entry = $entry; Expected = $null })
        }
    }
    foreach ($item in $pending) {
        $entry = $item.Entry
        $action = $item.Action
        $adapter = & $Store.AdapterFor $action
        $observed = & ($adapter.Read) $action
        Assert-PdsSecurityTransactionSnapshot -Snapshot $observed
        $interrupted = $entry.state -cin @('applying', 'recovery_required')
        if (($interrupted -and (Test-PdsSecurityTransactionEquality $observed $entry.before)) -or
            ($null -ne $entry.after -and (Test-PdsSecurityTransactionEquality $observed $entry.after)) -or
            ($interrupted -and (& ($adapter.RecognizeInterrupted) $action $Transaction.transaction_id $observed))) {
            $item.Expected = $observed
        }
        else {
            $entry.state = 'recovery_required'
            $entry.verification = 'The current native state could not be attributed to this transaction'
            Update-PdsSecurityTransactionState -Store $Store -Ledger $Ledger -Transaction $Transaction -State 'recovery_required' -Confirm:$false
            throw 'Current resource state is ambiguous; external changes were preserved.'
        }
    }
    Update-PdsSecurityTransactionState -Store $Store -Ledger $Ledger -Transaction $Transaction -State 'recovery_required' -Confirm:$false
    for ($index = $pending.Count - 1; $index -ge 0; $index--) {
        $item = $pending[$index]
        $entry = $item.Entry
        $adapter = & $Store.AdapterFor $item.Action
        Assert-PdsSecurityTransactionContext -Store $Store -Plan $Plan -Restore
        $entry.after = $item.Expected
        $entry.state = 'recovery_required'
        $entry.verification = 'Restoration prepared'
        Update-PdsSecurityTransactionState -Store $Store -Ledger $Ledger -Transaction $Transaction -Confirm:$false
        if ((Get-PdsSecurityTransactionRecord -Map $Ledger.Data.owners -Key $entry.resource) -cne $Transaction.transaction_id -or
            -not (Test-PdsSecurityTransactionEquality (& ($adapter.Read) $item.Action) $item.Expected)) { throw 'Resource changed before restoration.' }
        if (-not (Test-PdsSecurityTransactionEquality $item.Expected $entry.before)) {
            & ($adapter.Restore) $item.Action $Transaction.transaction_id $entry.before $item.Expected | Out-Null
        }
        if (-not (Test-PdsSecurityTransactionEquality (& ($adapter.Read) $item.Action) $entry.before)) { throw 'Independent restoration verification failed.' }
        $entry.state = 'rolled_back'
        $entry.verification = 'Original native state restored and verified'
        Set-PdsSecurityTransactionRecord -Map $Ledger.Data.owners -Key $entry.resource -Value $entry.previous_owner -Confirm:$false
        Update-PdsSecurityTransactionState -Store $Store -Ledger $Ledger -Transaction $Transaction -Confirm:$false
    }
    Update-PdsSecurityTransactionState -Store $Store -Ledger $Ledger -Transaction $Transaction -State 'rolled_back' -Confirm:$false
}

function Invoke-PdsSecurityPlanInternal {
    [CmdletBinding(SupportsShouldProcess)]
    param ([psobject]$Store, [string]$PlanId, [string]$ApprovedDigest)
    $ledger = Read-PdsSecurityTransactionLedger -Store $Store
    $plan = Read-PdsSecurityRegisteredPlan -Store $Store -PlanId $PlanId -ApprovedDigest $ApprovedDigest
    Assert-PdsSecurityTransactionContext -Store $Store -Plan $plan
    $prior = @($ledger.Data.transactions.PSObject.Properties | Where-Object { $_.Value.plan_id -ceq $PlanId })
    if ($prior.Count -gt 1) { throw 'Ambiguous transaction identity for the approved plan.' }
    if ($prior.Count -eq 1) {
        $transaction = $prior[0].Value
        Assert-PdsSecurityTransactionPlan -Transaction $transaction -Plan $plan -Digest $ApprovedDigest
        if ($transaction.state -ceq 'verified') {
            for ($index = 0; $index -lt $plan.actions.Count; $index++) {
                $entry = $transaction.journal[$index]
                $adapter = & $Store.AdapterFor $plan.actions[$index]
                if ((Get-PdsSecurityTransactionRecord -Map $ledger.Data.owners -Key $entry.resource) -cne $transaction.transaction_id -or
                    -not (Test-PdsSecurityTransactionEquality (& ($adapter.Read) $plan.actions[$index]) $entry.after)) { throw 'The verified transaction state changed.' }
            }
            return $transaction
        }
        if ($transaction.state -cin @('prepared', 'applying', 'recovery_required')) {
            if ($PSCmdlet.ShouldProcess($transaction.transaction_id, 'Reconcile interrupted approved plan')) {
                Restore-PdsSecurityTransactionInternal -Store $Store -Ledger $ledger -Transaction $transaction -Plan $plan
                throw 'The interrupted transaction was restored; a fresh plan is required.'
            }
            return
        }
        throw 'This plan already has a finished unsuccessful transaction.'
    }
    if (@($ledger.Data.transactions.PSObject.Properties | Where-Object { $_.Value.state -cin @('prepared', 'applying', 'recovery_required') }).Count) {
        throw 'An earlier transaction remains unresolved.'
    }
    foreach ($action in $plan.actions) { Assert-PdsSecurityActionPrecondition -Store $Store -Ledger $ledger -Action $action }
    if (-not $PSCmdlet.ShouldProcess($PlanId, 'Apply approved typed security actions')) { return }
    $timestamp = [DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ss.ffffffZ')
    $transaction = [pscustomobject]@{
        schema_version = 1; transaction_id = 'tx-' + [Guid]::NewGuid().ToString('N'); plan_id = $plan.plan_id; plan_digest = $ApprovedDigest
        host_binding = $plan.host_binding; scope = $plan.scope; state = 'prepared'; started_at = $timestamp; updated_at = $timestamp
        journal = @($plan.actions | ForEach-Object { [pscustomobject]@{ action_id = $_.id; resource = $_.resource; state = 'prepared'; before = $_.before;
                    after = $null; previous_owner = $_.previous_owner; verification = 'Prepared before mutation'
                } })
    }
    Set-PdsSecurityTransactionRecord -Map $ledger.Data.transactions -Key $transaction.transaction_id -Value $transaction -Confirm:$false
    Update-PdsSecurityTransactionState -Store $Store -Ledger $ledger -Transaction $transaction -Confirm:$false
    try {
        for ($index = 0; $index -lt $plan.actions.Count; $index++) {
            $action = $plan.actions[$index]
            $entry = $transaction.journal[$index]
            Assert-PdsSecurityTransactionContext -Store $Store -Plan $plan
            Assert-PdsSecurityActionPrecondition -Store $Store -Ledger $ledger -Action $action
            $adapter = & $Store.AdapterFor $action
            $entry.state = 'applying'
            Set-PdsSecurityTransactionRecord -Map $ledger.Data.owners -Key $action.resource -Value $transaction.transaction_id -Confirm:$false
            Update-PdsSecurityTransactionState -Store $Store -Ledger $ledger -Transaction $transaction -State 'applying' -Confirm:$false
            if (-not (& ($adapter.Satisfied) $action $action.before)) { & ($adapter.Apply) $action $transaction.transaction_id | Out-Null }
            $observed = & ($adapter.Read) $action
            Assert-PdsSecurityTransactionSnapshot -Snapshot $observed
            if (-not (& ($adapter.Satisfied) $action $observed)) { throw 'Independent native verification failed.' }
            $entry.after = $observed
            $entry.state = 'verified'
            $entry.verification = 'Independent native state verified'
            Update-PdsSecurityTransactionState -Store $Store -Ledger $ledger -Transaction $transaction -Confirm:$false
        }
    }
    catch {
        Restore-PdsSecurityTransactionInternal -Store $Store -Ledger $ledger -Transaction $transaction -Plan $plan
        throw "Transaction $($transaction.transaction_id) was restored after an action failure."
    }
    Update-PdsSecurityTransactionState -Store $Store -Ledger $ledger -Transaction $transaction -State 'verified' -Confirm:$false
    $transaction
}

function Undo-PdsSecurityPlanInternal {
    [CmdletBinding(SupportsShouldProcess)]
    param ([psobject]$Store, [string]$TransactionId)
    Assert-PdsSecurityTransactionIdentity -Identity $TransactionId
    $ledger = Read-PdsSecurityTransactionLedger -Store $Store
    $transaction = Get-PdsSecurityTransactionRecord -Map $ledger.Data.transactions -Key $TransactionId
    if (-not $transaction) { throw 'Unknown transaction identity.' }
    $plan = Read-PdsSecurityRegisteredPlan -Store $Store -PlanId $transaction.plan_id -ApprovedDigest $transaction.plan_digest
    Assert-PdsSecurityTransactionPlan -Transaction $transaction -Plan $plan -Digest $transaction.plan_digest
    Assert-PdsSecurityTransactionContext -Store $Store -Plan $plan -Restore
    if ($transaction.state -cne 'rolled_back') {
        if (-not $PSCmdlet.ShouldProcess($TransactionId, 'Restore transaction-owned native settings')) { return }
        Restore-PdsSecurityTransactionInternal -Store $Store -Ledger $ledger -Transaction $transaction -Plan $plan
    }
    $transaction
}
