BeforeAll {
    $script:SecurityRoot = Join-Path -Path $PSScriptRoot -ChildPath '../module/Private/Security'
    . (Join-Path $script:SecurityRoot 'Profiles.ps1')
    . (Join-Path $script:SecurityRoot 'Artifacts.ps1')
    . (Join-Path $script:SecurityRoot 'Dependencies.ps1')
    . (Join-Path $script:SecurityRoot 'WindowsControls.ps1')
    . (Join-Path $script:SecurityRoot 'HardeningKitty.ps1')
    . (Join-Path $script:SecurityRoot 'Reports.ps1')
    . (Join-Path $script:SecurityRoot 'WindowsManagement.ps1')
    . (Join-Path $script:SecurityRoot 'WindowsPolicyTools.ps1')
    . (Join-Path $script:SecurityRoot 'WindowsSctReference.ps1')
    . (Join-Path $script:SecurityRoot 'WindowsProfileMaterialization.ps1')
    . (Join-Path $script:SecurityRoot 'WindowsAssessment.ps1')
    . (Join-Path $script:SecurityRoot 'Transactions.ps1')
    . (Join-Path $script:SecurityRoot 'WindowsStore.ps1')
    . (Join-Path $script:SecurityRoot 'WindowsOperations.ps1')
    . (Join-Path $script:SecurityRoot 'WindowsRemediation.ps1')
    . (Join-Path $script:SecurityRoot 'WindowsProcessAuditAction.ps1')
    . (Join-Path $script:SecurityRoot 'WindowsInactivityAction.ps1')
}

Describe 'PDS Microsoft security baseline reference inventory' {
    It 'retains exact control and extension identities and rejects duplicate or unsafe XML' {
        $settings = '<ComputerConfig><Key>SOFTWARE\Policies\Fixture</Key><Value>Setting</Value><RegType>DWORD</RegType><RegData>1</RegData><SourceFile>fixture.pol</SourceFile><PolicyName>Fixture Machine</PolicyName></ComputerConfig>'
        $extension = '<CSE-Machine><GUID>{00000000-0000-0000-0000-000000000001}</GUID><Name>Fixture Extension</Name></CSE-Machine>'
        $raw = [Text.Encoding]::UTF8.GetBytes("<PolicyRules>$settings$extension</PolicyRules>")
        $pin = [pscustomobject]@{
            release = 'fixture'; archive_sha256 = 'a' * 64; policy_bytes = $raw.Length; policy_sha256 = Get-PdsSecurityByteDigest -Content $raw
            rule_count = 1; extension_count = 1; type_counts = [pscustomobject]@{ ComputerConfig = 1; 'CSE-Machine' = 1 }; policy_counts = [pscustomobject]@{ 'Fixture Machine' = 1 }; section_counts = [pscustomobject]@{}
        }
        $inventory = ConvertFrom-PdsSecurityMicrosoftPolicyRuleSet -Content $raw -Pin $pin
        $inventory.rules.Count | Should -Be 1
        $inventory.rules[0].scope | Should -Be 'machine'
        $inventory.rules[0].id | Should -Match '^sct-[a-f0-9]{64}$'
        $inventory.extensions.Count | Should -Be 1
        foreach ($invalid in @("<PolicyRules>$settings$settings$extension</PolicyRules>", '<!DOCTYPE PolicyRules [<!ENTITY fixture "data">]><PolicyRules>&fixture;</PolicyRules>')) {
            $bytes = [Text.Encoding]::UTF8.GetBytes($invalid)
            $pin.policy_bytes = $bytes.Length
            $pin.policy_sha256 = Get-PdsSecurityByteDigest -Content $bytes
            { ConvertFrom-PdsSecurityMicrosoftPolicyRuleSet -Content $bytes -Pin $pin } | Should -Throw
        }
    }

    It 'preserves exact source mismatch for stricter PDS controls and unselected policy groups' {
        Mock Get-PdsSecurityInactivityState { [pscustomobject]@{ present = $true; value = 300; kind = 'DWord' } }
        Mock Get-PdsSecurityProcessCreationAuditMask { 3 }
        $policy = 'MSFT Windows Server 2022 - Member Server'
        $inactivity = [pscustomobject]@{ kind = 'SecurityTemplate'; policy = $policy; setting = [pscustomobject]@{ section = 'Registry Values'; line = 'MACHINE\Software\Microsoft\Windows\CurrentVersion\Policies\System\InactivityTimeoutSecs=4,900' } }
        $process = [pscustomobject]@{ kind = 'AuditSubcategory'; policy = $policy; setting = [pscustomobject]@{ guid = '{0cce922b-69ae-11d9-bed3-505054503030}'; setting = '1' } }
        (Get-PdsSecurityMicrosoftBaselineObservation -Rule $inactivity -SelectedPolicy @($policy)).assessment | Should -Be 'fail'
        (Get-PdsSecurityMicrosoftBaselineObservation -Rule $process -SelectedPolicy @($policy)).assessment | Should -Be 'fail'
        (Get-PdsSecurityMicrosoftBaselineObservation -Rule $process -SelectedPolicy @('Different Role')).assessment | Should -Be 'not_checked'
        $user = [pscustomobject]@{ kind = 'UserConfig'; policy = $policy; setting = [pscustomobject]@{} }
        (Get-PdsSecurityMicrosoftBaselineObservation -Rule $user -SelectedPolicy @($policy)).assessment | Should -Be 'not_checked'
    }

    It 'materializes the exact required member-server selection while retaining excluded reference identities' {
        $pin = [pscustomobject]@{ release = '2022'; policy_sha256 = 'a' * 64 }
        $script:SctMaterializationPin = $pin
        $script:SctMaterializationInventory = [pscustomobject]@{ rules = @(
                [pscustomobject]@{ id = 'sct-member'; policy = 'MSFT Windows Server 2022 - Member Server' },
                [pscustomobject]@{ id = 'sct-domain'; policy = 'MSFT Windows Server 2022 - Domain Controller' })
        }
        Mock Get-PdsSecurityMicrosoftBaselinePin { $script:SctMaterializationPin }
        Mock Open-PdsSecurityDirectory { [pscustomobject]@{ Path = 'fixture'; AdministratorOnly = $false } }
        Mock Close-PdsSecurityDirectory {}
        Mock Get-PdsSecurityMicrosoftBaselineInventory { $script:SctMaterializationInventory }
        Mock Invoke-PdsSecurityPinnedJq { [pscustomobject]@{ ExitCode = 0; Output = @('{"canonical":"fixture"}') } }
        $identity = [pscustomobject]@{ id = 'fixture'; family = 'windows'; release = '2022'; architecture = 'x64'; edition = 'Standard Desktop Experience'; role = 'server' }
        $candidate = [pscustomobject]@{ id = 'windows-fixture-server'; role = 'server'; providers = @([pscustomobject]@{ id = 'microsoft-sct'; profile = 'edition-release-matched'; native_content = [pscustomobject]@{ source_id = 'microsoft-sct-2022'; sha256 = $pin.policy_sha256; source_release = $pin.release } }) }
        $policy = Get-PdsSecurityWindowsMaterializedPolicy -HostIdentity $identity -ProfileCandidate $candidate -Tools ([pscustomobject]@{ Path = $TestDrive; AdministratorOnly = $false }) -JqExecutable 'fixture'
        $policy.revision | Should -Match '^sha256-[a-f0-9]{64}$'
        $policy.providers[0].digest | Should -BeExactly $pin.policy_sha256
        $policy.rules.Count | Should -Be 2
        $policy.rules[0].id | Should -Be 'sct-member'
        $policy.rules[0].selected | Should -BeTrue
        $policy.rules[0].required | Should -BeTrue
        $policy.rules[1].id | Should -Be 'sct-domain'
        $policy.rules[1].selected | Should -BeFalse
        $policy.rules[1].required | Should -BeFalse
    }

    It 'reads only the explicitly selected loaded native user profile under a distinct operator token' -Skip:(-not $IsWindows -or $env:PDS_SECURITY_NATIVE_LOCAL_POLICY -ne '1') {
        $operator = [Security.Principal.WindowsIdentity]::GetCurrent()
        $fixtureId = [Guid]::NewGuid().ToString('N').Substring(0, 10)
        $name = 'PdsSct' + $fixtureId
        $relativeKey = "Software\PDS-SCT-$fixtureId"
        $password = [Security.SecureString]::new()
        foreach ($character in ([Guid]::NewGuid().ToString('N') + '!Az9').ToCharArray()) { $password.AppendChar($character) }
        $password.MakeReadOnly()
        $account = $null
        $taskName = "PDS-Security-Fixture-$fixtureId"
        $registered = $false
        $registryPath = $null
        try {
            # The account and registry value are unique to this disposable hosted VM.
            $account = New-LocalUser -Name $name -Password $password -Description 'Disposable PDS native scope fixture' -ErrorAction Stop
            $sid = $account.SID.Value
            $sid | Should -Not -BeExactly $operator.User.Value
            $group = Get-LocalGroup -SID ([Security.Principal.SecurityIdentifier]::new('S-1-5-32-545')) -ErrorAction Stop
            if ($sid -notin @((Get-LocalGroupMember -Group $group -ErrorAction Stop).SID.Value)) {
                Add-LocalGroupMember -Group $group -Member $account -ErrorAction Stop
            }
            $registryPath = "Registry::HKEY_USERS\$sid\$relativeKey"
            $childScript = @'
$ErrorActionPreference = 'Stop'
$path = 'HKCU:\REPLACE_FIXTURE_KEY'
try {
    $null = New-Item -Path $path -Force
    $null = New-ItemProperty -LiteralPath $path -Name 'Fixture' -PropertyType DWord -Value 42 -Force
    for ($index = 0; $index -lt 240; $index++) {
        if ((Get-ItemProperty -LiteralPath $path -ErrorAction SilentlyContinue).PSObject.Properties['Stop']) { break }
        Start-Sleep -Milliseconds 250
    }
}
finally {
    if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path -Recurse -Force }
}
'@
            $childScript = $childScript.Replace('REPLACE_FIXTURE_KEY', $relativeKey)
            $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($childScript))
            # This hosted-runner fixture has no interactive desktop. Use an on-demand,
            # limited task with no trigger and tear it down in the test's finally block.
            $action = New-ScheduledTaskAction -Execute (Join-Path ([Environment]::GetFolderPath('System')) 'WindowsPowerShell\v1.0\powershell.exe') -Argument "-NoLogo -NoProfile -NonInteractive -EncodedCommand $encoded"
            $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Minutes 2)
            $temporaryCredential = [Management.Automation.PSCredential]::new("$env:COMPUTERNAME\$name", $password)
            $null = Register-ScheduledTask -TaskName $taskName -Action $action -Settings $settings -User $temporaryCredential.UserName -Password ($temporaryCredential.GetNetworkCredential().Password) -RunLevel Limited -ErrorAction Stop
            $registered = $true
            $temporaryCredential = $null
            Start-ScheduledTask -TaskName $taskName -ErrorAction Stop
            for ($attempt = 0; $attempt -lt 120 -and -not (Test-Path -LiteralPath $registryPath); $attempt++) {
                Start-Sleep -Milliseconds 250
            }
            if (-not (Test-Path -LiteralPath $registryPath)) {
                $taskInfo = Get-ScheduledTaskInfo -TaskName $taskName -ErrorAction Stop
                throw "The controlled ordinary-user fixture did not load its profile (task result $($taskInfo.LastTaskResult))."
            }
            Test-Path -LiteralPath $registryPath | Should -BeTrue
            $scope = Get-PdsSecurityScope -TargetUser $sid
            $scope.kind | Should -Be 'user'
            $scope.privilege | Should -Be 'elevated'
            $scope.principal.id | Should -BeExactly $sid
            $scope.principal.record | Should -Match '^[a-f0-9]{64}$'
            $rule = [pscustomobject]@{ kind = 'UserConfig'; policy = 'User Fixture'; setting = [pscustomobject]@{ key = $relativeKey; value = 'Fixture'; type = 'REG_DWORD'; data = '42' } }
            (Get-PdsSecurityMicrosoftBaselineObservation -Rule $rule -SelectedPolicy 'User Fixture').assessment | Should -Be 'not_checked'
            $observed = Get-PdsSecurityMicrosoftBaselineObservation -Rule $rule -SelectedPolicy 'User Fixture' -TargetSid $scope.principal.id
            $observed.assessment | Should -Be 'pass'
            $observed.observed | Should -Be 42
            Test-Path -LiteralPath "HKCU:\$relativeKey" | Should -BeFalse
            (ConvertTo-Json -InputObject (Get-PdsSecurityScope -TargetUser $sid) -Depth 10 -Compress) | Should -BeExactly (ConvertTo-Json -InputObject $scope -Depth 10 -Compress)
        }
        finally {
            try {
                if ($registered) {
                    try {
                        if ($registryPath -and (Test-Path -LiteralPath $registryPath)) {
                            $null = New-ItemProperty -LiteralPath $registryPath -Name 'Stop' -PropertyType DWord -Value 1 -Force -ErrorAction SilentlyContinue
                        }
                        for ($attempt = 0; $attempt -lt 40; $attempt++) {
                            if ((Get-ScheduledTask -TaskName $taskName -ErrorAction Stop).State -ne 'Running') { break }
                            Start-Sleep -Milliseconds 250
                        }
                        if ((Get-ScheduledTask -TaskName $taskName -ErrorAction Stop).State -eq 'Running') { Stop-ScheduledTask -TaskName $taskName -ErrorAction Stop }
                    }
                    finally {
                        Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction Stop
                        if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) { throw 'The disposable user fixture task was not removed.' }
                    }
                }
                if ($account) {
                    try {
                        $ownedProfile = $null
                        for ($attempt = 0; $attempt -lt 60; $attempt++) {
                            $ownedProfile = Get-CimInstance -ClassName Win32_UserProfile -Filter "SID='$($account.SID.Value)'" -ErrorAction Stop
                            if (-not $ownedProfile -or -not $ownedProfile.Loaded) { break }
                            Start-Sleep -Milliseconds 250
                        }
                        if ($ownedProfile -and $ownedProfile.Loaded) { throw 'The disposable user profile did not unload.' }
                        if ($ownedProfile) { Remove-CimInstance -InputObject $ownedProfile -Confirm:$false -ErrorAction Stop }
                    }
                    finally {
                        Remove-LocalUser -SID $account.SID -Confirm:$false -ErrorAction Stop
                        if (Get-LocalUser -SID $account.SID -ErrorAction SilentlyContinue) { throw 'The disposable user account was not removed.' }
                    }
                }
            }
            finally {
                $password.Dispose()
                $operator.Dispose()
            }
        }
    }

    It 'verifies and reuses the three publisher reference archives without changing native host state' -Skip:(-not $IsWindows -or $env:PDS_SECURITY_NATIVE_LOCAL_POLICY -ne '1') {
        $initial = Get-PdsSecurityWindowsControlEvidence
        $sourceDirectory = Get-PdsSecurityDataDirectory
        $parent = Open-PdsSecurityDirectory -Path $TestDrive -Private
        $online = $null
        $offline = $null
        $data = $null
        try {
            # GitHub checkout ownership is not necessarily the private native
            # trust boundary. Stage exact package data using the existing fixture convention.
            $data = New-PdsSecurityRunDirectory -Directory $parent -Name 'sct-reference-data'
            foreach ($name in @('source-lock.json', 'windows-baseline-sources.json')) {
                Write-PdsSecurityArtifact -Directory $data -Name $name -Content ([IO.File]::ReadAllBytes((Join-Path $sourceDirectory $name)))
            }
            $script:SecuritySctFixtureData = $data.Path
            Mock Get-PdsSecurityDataDirectory { $script:SecuritySctFixtureData }
            $online = New-PdsSecurityRunDirectory -Directory $parent -Name 'sct-reference-online'
            $offline = New-PdsSecurityRunDirectory -Directory $parent -Name 'sct-reference-offline'
            foreach ($id in @('microsoft-sct-25h2', 'microsoft-sct-2022', 'microsoft-sct-2025')) {
                $pin = Get-PdsSecurityMicrosoftBaselinePin -Id $id
                $null = Initialize-PdsSecurityMicrosoftBaselineReference -Pin $pin -Directory $online -WhatIf
                Test-Path -LiteralPath (Join-Path $online.Path $pin.filename) | Should -BeFalse
                $reference = Initialize-PdsSecurityMicrosoftBaselineReference -Pin $pin -Directory $online -Confirm:$false
                $reference.rules.Count | Should -Be $pin.rule_count
                $reference.extensions.Count | Should -Be $pin.extension_count
                @($reference.rules.id | Sort-Object -Unique).Count | Should -Be $pin.rule_count
                $copy = Initialize-PdsSecurityMicrosoftBaselineReference -Pin $pin -Directory $offline -OfflineDirectory $online.Path -Confirm:$false
                ($copy.rules.id -join ',') | Should -BeExactly ($reference.rules.id -join ',')
                Write-Host "Verified $id with $($reference.rules.Count) reference settings and $($reference.extensions.Count) extension records."
                $build = (Get-PdsSecurityWindowsHostInfo).OperatingSystem.BuildNumber
                if (($id -ceq 'microsoft-sct-2022' -and $build -eq '20348') -or ($id -ceq 'microsoft-sct-2025' -and $build -eq '26100')) {
                    $evidence = New-PdsSecurityRunDirectory -Directory $parent -Name 'sct-native-observations'
                    try {
                        $candidate = [pscustomobject]@{ profile = 'edition-release-matched'; native_content = [pscustomobject]@{ source_id = $id; sha256 = $pin.policy_sha256;
                                source_release = $pin.release; inventory_count = $pin.rule_count
                            }
                        }
                        $provider = Get-PdsSecurityMicrosoftBaselineProvider -Source $online -Candidate $candidate -Directory $evidence -Role server
                        $provider.checks.Count | Should -Be $pin.rule_count
                        $provider.coverage | Should -Be 'partial'
                        $provider.outcome | Should -Be 'incomplete'
                        $selected = @(Get-PdsSecurityMicrosoftBaselinePolicyName -Pin $pin -Role server)
                        $inactivity = @($reference.rules | Where-Object { $_.policy -cin $selected -and $_.kind -ceq 'SecurityTemplate' -and $_.setting.line -like '*InactivityTimeoutSecs=*' })
                        $process = @($reference.rules | Where-Object { $_.policy -cin $selected -and $_.kind -ceq 'AuditSubcategory' -and $_.setting.guid -eq '{0CCE922B-69AE-11D9-BED3-505054503030}' })
                        $inactivity.Count | Should -Be 1
                        $process.Count | Should -Be 1
                        $processCheck = $provider.checks | Where-Object id -CEQ $process[0].id
                        $processCheck.observed | Should -Be (Get-PdsSecurityProcessCreationAuditMask)
                        $processCheck.assessment | Should -Be $(if ($processCheck.observed -eq 1) { 'pass' } else { 'fail' })
                        $inactivityCheck = $provider.checks | Where-Object id -CEQ $inactivity[0].id
                        if ($initial.native.inactivity.present -and $initial.native.inactivity.kind -ceq 'DWord') {
                            $inactivityCheck.observed | Should -Be $initial.native.inactivity.value
                        }
                        else { $inactivityCheck.assessment | Should -Be 'not_checked' }
                        @($provider.checks | Where-Object remediation -CNE 'manual').Count | Should -Be 0
                    }
                    finally { Close-PdsSecurityDirectory -Directory $evidence }
                }
            }
        }
        finally {
            foreach ($directory in @($offline, $online, $data, $parent)) {
                if ($directory) { Close-PdsSecurityDirectory -Directory $directory }
            }
        }
        (Get-PdsSecurityWindowsControlEvidence).native | ConvertTo-Json -Depth 20 -Compress | Should -BeExactly ($initial.native | ConvertTo-Json -Depth 20 -Compress)
    }
}

Describe 'PDS independent Windows control assessment' {
    It 'preserves individual effective outcomes and successful plus failed event auditing' {
        Mock Get-PdsSecurityInactivityState { [pscustomobject]@{ present = $true; value = 300; kind = 'DWord' } }
        Mock Get-PdsSecurityFirewallProfileState {
            [pscustomobject]@{ name = 'Domain'; enabled = $true }
            [pscustomobject]@{ name = 'Private'; enabled = $true }
            [pscustomobject]@{ name = 'Public'; enabled = $false }
        }
        Mock Get-PdsSecurityProcessCreationAuditMask { 3 }
        $result = Get-PdsSecurityWindowsControlEvidence
        $result.checks.Count | Should -Be 3
        $result.checks[0].assessment | Should -Be 'pass'
        $result.checks[0].observed | Should -Be 300
        $result.checks[1].assessment | Should -Be 'fail'
        $result.checks[2].assessment | Should -Be 'pass'
        $result.native.process_creation.failure | Should -BeTrue
        $result.checks[0].remediation | Should -Be 'manual'
        $result.checks[1].remediation | Should -Be 'manual'
    }

    It 'preserves evidence for unaffected controls when one native read fails' {
        Mock Get-PdsSecurityInactivityState { [pscustomobject]@{ present = $false; value = $null; kind = $null } }
        Mock Get-PdsSecurityFirewallProfileState { throw 'inaccessible firewall policy' }
        Mock Get-PdsSecurityProcessCreationAuditMask { 2 }
        $result = Get-PdsSecurityWindowsControlEvidence
        $result.checks[0].assessment | Should -Be 'fail'
        $result.checks[0].observed | Should -BeNullOrEmpty
        $result.checks[1].assessment | Should -Be 'error'
        $result.checks[2].assessment | Should -Be 'fail'
        $result.native.process_creation.failure | Should -BeTrue
    }

    It 'compiles the native read-only audit policy interface without executing it' {
        if (-not ('Pds.Security.NativeAuditPolicy' -as [type])) {
            Add-Type -Path (Join-Path $script:SecurityRoot 'NativeAuditPolicy.cs') -ErrorAction Stop
        }
        ('Pds.Security.NativeAuditPolicy' -as [type]) | Should -Not -BeNullOrEmpty
    }

    It 'observes the actual registry, effective firewall and local system audit policy without changing them' -Skip:(-not $IsWindows) {
        $result = Get-PdsSecurityWindowsControlEvidence
        $registry = Get-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System' -ErrorAction Stop
        $property = $registry.PSObject.Properties['InactivityTimeoutSecs']
        $result.native.inactivity.present | Should -Be ([bool]$property)
        if ($property) { $result.native.inactivity.value | Should -Be $property.Value }
        $profiles = @(NetSecurity\Get-NetFirewallProfile -PolicyStore ActiveStore -ErrorAction Stop)
        $result.native.firewall.Count | Should -Be 3
        foreach ($firewallProfile in $profiles) {
            ($result.native.firewall | Where-Object name -EQ $firewallProfile.Name).enabled | Should -Be ([string]$firewallProfile.Enabled -eq 'True')
        }
        $auditpol = Join-Path ([Environment]::GetFolderPath('System')) 'auditpol.exe'
        $auditPath = Join-Path $TestDrive 'native-audit-policy.csv'
        & $auditpol /backup "/file:$auditPath" | Out-Null
        $LASTEXITCODE | Should -Be 0
        $audit = @(Import-Csv -LiteralPath $auditPath | Where-Object { $_.'Policy Target' -eq 'System' -and $_.'Subcategory GUID' -eq '{0CCE922B-69AE-11D9-BED3-505054503030}' })
        $audit.Count | Should -Be 1
        $audit[0].'Setting Value' | Should -Match '^[0-4]$'
        $result.native.process_creation.success | Should -Be (([int]$audit[0].'Setting Value' -band 1) -ne 0)
        $result.native.process_creation.failure | Should -Be (([int]$audit[0].'Setting Value' -band 2) -ne 0)
        @($result.checks | Where-Object assessment -EQ 'error').Count | Should -Be 0
    }
}

Describe 'PDS security artifact boundaries' {
    It 'refuses unsafe names and preserves names confined to the run directory' {
        { Assert-PdsSecurityArtifactName -Name '../outside' } | Should -Throw
        { Assert-PdsSecurityArtifactName -Name 'C:\outside' } | Should -Throw
        { Assert-PdsSecurityArtifactName -Name 'report.json:stream' } | Should -Throw
        { Assert-PdsSecurityArtifactName -Name 'NUL.txt' } | Should -Throw
        { Assert-PdsSecurityArtifactName -Name 'report.json' } | Should -Not -Throw
    }

    It 'can compile the Windows path identity primitives without calling native APIs' {
        Initialize-PdsSecurityNativePath
        ('Pds.Security.NativePath' -as [type]) | Should -Not -BeNullOrEmpty
    }

    It 'creates new private run files and refuses to replace an unrelated artifact' -Skip:(-not $IsWindows) {
        $directory = Open-PdsSecurityDirectory -Path $TestDrive -Private
        try {
            $run = New-PdsSecurityRunDirectory -Directory $directory -Name 'run-1'
            try {
                $original = [Text.Encoding]::UTF8.GetBytes('original')
                Write-PdsSecurityArtifact -Directory $run -Name 'report.json' -Content $original
                Write-PdsSecurityArtifact -Directory $run -Name 'empty.txt' -Content ([byte[]]@())
                (Read-PdsSecurityArtifact -Directory $run -Name 'empty.txt').Length | Should -Be 0
                [Text.Encoding]::UTF8.GetString((Read-PdsSecurityArtifact -Directory $run -Name 'report.json')) | Should -Be 'original'
                { Write-PdsSecurityArtifact -Directory $run -Name 'report.json' -Content ([byte[]](9)) } | Should -Throw
                [Text.Encoding]::UTF8.GetString((Read-PdsSecurityArtifact -Directory $run -Name 'report.json')) | Should -Be 'original'
                $changed = [Text.Encoding]::UTF8.GetBytes('verified')
                Set-PdsSecurityJournal -Directory $run -Name 'report.json' -Expected $original -Content $changed -Confirm:$false
                { Set-PdsSecurityJournal -Directory $run -Name 'report.json' -Expected $original -Content ([byte[]](9)) -Confirm:$false } | Should -Throw
                [Text.Encoding]::UTF8.GetString((Read-PdsSecurityArtifact -Directory $run -Name 'report.json')) | Should -Be 'verified'
                { New-PdsSecurityRunDirectory -Directory $directory -Name 'run-1' } | Should -Throw
            }
            finally {
                Close-PdsSecurityDirectory -Directory $run
            }
        }
        finally {
            Close-PdsSecurityDirectory -Directory $directory
        }
    }

    It 'refuses a linked input and enforces exclusive native lock sharing' -Skip:(-not $IsWindows) {
        $directory = Open-PdsSecurityDirectory -Path $TestDrive -Private
        try {
            Write-PdsSecurityArtifact -Directory $directory -Name 'sentinel.json' -Content ([byte[]](1, 2))
            $sentinel = Join-Path $directory.Path 'sentinel.json'
            $link = Join-Path $directory.Path 'link.json'
            New-Item -ItemType HardLink -Path $link -Target $sentinel -ErrorAction Stop | Out-Null
            { Read-PdsSecurityArtifact -Directory $directory -Name 'link.json' } | Should -Throw
            { Write-PdsSecurityArtifact -Directory $directory -Name 'link.json' -Content ([byte[]](9)) } | Should -Throw
            [IO.File]::ReadAllBytes($sentinel) | Should -Be @(1, 2)
            Write-PdsSecurityArtifact -Directory $directory -Name 'operation.lock' -Content ([byte[]](0))
            $lockPath = Join-Path $directory.Path 'operation.lock'
            $handle = [Pds.Security.NativePath]::OpenInput($lockPath, $true)
            try {
                { [Pds.Security.NativePath]::OpenInput($lockPath, $true) } | Should -Throw
            }
            finally {
                $handle.Dispose()
            }
            $released = [Pds.Security.NativePath]::OpenInput($lockPath, $true)
            $released.Dispose()
        }
        finally {
            Close-PdsSecurityDirectory -Directory $directory
        }
    }
}

Describe 'PDS security release pins' {
    It 'checks complete release data against the published SHA-256' {
        $fixture = [Text.Encoding]::UTF8.GetBytes('verified fixture bytes')
        $pin = [pscustomobject]@{
            id     = 'fixture'
            sha256 = '3ef993776411f75268188669a50e9192517feec13436b90e97802c0f4f5e299a'
        }
        { Assert-PdsSecurityReleaseContent -Pin $pin -Content $fixture } | Should -Not -Throw
        { Assert-PdsSecurityReleaseContent -Pin $pin -Content ([byte[]](9)) } | Should -Throw
        $pin | Add-Member -NotePropertyName blob -NotePropertyValue 'cc42615a19da2f7adb9cf5e4ce35052498450963'
        { Assert-PdsSecurityReleaseContent -Pin $pin -Content $fixture } | Should -Not -Throw
        $pin.blob = 'a' * 40
        { Assert-PdsSecurityReleaseContent -Pin $pin -Content $fixture } | Should -Throw
        $pin.sha256 = 'invalid'
        { Assert-PdsSecurityReleaseContent -Pin $pin -Content $fixture } | Should -Throw
    }

    It 'stages verified offline release bytes and refuses a substituted artifact' -Skip:(-not $IsWindows) {
        Mock Get-PdsSecurityReleasePin {
            [pscustomobject]@{
                id = 'fixture'; release = 'v1.0.0'; filename = 'fixture.exe'
                sha256 = '3ef993776411f75268188669a50e9192517feec13436b90e97802c0f4f5e299a'
            }
        }
        $directory = Open-PdsSecurityDirectory -Path $TestDrive -Private
        try {
            $offline = New-PdsSecurityRunDirectory -Directory $directory -Name 'offline'
            $destination = New-PdsSecurityRunDirectory -Directory $directory -Name 'destination'
            try {
                $wrong = [Text.Encoding]::UTF8.GetBytes('wrong')
                $verified = [Text.Encoding]::UTF8.GetBytes('verified fixture bytes')
                Write-PdsSecurityArtifact -Directory $offline -Name 'fixture.exe' -Content $wrong
                { Read-PdsSecurityArtifact -Directory $offline -Name 'fixture.exe' -MaxBytes 1 } | Should -Throw
                { Save-PdsSecurityReleaseAsset -Id fixture -Destination $destination -OfflineDirectory $offline.Path -Confirm:$false } | Should -Throw
                Test-Path -LiteralPath (Join-Path $destination.Path 'fixture.exe') | Should -BeFalse
                Set-PdsSecurityJournal -Directory $offline -Name 'fixture.exe' -Expected $wrong -Content $verified -Confirm:$false
                Save-PdsSecurityReleaseAsset -Id fixture -Destination $destination -OfflineDirectory $offline.Path -WhatIf
                Test-Path -LiteralPath (Join-Path $destination.Path 'fixture.exe') | Should -BeFalse
                Save-PdsSecurityReleaseAsset -Id fixture -Destination $destination -OfflineDirectory $offline.Path -Confirm:$false | Should -Be 'fixture.exe'
                [Text.Encoding]::UTF8.GetString((Read-PdsSecurityArtifact -Directory $destination -Name 'fixture.exe')) | Should -Be 'verified fixture bytes'
                { Save-PdsSecurityReleaseAsset -Id fixture -Destination $destination -OfflineDirectory $offline.Path -Confirm:$false } | Should -Throw
                Mock Get-PdsSecurityRepositoryFilePin {
                    [pscustomobject]@{
                        id = 'fixture'; release = 'v1.0.0'; filename = 'fixture.exe'; source = 'github-raw'
                        sha256 = '3ef993776411f75268188669a50e9192517feec13436b90e97802c0f4f5e299a'
                        blob   = 'cc42615a19da2f7adb9cf5e4ce35052498450963'
                    }
                }
                $repository = New-PdsSecurityRunDirectory -Directory $directory -Name 'repository'
                try {
                    Save-PdsSecurityReleaseAsset -Id fixture -SourcePath 'lists/fixture.exe' -Destination $repository -OfflineDirectory $offline.Path -Confirm:$false | Should -Be 'fixture.exe'
                    [Text.Encoding]::UTF8.GetString((Read-PdsSecurityArtifact -Directory $repository -Name 'fixture.exe')) | Should -Be 'verified fixture bytes'
                }
                finally { Close-PdsSecurityDirectory -Directory $repository }
            }
            finally {
                Close-PdsSecurityDirectory -Directory $destination
                Close-PdsSecurityDirectory -Directory $offline
            }
        }
        finally { Close-PdsSecurityDirectory -Directory $directory }
    }

    It 'qualifies the signed HardeningKitty source without importing it' -Skip:(-not $IsWindows) {
        $source = Join-Path (Get-PdsSecurityDataDirectory) 'source-lock.json'
        $directory = Open-PdsSecurityDirectory -Path $TestDrive -Private
        try {
            $data = New-PdsSecurityRunDirectory -Directory $directory -Name 'signature-data'
            $online = New-PdsSecurityRunDirectory -Directory $directory -Name 'signed-online'
            $offline = New-PdsSecurityRunDirectory -Directory $directory -Name 'signed-offline'
            $substituted = New-PdsSecurityRunDirectory -Directory $directory -Name 'substituted'
            try {
                Write-PdsSecurityArtifact -Directory $data -Name 'source-lock.json' -Content ([IO.File]::ReadAllBytes($source))
                $script:SecuritySignatureFixtureData = $data.Path
                Mock Get-PdsSecurityDataDirectory { $script:SecuritySignatureFixtureData }
                $pin = Get-PdsSecurityRepositoryFilePin -Id 'hardeningkitty' -SourcePath 'HardeningKitty.psm1'
                $pin.authenticode_sha256 | Should -Be 'd0f6f502e11340663aeee38d9ca6f5286857b550767574036b5082517b7ad919'
                $name = Save-PdsSecurityReleaseAsset -Id 'hardeningkitty' -SourcePath 'HardeningKitty.psm1' -Destination $online -Confirm:$false
                $proof = Get-PdsSecuritySignedFileIdentity -Id 'hardeningkitty' -SourcePath 'HardeningKitty.psm1' -Directory $online
                $proof.status | Should -Be 'Valid'
                $proof.signer_sha256 | Should -Be $pin.authenticode_sha256
                $proof.content_sha256 | Should -Be $pin.sha256
                Save-PdsSecurityReleaseAsset -Id 'hardeningkitty' -SourcePath 'HardeningKitty.psm1' -Destination $offline -OfflineDirectory $online.Path -Confirm:$false | Should -Be $name
                (Get-PdsSecuritySignedFileIdentity -Id 'hardeningkitty' -SourcePath 'HardeningKitty.psm1' -Directory $offline).signer_sha256 | Should -Be $pin.authenticode_sha256
                Write-PdsSecurityArtifact -Directory $substituted -Name $name -Content ([byte[]](9))
                { Get-PdsSecuritySignedFileIdentity -Id 'hardeningkitty' -SourcePath 'HardeningKitty.psm1' -Directory $substituted } | Should -Throw
                { Get-PdsSecuritySignedFileIdentity -Id 'hardeningkitty' -SourcePath 'HardeningKitty.psd1' -Directory $online } | Should -Throw
                Get-Module HardeningKitty | Should -BeNullOrEmpty
            }
            finally {
                Close-PdsSecurityDirectory -Directory $substituted
                Close-PdsSecurityDirectory -Directory $offline
                Close-PdsSecurityDirectory -Directory $online
                Close-PdsSecurityDirectory -Directory $data
            }
        }
        finally { Close-PdsSecurityDirectory -Directory $directory }
    }

    It 'preserves scope and distinct settings when HardeningKitty repeats a native rule ID' {
        $header = 'ID,Category,Name,Method,MethodArgument,RegistryPath,RegistryItem,RegistryPathIntune,RegistryPathDCP,RegistryItemIntune,ClassName,Namespace,Property,DefaultValue,DefaultValueIntune,RecommendedValue,RecommendedValueIntune,Operator,OperatorIntune,Severity,Filter'
        $first = '100,Test,First,Registry,,HKLM:\Test,First,,,,,,,,,1,,=,,Low,'
        $second = '100,Test,Second,Registry,,HKLM:\Test,Second,,,,,,,,,1,,=,,Low,'
        $text = "$header`n$first`n$second`n"
        $bytes = [Text.Encoding]::UTF8.GetBytes($text)
        $algorithm = [Security.Cryptography.SHA256]::Create()
        try {
            $pin = [pscustomobject]@{ id = 'fixture'; sha256 = ([BitConverter]::ToString($algorithm.ComputeHash($bytes))).Replace('-', '').ToLowerInvariant() }
            $machine = @(ConvertFrom-PdsSecurityHardeningKittyList -Content $bytes -Pin $pin -Scope machine -ExpectedCount 2)
            $user = @(ConvertFrom-PdsSecurityHardeningKittyList -Content $bytes -Pin $pin -Scope user -ExpectedCount 2)
            $machine.Count | Should -Be 2
            $machine[0].id | Should -Match '^machine:100@[a-f0-9]{64}$'
            $machine[0].id | Should -Not -Be $machine[1].id
            $machine[1].native_id | Should -Be '100'
            $machine[1].source_row | Should -Be 2
            $user[0].id | Should -Be ($machine[0].id -replace '^machine:', 'user:')
            { ConvertFrom-PdsSecurityHardeningKittyList -Content $bytes -Pin $pin -Scope machine -ExpectedCount 1 } | Should -Throw
            { ConvertFrom-PdsSecurityHardeningKittyList -Content ([byte[]](9)) -Pin $pin -Scope machine -ExpectedCount 2 } | Should -Throw
            $ambiguous = [Text.Encoding]::UTF8.GetBytes("$header`n$first`n$first`n")
            $pin.sha256 = ([BitConverter]::ToString($algorithm.ComputeHash($ambiguous))).Replace('-', '').ToLowerInvariant()
            { ConvertFrom-PdsSecurityHardeningKittyList -Content $ambiguous -Pin $pin -Scope machine -ExpectedCount 2 } | Should -Throw
        }
        finally { $algorithm.Dispose() }
    }

    It 'verifies and enumerates every pinned HardeningKitty list online and offline' -Skip:(-not $IsWindows) {
        $source = Join-Path (Get-PdsSecurityDataDirectory) 'source-lock.json'
        $matrix = Get-Content -LiteralPath (Join-Path (Get-PdsSecurityDataDirectory) 'support-matrix.json') -Raw | ConvertFrom-Json
        $directory = Open-PdsSecurityDirectory -Path $TestDrive -Private
        try {
            $data = New-PdsSecurityRunDirectory -Directory $directory -Name 'inventory-data'
            $online = New-PdsSecurityRunDirectory -Directory $directory -Name 'inventory-online'
            $offline = New-PdsSecurityRunDirectory -Directory $directory -Name 'inventory-offline'
            try {
                Write-PdsSecurityArtifact -Directory $data -Name 'source-lock.json' -Content ([IO.File]::ReadAllBytes($source))
                $script:SecurityInventoryFixtureData = $data.Path
                Mock Get-PdsSecurityDataDirectory { $script:SecurityInventoryFixtureData }
                $allRules = @(
                    foreach ($entry in ($matrix.targets | Where-Object family -EQ 'windows')) {
                        $provider = $entry.providers | Where-Object id -EQ 'hardeningkitty'
                        foreach ($release in $provider.content_by_release.PSObject.Properties) {
                            foreach ($list in $release.Value.lists) {
                                Save-PdsSecurityReleaseAsset -Id hardeningkitty -SourcePath $list.path -Destination $online -Confirm:$false | Out-Null
                                Save-PdsSecurityReleaseAsset -Id hardeningkitty -SourcePath $list.path -Destination $offline -OfflineDirectory $online.Path -Confirm:$false | Out-Null
                                $rules = @(Get-PdsSecurityHardeningKittyInventory -List $list -Directory $online)
                                $offlineRules = @(Get-PdsSecurityHardeningKittyInventory -List $list -Directory $offline)
                                $rules.Count | Should -Be $list.inventory_count
                                @($rules.id | Sort-Object -Unique).Count | Should -Be $rules.Count
                                ($offlineRules.id -join ',') | Should -Be ($rules.id -join ',')
                                $rules
                            }
                        }
                    }
                )
                $allRules.Count | Should -Be 1125
                @($allRules | Where-Object id -Match '@').Count | Should -Be 10
            }
            finally {
                Close-PdsSecurityDirectory -Directory $offline
                Close-PdsSecurityDirectory -Directory $online
                Close-PdsSecurityDirectory -Directory $data
            }
        }
        finally { Close-PdsSecurityDirectory -Directory $directory }
    }

    It 'keeps data-only Microsoft references separate from executable release assets and binds jq' -Skip:(-not $IsWindows) {
        $source = Join-Path (Get-PdsSecurityDataDirectory) 'source-lock.json'
        $directory = Open-PdsSecurityDirectory -Path $TestDrive -Private
        try {
            Write-PdsSecurityArtifact -Directory $directory -Name 'source-lock.json' -Content ([IO.File]::ReadAllBytes($source))
        }
        finally { Close-PdsSecurityDirectory -Directory $directory }
        # GitHub's checkout drive can have an owner outside the application's trust boundary.
        Mock Get-PdsSecurityDataDirectory { $TestDrive }
        $pin = Get-PdsSecurityReleasePin -Id 'jq-windows-x64'
        $pin.release | Should -Be 'jq-1.8.2'
        $pin.filename | Should -Be 'jq-windows-amd64.exe'
        $pin.sha256 | Should -Be 'a6fc67fedaf9128a3309a1e2ebb8b986aeccf70122ee46d2cb4849e423f0c627'
        { Get-PdsSecurityReleasePin -Id 'microsoft-sct-25h2' } | Should -Throw
        { Get-PdsSecurityReleasePin -Id '../replacement' } | Should -Throw
        $sourcePath = 'lists/finding_list_msft_security_baseline_windows_11_25h2_machine.csv'
        $file = Get-PdsSecurityRepositoryFilePin -Id 'hardeningkitty' -SourcePath $sourcePath
        $file.commit | Should -Be 'da0976073caad006c48b2478588c2f7fa572ab46'
        $file.blob | Should -Be 'c2125e45a5d99806971e97309de4150b6656c495'
        $file.sha256 | Should -Be 'baa410992d0dee824ee7c3df399fe6c76403775d7d998c104b2e666eeef15e25'
        { Get-PdsSecurityRepositoryFilePin -Id 'hardeningkitty' -SourcePath '../replacement.ps1' } | Should -Throw
    }
}

Describe 'PDS security profile and identity contracts' {
    It 'lists candidate profiles for the selected Windows edition' {
        $hostIdentity = [pscustomobject]@{
            id = 'fixture'; family = 'windows'; release = '25H2'; edition = 'Pro'; architecture = 'x64'; role = 'workstation'
        }
        $profiles = @(Get-PdsSecurityProfilesInternal -HostIdentity $hostIdentity)
        $profiles.Count | Should -Be 1
        $profiles[0].role | Should -Be 'workstation'
        $profiles[0].qualification | Should -Be 'required'
        $hardeningKitty = $profiles[0].providers | Where-Object id -EQ 'hardeningkitty'
        $hardeningKitty.source_identity.release | Should -Be 'v.0.9.4'
        $hardeningKitty.native_content.lists.Count | Should -Be 2
        $hardeningKitty.native_content.lists[0].inventory_count | Should -Be 438
        $hardeningKitty.native_content.lists[1].scope | Should -Be 'user'
        $sct = $profiles[0].providers | Where-Object id -EQ 'microsoft-sct'
        $sct.native_content.archive | Should -Be 'Windows 11 v25H2 Security Baseline.zip'
        $sct.source_identity.qualification | Should -Be 'required'
        $sct.source_identity.release | Should -Be '25H2'
        $sct.native_content.inventory_count | Should -Be 425
        $sct.native_content.sha256 | Should -BeExactly $sct.source_identity.sha256
    }

    It 'rejects unsupported Windows versions and editions' {
        $hostIdentity = [pscustomobject]@{
            id = 'fixture'; family = 'windows'; release = '25H2'; edition = 'Home'; architecture = 'x64'; role = 'workstation'
        }
        { Get-PdsSecurityProfilesInternal -HostIdentity $hostIdentity } | Should -Throw
        $hostIdentity.edition = 'Pro'
        $hostIdentity.release = 'unknown'
        { Get-PdsSecurityProfilesInternal -HostIdentity $hostIdentity } | Should -Throw
    }

    It 'identifies the exact supported Windows client build from native metadata' {
        Mock Get-PdsSecurityWindowsHostInfo {
            [pscustomobject]@{
                OperatingSystem        = [pscustomobject]@{ ProductType = 1; BuildNumber = '26200' }
                ProcessorArchitectures = @(9)
                CurrentVersion         = [pscustomobject]@{ DisplayVersion = '25H2'; EditionID = 'Professional' }
            }
        }
        $identity = Get-PdsSecurityHostIdentity -Role workstation -HostId fixture
        $identity.release | Should -Be '25H2'
        $identity.edition | Should -Be 'Pro'
        $identity.architecture | Should -Be 'x64'
    }

    It 'distinguishes Windows machine and explicit user scope' -Skip:(-not $IsWindows) {
        $machine = Get-PdsSecurityScope
        $machine.kind | Should -Be 'machine'
        $machine.principal | Should -BeNullOrEmpty
        $current = [Security.Principal.WindowsIdentity]::GetCurrent()
        $user = Get-PdsSecurityScope -TargetUser $current.User.Value
        $user.kind | Should -Be 'user'
        $user.principal.id | Should -Be $current.User.Value
    }

    It 'retains a distinct target principal and refuses inaccessible or ambiguous identity fixtures' {
        $operator = 'S-1-5-21-1-2-3-1000'
        $target = 'S-1-5-21-1-2-3-1001'
        $record = 'a' * 64
        $selected = Get-PdsSecurityScopeResult -OperatorSid $operator -Elevated $true -TargetSid $target -TargetRecord $record -TargetAccessible $true
        $selected.principal.id | Should -Be $target
        $selected.privilege | Should -Be 'elevated'
        { Get-PdsSecurityScopeResult -OperatorSid $operator -Elevated $false -TargetSid $target -TargetRecord $record -TargetAccessible $true } | Should -Throw
        { Get-PdsSecurityScopeResult -OperatorSid $operator -Elevated $true -TargetSid $target -TargetRecord $record -TargetAccessible $false } | Should -Throw
    }

    It 'uses the independently verified shared policy validator for Windows inputs' -Skip:(-not $IsWindows) {
        $cataloguePath = Join-Path (Get-PdsSecurityDataDirectory) 'controls.json'
        $digest = (Get-FileHash -LiteralPath $cataloguePath -Algorithm SHA256).Hash.ToLowerInvariant()
        $hostIdentity = [ordered]@{
            id = 'fixture'; family = 'windows'; release = '25H2'; edition = 'Pro'; architecture = 'x64'; role = 'workstation'
        }
        $policy = [ordered]@{
            schema_version = 1
            id             = 'fixture-policy'
            revision       = '1'
            target         = [ordered]@{ family = 'windows'; release = '25H2'; edition = 'Pro'; architecture = 'x64'; role = 'workstation' }
            providers      = @([ordered]@{ id = 'pds'; profile = 'workstation'; version = '1'; digest = $digest })
            rules          = @([ordered]@{ provider = 'pds'; id = 'windows.logon-inactivity'; required = $true; selected = $true; expected = 900 })
        }
        $hostPath = Join-Path $TestDrive 'host.json'
        $policyPath = Join-Path $TestDrive 'policy.json'
        $hostIdentity | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $hostPath -Encoding utf8
        $policy | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $policyPath -Encoding utf8
        $source = Get-PdsSecurityDataDirectory
        $directory = Open-PdsSecurityDirectory -Path $TestDrive -Private
        try {
            $data = New-PdsSecurityRunDirectory -Directory $directory -Name 'policy-data'
            $tools = New-PdsSecurityRunDirectory -Directory $directory -Name 'pinned-tools'
            $untrusted = New-PdsSecurityRunDirectory -Directory $directory -Name 'substituted-tools'
            try {
                foreach ($name in @('source-lock.json', 'support-matrix.json', 'controls.json', 'empty-exceptions.json', 'support.jq', 'resolve-policy.jq', 'assessment-common.jq', 'assessment-policy.jq', 'compare-assessments.jq')) {
                    Write-PdsSecurityArtifact -Directory $data -Name $name -Content ([IO.File]::ReadAllBytes((Join-Path $source $name)))
                }
                $script:SecurityFixtureData = $data.Path
                Mock Get-PdsSecurityDataDirectory { $script:SecurityFixtureData }
                $name = Save-PdsSecurityReleaseAsset -Id 'jq-windows-x64' -Destination $tools -Confirm:$false
                $jqExecutable = Join-Path $tools.Path $name
                $version = Invoke-PdsSecurityPinnedJq -Path $jqExecutable -Arguments @('--version') -InputJson ''
                $version.ExitCode | Should -Be 0
                $version.Output[0] | Should -Be 'jq-1.8.2'
                Write-PdsSecurityArtifact -Directory $untrusted -Name $name -Content ([byte[]](9))
                { Invoke-PdsSecurityPinnedJq -Path (Join-Path $untrusted.Path $name) -Arguments @('--version') -InputJson '' } | Should -Throw
                $resolved = Resolve-PdsSecurityPolicyInternal -PolicyPath $policyPath -HostPath $hostPath -JqExecutable $jqExecutable -Date '2026-12-19'
                $resolved.policy.id | Should -Be 'fixture-policy'
                $policy.providers[0].digest = 'b' * 64
                $policy | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $policyPath -Encoding utf8
                { Resolve-PdsSecurityPolicyInternal -PolicyPath $policyPath -HostPath $hostPath -JqExecutable $jqExecutable -Date '2026-12-19' } | Should -Throw
                $policy.providers[0].digest = $digest
                $policy | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $policyPath -Encoding utf8
                $exceptionsPath = Join-Path $directory.Path 'exceptions.json'
                $reason = 'approved ' + [char]0x00E9 + 'vidence'
                $exception = @{
                    provider = 'pds'; rule_id = 'windows.logon-inactivity'; profile = 'fixture-policy'
                    reason = $reason; owner = 'operator'; review_by = '2027-01-19'
                }
                @{ schema_version = 1; exceptions = @($exception) } | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $exceptionsPath -Encoding utf8
                $withException = Resolve-PdsSecurityPolicyInternal -PolicyPath $policyPath -HostPath $hostPath -ExceptionsPath $exceptionsPath -JqExecutable $jqExecutable -Date '2026-12-19'
                $withException.exceptions[0].reason | Should -Be $reason
                $withException.exceptions[0].review_by | Should -Be '2027-01-19'
                $observation = [ordered]@{
                    id          = 'windows.logon-inactivity'
                    assessment  = 'fail'
                    remediation = 'manual'
                    expected    = 900
                    observed    = 0
                    evidence    = 'native/pds.json'
                }
                $provider = [ordered]@{
                    id             = 'pds'
                    version        = '1'
                    source_version = '1'
                    profile        = 'workstation'
                    content_digest = $digest
                    outcome        = 'unsatisfied'
                    coverage       = 'complete'
                    checks         = @($observation)
                }
                $payload = @{ resolved = $withException; providers = @($provider) } | ConvertTo-Json -Depth 10 -Compress
                $reconciled = Invoke-PdsSecurityPinnedJq -Path $jqExecutable -Arguments @('-e', '-L', $data.Path, '-f', (Join-Path $data.Path 'assessment-policy.jq')) -InputJson $payload
                $reconciled.ExitCode | Should -Be 0
                $report = ($reconciled.Output -join "`n") | ConvertFrom-Json
                $report.policy_outcome | Should -Be 'satisfied'
                $report.providers[0].outcome | Should -Be 'unsatisfied'
                $report.checks[0].assessment | Should -Be 'fail'
                $report.checks[0].waiver.reason | Should -Be $reason
                $before = [ordered]@{
                    schema_version = 1
                    run_id         = 'before'
                    started_at     = '2026-12-19T10:00:00Z'
                    finished_at    = '2026-12-19T10:01:00Z'
                    pds_revision   = 'fixture'
                    host           = $hostIdentity
                    scope          = @{ kind = 'machine'; principal = $null; privilege = 'elevated' }
                    policy         = @{ id = 'fixture-policy'; revision = '1'; digest = $digest }
                    providers      = @($report.providers)
                    artifacts      = @(@{ path = 'native/pds.json'; sha256 = $digest })
                    checks         = @($report.checks)
                    policy_outcome = $report.policy_outcome
                }
                $after = $before | ConvertTo-Json -Depth 20 | ConvertFrom-Json
                $after.run_id = 'after'
                $after.providers[0].outcome = 'satisfied'
                $after.checks[0].assessment = 'pass'
                $after.checks[0].observed = 300
                $payload = @{ before = $before; after = $after } | ConvertTo-Json -Depth 20 -Compress
                $compared = Invoke-PdsSecurityPinnedJq -Path $jqExecutable -Arguments @('-e', '-L', $data.Path, '-f', (Join-Path $data.Path 'compare-assessments.jq')) -InputJson $payload
                $compared.ExitCode | Should -Be 0
                $difference = ($compared.Output -join "`n") | ConvertFrom-Json
                $difference.comparison | Should -Be 'comparable'
                $difference.changes[0].change | Should -Be 'resolved_finding'
                $after.scope.privilege = 'unprivileged'
                $payload = @{ before = $before; after = $after } | ConvertTo-Json -Depth 20 -Compress
                $compared = Invoke-PdsSecurityPinnedJq -Path $jqExecutable -Arguments @('-e', '-L', $data.Path, '-f', (Join-Path $data.Path 'compare-assessments.jq')) -InputJson $payload
                $compared.ExitCode | Should -Be 0
                $difference = ($compared.Output -join "`n") | ConvertFrom-Json
                $difference.comparison | Should -Be 'boundary'
                $difference.changes.Count | Should -Be 0
                $policy.rules[0].expected = 0
                $policy | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $policyPath -Encoding utf8
                { Resolve-PdsSecurityPolicyInternal -PolicyPath $policyPath -HostPath $hostPath -JqExecutable $jqExecutable -Date '2026-12-19' } | Should -Throw
            }
            finally {
                Close-PdsSecurityDirectory -Directory $untrusted
                Close-PdsSecurityDirectory -Directory $tools
                Close-PdsSecurityDirectory -Directory $data
            }
        }
        finally { Close-PdsSecurityDirectory -Directory $directory }
    }
}

Describe 'PDS HardeningKitty audit evidence' {
    It 'preserves native verdicts while refusing inferred default, missing and duplicate observations' {
        $inventory = @(
            [pscustomobject]@{ id = 'machine:1@first'; native_id = '1'; name = 'First setting' }
            [pscustomobject]@{ id = 'machine:1@second'; native_id = '1'; name = 'Second setting' }
            [pscustomobject]@{ id = 'machine:2'; native_id = '2'; name = 'Missing setting' }
            [pscustomobject]@{ id = 'machine:3'; native_id = '3'; name = 'Repeated setting' }
        )
        $rows = @(
            [pscustomobject][ordered]@{ ID = '1'; Category = 'A'; Name = 'First setting'; Severity = 'Passed'; Result = '1'; Recommended = '1'; TestResult = 'Passed'; SeverityFinding = 'Low'; DefaultValue = $false; Filter = '' }
            [pscustomobject][ordered]@{ ID = '1'; Category = 'A'; Name = 'Second setting'; Severity = 'Passed'; Result = '1'; Recommended = '1'; TestResult = 'Passed'; SeverityFinding = 'Low'; DefaultValue = $true; Filter = '' }
            [pscustomobject][ordered]@{ ID = '3'; Category = 'A'; Name = 'Repeated setting'; Severity = 'High'; Result = '0'; Recommended = '1'; TestResult = 'Failed'; SeverityFinding = 'High'; DefaultValue = $false; Filter = '' }
            [pscustomobject][ordered]@{ ID = '3'; Category = 'A'; Name = 'Repeated setting'; Severity = 'High'; Result = '0'; Recommended = '1'; TestResult = 'Failed'; SeverityFinding = 'High'; DefaultValue = $false; Filter = '' }
        )
        $content = [Text.Encoding]::UTF8.GetBytes(($rows | ConvertTo-Csv -NoTypeInformation) -join "`n")
        $result = ConvertFrom-PdsSecurityHardeningKittyReport -Inventory $inventory -Content $content -ExitCode 0 -Elevated $true -ListVerified $true
        $result.checks.Count | Should -Be 4
        ($result.checks.assessment -join ',') | Should -Be 'pass,not_checked,not_checked,error'
        $result.checks[1].native_result | Should -Be 'Passed'
        $result.checks[1].native_default | Should -BeTrue
        $result.coverage | Should -Be 'partial'
        $result.outcome | Should -Be 'incomplete'
        $result.errors | Should -Contain 'duplicate_native_result'
        $result.errors | Should -Contain 'missing_source_rule'
        $unverified = ConvertFrom-PdsSecurityHardeningKittyReport -Inventory $inventory -Content $content -ExitCode 0 -Elevated $true -ListVerified $false
        @($unverified.checks | Where-Object assessment -EQ 'pass').Count | Should -Be 0
        $unverified.errors | Should -Contain 'native_list_signature_unverified'
    }

    It 'runs the verified signed machine list in audit mode and preserves the exact native rule inventory' -Skip:(-not $IsWindows) {
        $sourceDirectory = Get-PdsSecurityDataDirectory
        $matrix = Get-Content -LiteralPath (Join-Path $sourceDirectory 'support-matrix.json') -Raw | ConvertFrom-Json
        $operatingSystem = Get-CimInstance -ClassName Win32_OperatingSystem -ErrorAction Stop
        $release = switch ($operatingSystem.BuildNumber) {
            '20348' { '2022' }
            '26100' { '2025' }
            default { throw 'Unexpected disposable Windows Server build.' }
        }
        $target = $matrix.targets | Where-Object { $_.family -eq 'windows' -and $_.release -contains $release }
        $provider = $target.providers | Where-Object id -EQ 'hardeningkitty'
        $list = $provider.content_by_release.$release.lists | Where-Object scope -EQ 'machine'
        $directory = Open-PdsSecurityDirectory -Path $TestDrive -Private
        try {
            $data = New-PdsSecurityRunDirectory -Directory $directory -Name 'audit-data'
            $tools = New-PdsSecurityRunDirectory -Directory $directory -Name 'audit-tools'
            $module = New-PdsSecurityRunDirectory -Directory $tools -Name 'hardeningkitty'
            $sctSource = New-PdsSecurityRunDirectory -Directory $tools -Name 'microsoft-sct'
            $lists = New-PdsSecurityRunDirectory -Directory $module -Name 'lists'
            $reportRun = New-PdsSecurityRunDirectory -Directory $directory -Name 'native-machine-report'
            $native = New-PdsSecurityRunDirectory -Directory $reportRun -Name 'native'
            $execution = New-PdsSecurityRunDirectory -Directory $reportRun -Name 'execution'
            $outputDirectory = New-PdsSecurityRunDirectory -Directory $native -Name 'hardeningkitty'
            $pdsDirectory = New-PdsSecurityRunDirectory -Directory $native -Name 'pds'
            $sctDirectory = New-PdsSecurityRunDirectory -Directory $native -Name 'microsoft-sct'
            try {
                foreach ($name in @('source-lock.json', 'controls.json', 'support-matrix.json', 'windows-baseline-sources.json', 'empty-exceptions.json', 'support.jq', 'resolve-policy.jq', 'assessment-common.jq', 'assessment-policy.jq', 'compare-assessments.jq')) {
                    Write-PdsSecurityArtifact -Directory $data -Name $name -Content ([IO.File]::ReadAllBytes((Join-Path $sourceDirectory $name)))
                }
                $script:SecurityAuditFixtureData = $data.Path
                Mock Get-PdsSecurityDataDirectory { $script:SecurityAuditFixtureData }
                Save-PdsSecurityReleaseAsset -Id hardeningkitty -SourcePath 'HardeningKitty.psm1' -Destination $module -Confirm:$false | Out-Null
                foreach ($path in @('lists/hardeningkitty_lists_manifest.psd1', 'lists/hardeningkitty_lists_manifest.psd1.p7s', $list.path)) {
                    Save-PdsSecurityReleaseAsset -Id hardeningkitty -SourcePath $path -Destination $lists -Confirm:$false | Out-Null
                }
                $startedAt = [DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')
                $before = Get-PdsSecurityWindowsControlEvidence
                $candidate = [pscustomobject]@{ profile = $provider.profile; native_content = $provider.content_by_release.$release }
                $hkProvider = Get-PdsSecurityHardeningKittyProvider -Source $module -Lists $lists -Candidate $candidate -Directory $outputDirectory -ExecutionDirectory $execution
                $report = [Text.Encoding]::UTF8.GetString((Read-PdsSecurityArtifact -Directory $outputDirectory -Name 'normalized.json')) | ConvertFrom-Json -ErrorAction Stop
                $after = Get-PdsSecurityWindowsControlEvidence
                ($after.native | ConvertTo-Json -Depth 10 -Compress) | Should -BeExactly ($before.native | ConvertTo-Json -Depth 10 -Compress)
                $report.native_list_verified | Should -BeTrue
                $report.source_sha256 | Should -Be $list.sha256
                $report.checks.Count | Should -Be $list.inventory_count
                @($report.checks.id | Sort-Object -Unique).Count | Should -Be $list.inventory_count
                @($report.checks | Where-Object native_result -In @('Passed', 'Failed')).Count | Should -BeGreaterThan 0
                $report.errors | Should -Not -Contain 'engine_failure'
                $report.errors | Should -Not -Contain 'unexpected_native_result'
                $report.errors | Should -Not -Contain 'duplicate_native_result'
                (Test-Path -LiteralPath (Join-Path $outputDirectory.Path 'normalized.json')) | Should -BeTrue
                (Test-Path -LiteralPath (Join-Path $outputDirectory.Path 'report.csv')) | Should -BeTrue
                Get-Module HardeningKitty | Should -BeNullOrEmpty
                # The hosted Datacenter edition is recorded as observed. The
                # native fixture reconciles an explicit source-bound policy
                # without claiming that the Standard profile is qualified.
                $hostIdentity = [pscustomobject]@{
                    id = 'native-machine-fixture'; family = 'windows'; release = $release; architecture = 'x64';
                    edition = (Get-PdsSecurityWindowsHostInfo).CurrentVersion.EditionID; role = 'server'
                }
                $pdsProvider = Get-PdsSecurityWindowsPdsProvider -Directory $pdsDirectory -Role 'server'
                # This Standard identity is a source-selection fixture only. The
                # combined native report continues to record the actual edition.
                $standard = [pscustomobject]@{ id = 'source-selection-fixture'; family = 'windows'; release = $release; architecture = 'x64'; edition = 'Standard Desktop Experience'; role = 'server' }
                $candidateProfile = @(Get-PdsSecurityProfilesInternal -HostIdentity $standard)[0]
                $sctCandidate = $candidateProfile.providers | Where-Object id -CEQ 'microsoft-sct'
                $sctPin = Get-PdsSecurityMicrosoftBaselinePin -Id $sctCandidate.native_content.source_id
                $sctInventory = Initialize-PdsSecurityMicrosoftBaselineReference -Pin $sctPin -Directory $sctSource -Confirm:$false
                $sctProvider = Get-PdsSecurityMicrosoftBaselineProvider -Source $sctSource -Candidate $sctCandidate -Directory $sctDirectory -Role server
                $providers = @($pdsProvider, $hkProvider, $sctProvider)
                $rules = @(
                    foreach ($observedProvider in $providers) {
                        foreach ($check in $observedProvider.checks) {
                            [pscustomobject]@{ provider = $observedProvider.id; id = $check.id; selected = $true;
                                required = $observedProvider.id -ceq 'pds'; expected = $check.expected
                            }
                        }
                    }
                )
                $policy = [pscustomobject]@{
                    schema_version = 1; id = 'native-machine-fixture'; revision = '1'
                    target    = [pscustomobject]@{ family = $hostIdentity.family; release = $hostIdentity.release; architecture = $hostIdentity.architecture;
                        edition = $hostIdentity.edition; role = $hostIdentity.role
                    }
                    providers = @($providers | ForEach-Object { [pscustomobject]@{ id = $_.id; profile = $_.profile; version = $_.source_version; digest = $_.content_digest } })
                    rules     = $rules
                }
                $resolved = [pscustomobject]@{ policy = $policy; exceptions = @() }
                Write-PdsSecurityArtifact -Directory $native -Name 'resolved-policy.json' -Content ([Text.Encoding]::UTF8.GetBytes(($resolved | ConvertTo-Json -Depth 100 -Compress)))
                $jq = Join-Path $tools.Path (Save-PdsSecurityReleaseAsset -Id 'jq-windows-x64' -Destination $tools -Confirm:$false)
                $materializedPath = Get-PdsSecurityWindowsMaterializedPolicyPath -HostIdentity $standard -ProfileCandidate $candidateProfile -Tools $tools -JqExecutable $jq -Provision -Confirm:$false
                (Get-PdsSecurityWindowsMaterializedPolicyPath -HostIdentity $standard -ProfileCandidate $candidateProfile -Tools $tools -JqExecutable $jq) | Should -BeExactly $materializedPath
                Write-PdsSecurityArtifact -Directory $data -Name 'standard-source-fixture.json' -Content ([Text.Encoding]::UTF8.GetBytes(($standard | ConvertTo-Json -Compress)))
                $materialized = Resolve-PdsSecurityPolicyInternal -PolicyPath $materializedPath -HostPath (Join-Path $data.Path 'standard-source-fixture.json') -JqExecutable $jq
                $materialized.policy.providers.Count | Should -Be 3
                $sctRules = @($materialized.policy.rules | Where-Object provider -CEQ 'microsoft-sct')
                $sctRules.Count | Should -Be $sctPin.rule_count
                $selection = @(Get-PdsSecurityMicrosoftBaselinePolicyName -Pin $sctPin -Role server)
                $selectedIds = @($sctInventory.rules | Where-Object { $_.policy -cin $selection } | Select-Object -ExpandProperty id | Sort-Object -CaseSensitive)
                $requiredIds = @($sctRules | Where-Object required | Select-Object -ExpandProperty id | Sort-Object -CaseSensitive)
                ($requiredIds -join ',') | Should -BeExactly ($selectedIds -join ',')
                $finishedAt = [DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')
                $saved = Complete-PdsSecurityAssessmentReport -RunDirectory $reportRun -Resolved $resolved -HostIdentity $hostIdentity -Scope (Get-PdsSecurityScope) -Providers $providers -JqExecutable $jq -Revision 'native-fixture' -StartedAt $startedAt -FinishedAt $finishedAt
                $combined = (Read-PdsSecurityAssessmentReport -Path $saved -JqExecutable $jq).Report
                $combined.host.edition | Should -BeExactly $hostIdentity.edition
                $combined.checks.Count | Should -Be ($list.inventory_count + $sctPin.rule_count + 3)
                ($combined.providers | Where-Object id -EQ 'microsoft-sct').coverage | Should -Be 'partial'
                @($combined.artifacts.path) | Should -Contain 'native/microsoft-sct/observations.json'
                ($combined.providers | Where-Object id -EQ 'hardeningkitty').outcome | Should -BeExactly $report.outcome
                @($combined.artifacts.path) | Should -Contain 'native/pds/observations.json'
                @($combined.artifacts.path) | Should -Contain 'native/hardeningkitty/report.csv'
            }
            finally {
                Close-PdsSecurityDirectory -Directory $sctDirectory
                Close-PdsSecurityDirectory -Directory $sctSource
                Close-PdsSecurityDirectory -Directory $pdsDirectory
                Close-PdsSecurityDirectory -Directory $outputDirectory
                Close-PdsSecurityDirectory -Directory $execution
                Close-PdsSecurityDirectory -Directory $native
                Close-PdsSecurityDirectory -Directory $reportRun
                Close-PdsSecurityDirectory -Directory $lists
                Close-PdsSecurityDirectory -Directory $module
                Close-PdsSecurityDirectory -Directory $tools
                Close-PdsSecurityDirectory -Directory $data
            }
        }
        finally { Close-PdsSecurityDirectory -Directory $directory }
    }
}

Describe 'PDS completed Windows assessment evidence' {
    It 'computes deterministic SHA-256 identities from the exact artifact bytes' {
        Get-PdsSecurityByteDigest -Content ([Text.Encoding]::UTF8.GetBytes('abc')) | Should -BeExactly 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad'
    }

    It 'seals private evidence, compares verified saved reports and refuses changed native bytes' -Skip:(-not $IsWindows) {
        $source = Get-PdsSecurityDataDirectory
        $directory = Open-PdsSecurityDirectory -Path $TestDrive -Private
        try {
            $data = New-PdsSecurityRunDirectory -Directory $directory -Name 'report-data'
            $tools = New-PdsSecurityRunDirectory -Directory $directory -Name 'report-tools'
            $beforeRun = New-PdsSecurityRunDirectory -Directory $directory -Name 'before-report'
            $afterRun = New-PdsSecurityRunDirectory -Directory $directory -Name 'after-report'
            try {
                foreach ($name in @('source-lock.json', 'support.jq', 'assessment-common.jq', 'compare-assessments.jq')) {
                    Write-PdsSecurityArtifact -Directory $data -Name $name -Content ([IO.File]::ReadAllBytes((Join-Path $source $name)))
                }
                $script:SecurityReportFixtureData = $data.Path
                Mock Get-PdsSecurityDataDirectory { $script:SecurityReportFixtureData }
                $tool = Save-PdsSecurityReleaseAsset -Id 'jq-windows-x64' -Destination $tools -Confirm:$false
                $jq = Join-Path $tools.Path $tool
                $digest = 'a' * 64
                $reportPaths = @()
                foreach ($run in @($beforeRun, $afterRun)) {
                    $native = New-PdsSecurityRunDirectory -Directory $run -Name 'native' -Confirm:$false
                    try {
                        $observed = $run.Path -ceq $afterRun.Path
                        $outcome = if ($observed) { 'satisfied' } else { 'unsatisfied' }
                        $assessment = if ($observed) { 'pass' } else { 'fail' }
                        Write-PdsSecurityArtifact -Directory $native -Name 'pds.json' -Content ([Text.Encoding]::UTF8.GetBytes('private-native-evidence'))
                        $report = [pscustomobject]@{
                            schema_version = 1
                            run_id         = [IO.Path]::GetFileName($run.Path)
                            started_at     = '2026-12-19T10:00:00Z'
                            finished_at    = '2026-12-19T10:01:00Z'
                            pds_revision   = 'fixture'
                            host           = [pscustomobject]@{ id = 'windows-fixture'; family = 'windows'; release = '2022'; edition = 'Standard'; architecture = 'x64'; role = 'server' }
                            scope          = [pscustomobject]@{ kind = 'machine'; principal = $null; privilege = 'elevated' }
                            policy         = [pscustomobject]@{ id = 'fixture'; revision = '1'; digest = $digest }
                            providers      = @([pscustomobject]@{ id = 'pds'; version = '1'; profile = 'server'; content_digest = $digest; outcome = $outcome; coverage = 'complete' })
                            checks         = @([pscustomobject]@{
                                    provider = 'pds'; id = 'windows.firewall-enabled'; assessment = $assessment; remediation = 'manual'; selected = $true;
                                    required = $true; excluded = $false; waiver = $null; expected = $true; observed = $observed; evidence = 'native/pds.json'
                                })
                            policy_outcome = $outcome
                        }
                        $reportPaths += Write-PdsSecurityAssessmentReport -RunDirectory $run -Report $report -JqExecutable $jq
                    }
                    finally { Close-PdsSecurityDirectory -Directory $native }
                }
                $loaded = Read-PdsSecurityAssessmentReport -Path $reportPaths[0] -JqExecutable $jq
                $loaded.Report.artifacts.Count | Should -Be 1
                $loaded.Content | Should -Not -Match 'private-native-evidence'
                $difference = Compare-PdsSecurityAssessmentReportInternal -Before $reportPaths[0] -After $reportPaths[1] -JqExecutable $jq
                $difference.comparison | Should -Be 'comparable'
                $difference.changes[0].change | Should -Be 'resolved_finding'
                $installed = New-PdsSecurityRunDirectory -Directory $directory -Name 'report-installed-module'
                $fixtureModule = $null
                $previousToolDirectory = $env:PDS_SECURITY_TOOL_DIRECTORY
                try {
                    $moduleRoot = Join-Path $installed.Path 'module'
                    $scriptRoot = Join-Path $installed.Path 'scripts'
                    $null = New-Item -ItemType Directory -Path $moduleRoot, $scriptRoot
                    Copy-Item -Path (Join-Path $PSScriptRoot '../module/*') -Destination $moduleRoot -Recurse
                    Copy-Item -LiteralPath (Join-Path $PSScriptRoot '../scripts/security.ps1') -Destination $scriptRoot
                    $packagedData = Join-Path $moduleRoot 'Private/Security/data'
                    $null = New-Item -ItemType Directory -Path $packagedData
                    Copy-Item -Path (Join-Path $source '*') -Destination $packagedData
                    $env:PDS_SECURITY_TOOL_DIRECTORY = $tools.Path
                    $fixtureModule = Import-Module -Name (Join-Path $moduleRoot 'PDS.psm1') -Prefix Fixture -PassThru -DisableNameChecking -ErrorAction Stop
                    $publicResult = Compare-FixturePdsSecurityReport -Before $reportPaths[0] -After $reportPaths[1]
                    $publicResult.schema_version | Should -Be 1
                    $publicResult.exit_code | Should -Be 0
                    $publicResult.data.changes[0].change | Should -Be 'resolved_finding'
                    $profileResult = Get-FixturePdsSecurityProfile
                    $profileResult.status | Should -Be 'unsupported'
                    $profileResult.exit_code | Should -Be 2
                    $unsupportedSetup = Install-FixturePdsSecurityTools -Profile fixture
                    $unsupportedSetup.status | Should -Be 'unsupported'
                    $unsupportedSetup.exit_code | Should -Be 2
                    $unsupportedUserAudit = Invoke-FixturePdsSecurityAudit -PolicyPath (Join-Path $installed.Path 'unavailable-policy.json') -OutputDirectory $installed.Path -TargetUser fixture
                    $unsupportedUserAudit.status | Should -Be 'unsupported'
                    $unsupportedUserAudit.exit_code | Should -Be 2
                    $cli = Join-Path $scriptRoot 'security.ps1'
                    $cliOutput = & (Join-Path $PSHOME 'pwsh.exe') -NoLogo -NoProfile -File $cli diff --before $reportPaths[0] --after $reportPaths[1] --json
                    $LASTEXITCODE | Should -Be 0
                    $cliResult = ($cliOutput -join "`n") | ConvertFrom-Json -ErrorAction Stop
                    $cliResult.data.changes[0].change | Should -Be 'resolved_finding'
                    $artifact = Join-Path $beforeRun.Path 'native/pds.json'
                    [IO.File]::WriteAllBytes($artifact, [Text.Encoding]::UTF8.GetBytes('changed-fixture'))
                    $publicFailure = Compare-FixturePdsSecurityReport -Before $reportPaths[0] -After $reportPaths[1]
                    $publicFailure.status | Should -Be 'integrity_error'
                    $publicFailure.exit_code | Should -Be 3
                    [IO.File]::WriteAllBytes($artifact, [Text.Encoding]::UTF8.GetBytes('private-native-evidence'))
                }
                finally {
                    if ($fixtureModule) { Remove-Module -ModuleInfo $fixtureModule -ErrorAction SilentlyContinue }
                    $env:PDS_SECURITY_TOOL_DIRECTORY = $previousToolDirectory
                    Close-PdsSecurityDirectory -Directory $installed
                }
                $artifact = Join-Path $beforeRun.Path 'native/pds.json'
                [IO.File]::WriteAllBytes($artifact, [Text.Encoding]::UTF8.GetBytes('changed-fixture'))
                { Read-PdsSecurityAssessmentReport -Path $reportPaths[0] -JqExecutable $jq } | Should -Throw
                [IO.File]::WriteAllBytes($artifact, [Text.Encoding]::UTF8.GetBytes('private-native-evidence'))
                { Read-PdsSecurityAssessmentReport -Path $reportPaths[0] -JqExecutable $jq } | Should -Not -Throw
            }
            finally {
                Close-PdsSecurityDirectory -Directory $afterRun
                Close-PdsSecurityDirectory -Directory $beforeRun
                Close-PdsSecurityDirectory -Directory $tools
                Close-PdsSecurityDirectory -Directory $data
            }
        }
        finally { Close-PdsSecurityDirectory -Directory $directory }
    }
}

Describe 'PDS independent Windows policy ownership evidence' {
    It 'retains known domain membership and refuses to infer local setting ownership' {
        Mock Get-PdsSecurityDomainJoinState { 'domain' }
        Mock Get-PdsSecurityWindowsProductType { 3 }
        Mock Get-PdsSecurityMdmRegistrationState { throw 'unsupported client API' }
        $result = Get-PdsSecurityWindowsManagementEvidence
        $result.domain_join | Should -Be 'domain'
        $result.mdm | Should -Be 'unsupported_server'
        $result.ownership | Should -Be 'unknown'
    }

    It 'reports MDM registration without claiming ownership of every control' {
        Mock Get-PdsSecurityDomainJoinState { 'workgroup' }
        Mock Get-PdsSecurityWindowsProductType { 1 }
        Mock Get-PdsSecurityMdmRegistrationState { $true }
        $result = Get-PdsSecurityWindowsManagementEvidence
        $result.domain_join | Should -Be 'workgroup'
        $result.mdm | Should -Be 'registered'
        $result.ownership | Should -Be 'unknown'
    }

    It 'compiles the read-only local join and MDM registration APIs' {
        Initialize-PdsSecurityNativeDevicePolicy
        ('Pds.Security.NativeDevicePolicy' -as [type]) | Should -Not -BeNullOrEmpty
    }

    It 'independently observes native local join, active firewall and persistent firewall policy' -Skip:(-not $IsWindows) {
        $management = Get-PdsSecurityWindowsManagementEvidence
        $computerSystem = Get-CimInstance -ClassName Win32_ComputerSystem -ErrorAction Stop
        if ($computerSystem.PartOfDomain) { $management.domain_join | Should -Be 'domain' }
        else { @('workgroup', 'unjoined') | Should -Contain $management.domain_join }
        $management.mdm | Should -Be 'unsupported_server'
        $management.ownership | Should -Be 'unknown'
        $firewall = @(Get-PdsSecurityFirewallLocalEvidence)
        $firewall.Count | Should -Be 3
        foreach ($firewallProfile in $firewall) {
            $effective = Get-NetFirewallProfile -PolicyStore ActiveStore -Name $firewallProfile.name -ErrorAction Stop
            $local = Get-NetFirewallProfile -PolicyStore PersistentStore -Name $firewallProfile.name -ErrorAction Stop
            $firewallProfile.effective | Should -Be ([string]$effective.Enabled -eq 'True')
            if ([string]$local.Enabled -eq 'NotConfigured') { $firewallProfile.local | Should -BeNullOrEmpty }
            else { $firewallProfile.local | Should -Be ([string]$local.Enabled -eq 'True') }
            $firewallProfile.ownership | Should -Be 'unknown'
        }
    }
}

Describe 'PDS verified Microsoft local policy tool identity' {
    It 'verifies the exact signed LGPO executable online and offline without executing it' -Skip:(-not $IsWindows) {
        $source = Join-Path (Get-PdsSecurityDataDirectory) 'windows-tool-lock.json'
        $directory = Open-PdsSecurityDirectory -Path $TestDrive -Private
        try {
            $data = New-PdsSecurityRunDirectory -Directory $directory -Name 'lgpo-data'
            $online = New-PdsSecurityRunDirectory -Directory $directory -Name 'lgpo-online'
            $offline = New-PdsSecurityRunDirectory -Directory $directory -Name 'lgpo-offline'
            $changed = New-PdsSecurityRunDirectory -Directory $directory -Name 'lgpo-changed'
            try {
                Write-PdsSecurityArtifact -Directory $data -Name 'windows-tool-lock.json' -Content ([IO.File]::ReadAllBytes($source))
                $script:SecurityLgpoFixtureData = $data.Path
                Mock Get-PdsSecurityDataDirectory { $script:SecurityLgpoFixtureData }
                $pin = Get-PdsSecurityLgpoLock
                $proof = Save-PdsSecurityLgpoTool -Destination $online -Confirm:$false
                $offlineProof = Save-PdsSecurityLgpoTool -Destination $offline -OfflineDirectory $online.Path -Confirm:$false
                $proof.status | Should -Be 'Valid'
                $proof.file_version | Should -BeExactly $pin.file_version
                $proof.archive_sha256 | Should -Be $pin.archive_sha256
                $proof.content_sha256 | Should -Be $pin.executable_sha256
                $proof.signer_sha256 | Should -Be $pin.signer_sha256
                ($offlineProof | ConvertTo-Json -Compress) | Should -BeExactly ($proof | ConvertTo-Json -Compress)
                Write-PdsSecurityArtifact -Directory $changed -Name 'LGPO.zip' -Content ([byte[]](9))
                { Save-PdsSecurityLgpoTool -Destination $directory -OfflineDirectory $changed.Path -Confirm:$false } | Should -Throw
                Write-Information "Verified LGPO file version $($proof.file_version) and exact signed executable." -InformationAction Continue
            }
            finally {
                Close-PdsSecurityDirectory -Directory $changed
                Close-PdsSecurityDirectory -Directory $offline
                Close-PdsSecurityDirectory -Directory $online
                Close-PdsSecurityDirectory -Directory $data
            }
        }
        finally { Close-PdsSecurityDirectory -Directory $directory }
    }
}

Describe 'PDS native local policy backup evidence' {
    It 'exports a signed local policy backup into private storage without changing independent control readings' -Skip:(-not $IsWindows -or $env:PDS_SECURITY_NATIVE_LOCAL_POLICY -ne '1') {
        $source = Join-Path (Get-PdsSecurityDataDirectory) 'windows-tool-lock.json'
        $directory = Open-PdsSecurityDirectory -Path $TestDrive -Private
        try {
            $data = New-PdsSecurityRunDirectory -Directory $directory -Name 'lgpo-export-data'
            $tool = New-PdsSecurityRunDirectory -Directory $directory -Name 'lgpo-export-tool'
            $output = New-PdsSecurityRunDirectory -Directory $directory -Name 'lgpo-export-output'
            try {
                Write-PdsSecurityArtifact -Directory $data -Name 'windows-tool-lock.json' -Content ([IO.File]::ReadAllBytes($source))
                $script:SecurityLgpoExportData = $data.Path
                Mock Get-PdsSecurityDataDirectory { $script:SecurityLgpoExportData }
                $null = Save-PdsSecurityLgpoTool -Destination $tool -Confirm:$false
                $before = Get-PdsSecurityWindowsControlEvidence
                $before.native.process_creation.flags | Should -Not -BeNullOrEmpty
                $before.native.firewall.Count | Should -Be 3
                Export-PdsSecurityLocalPolicyEvidence -Source $tool -Destination $output -WhatIf
                @(Get-ChildItem -LiteralPath $output.Path -Force).Count | Should -Be 0
                $result = Export-PdsSecurityLocalPolicyEvidence -Source $tool -Destination $output -Confirm:$false
                $result.tool.status | Should -Be 'Valid'
                $result.ownership | Should -Be 'unknown'
                $result.artifacts.Count | Should -BeGreaterThan 0
                $result.artifacts.path | Where-Object { $_ -match '/Backup\.xml$' } | Should -Not -BeNullOrEmpty
                $backup = Open-PdsSecurityDirectory -Path (Join-Path $output.Path 'backup') -Private
                try {
                    $inventory = @(Get-PdsSecurityLocalPolicyBackupInventory -Directory $backup)
                    ($inventory | ConvertTo-Json -Compress) | Should -BeExactly ($result.artifacts | ConvertTo-Json -Compress)
                }
                finally { Close-PdsSecurityDirectory -Directory $backup }
                { Export-PdsSecurityLocalPolicyEvidence -Source $tool -Destination $output -Confirm:$false } | Should -Throw
                $localEvidence = Get-PdsSecurityLocalPolicyControlEvidence -Directory $output
                $localEvidence.ownership | Should -Be 'unknown'
                @('observed', 'unavailable') | Should -Contain $localEvidence.process_creation.status
                @('observed', 'unavailable') | Should -Contain $localEvidence.inactivity.status
                if ($localEvidence.process_creation.status -eq 'observed') { @(0, 1, 2, 3, 4) | Should -Contain $localEvidence.process_creation.flags }
                Write-Information "Verified native local policy control evidence: process audit $($localEvidence.process_creation.status), inactivity $($localEvidence.inactivity.status)." -InformationAction Continue
                $after = Get-PdsSecurityWindowsControlEvidence
                ($after.native | ConvertTo-Json -Depth 10 -Compress) | Should -BeExactly ($before.native | ConvertTo-Json -Depth 10 -Compress)
                Write-Information "Verified private native local policy export with $($result.artifacts.Count) independently hashed files." -InformationAction Continue
            }
            finally {
                Close-PdsSecurityDirectory -Directory $output
                Close-PdsSecurityDirectory -Directory $tool
                Close-PdsSecurityDirectory -Directory $data
            }
        }
        finally { Close-PdsSecurityDirectory -Directory $directory }
    }
}

Describe 'PDS Windows approved native transaction journal' {
    BeforeAll {
        function Get-TransactionFixtureAction {
            param ($Fixture, [string]$Resource, [AllowNull()]$PreviousOwner)
            if (-not $PreviousOwner) { $PreviousOwner = $null }
            [pscustomobject]@{
                id = $Resource; controls = @($Resource); resource = $Resource; before = $Fixture.State[$Resource]; desired = 1
                previous_owner = $PreviousOwner; privilege = 'elevated'; side_effects = @(); recovery = 'exact fixture restoration'; verification = 'independent fixture read'
            }
        }
        function Get-TransactionFixturePlan {
            param ($Fixture, [string]$PlanId, [psobject[]]$Actions)
            [pscustomobject]@{
                schema_version = 1; plan_id = $PlanId; created_at = '2026-12-19T10:00:00Z'; host_binding = $Fixture.Context.host_binding
                scope = $Fixture.Context.scope; policy = $Fixture.Context.policy; report_id = $Fixture.Context.report_id; report_digest = $Fixture.Context.report_digest
                tools = $Fixture.Context.tools; actions = @($Actions)
            }
        }
    }
    BeforeEach {
        if ($IsWindows) {
            $parent = Open-PdsSecurityDirectory -Path $TestDrive -Private
            try { $directory = New-PdsSecurityRunDirectory -Directory $parent -Name ('transaction-fixture-' + [Guid]::NewGuid().ToString('N')) }
            finally { Close-PdsSecurityDirectory -Directory $parent }
            Write-PdsSecurityArtifact -Directory $directory -Name 'fixture-operation.lock' -Content ([byte[]](0))
            $handle = [Pds.Security.NativePath]::OpenInput((Join-Path $directory.Path 'fixture-operation.lock'), $true)
            $digest = 'a' * 64
            $fixture = [pscustomobject]@{
                State        = @{ 'one' = [pscustomobject]@{ present = $true; value = 0 }; 'two' = [pscustomobject]@{ present = $false; value = $null } }
                Writes       = [Collections.Generic.List[string]]::new()
                FailResource = ''
                Context      = [pscustomobject]@{
                    host_binding = $digest; scope = [pscustomobject]@{ kind = 'machine'; principal = $null; privilege = 'elevated' }
                    policy = [pscustomobject]@{ id = 'fixture'; revision = '1'; digest = $digest }; report_id = 'fixture-report'; report_digest = $digest
                    tools = @([pscustomobject]@{ id = 'pds'; version = '1'; content_digest = $digest })
                }
            }
            $adapter = [pscustomobject]@{
                Validate             = { param ($action) if ($action.resource -cnotin @('one', 'two') -or $action.desired -ne 1) { throw 'Unsupported fixture resource.' } }.GetNewClosure()
                Read                 = { param ($action) $fixture.State[$action.resource] }.GetNewClosure()
                Satisfied            = { param ($action, $snapshot) $snapshot.present -and $snapshot.value -eq $action.desired }.GetNewClosure()
                Apply                = {
                    param ($action, $transactionId)
                    $fixture.Writes.Add("apply:$($action.resource)")
                    $fixture.State[$action.resource] = [pscustomobject]@{ present = $true; value = 1; metadata = [pscustomobject]@{ owner = $transactionId } }
                    if ($action.resource -ceq $fixture.FailResource) { throw 'Deliberate fixture write failure.' }
                }.GetNewClosure()
                RecognizeInterrupted = { param ($action, $transactionId, $observed) $fixture.State.ContainsKey($action.resource) -and $observed.present -and $observed.value -eq $action.desired -and $observed.metadata.owner -ceq $transactionId }.GetNewClosure()
                Restore              = {
                    param ($action, $transactionId, $before, $expected)
                    if ($expected.metadata.owner -cne $transactionId -or (ConvertTo-Json -InputObject $fixture.State[$action.resource] -Depth 10 -Compress) -cne (ConvertTo-Json -InputObject $expected -Depth 10 -Compress)) { throw 'External fixture conflict.' }
                    $fixture.Writes.Add("restore:$($action.resource)")
                    $fixture.State[$action.resource] = $before
                }.GetNewClosure()
            }
            $script:SecurityTransactionFixtureStore = Get-PdsSecurityTransactionStoreInternal -Directory $directory -LockHandle $handle -Context ({ $fixture.Context }.GetNewClosure()) -AdapterFor ({ param ($action) if (-not $fixture.State.ContainsKey($action.resource)) { throw "Unknown fixture resource." }; $adapter }.GetNewClosure())
        }
    }
    AfterEach {
        if ($IsWindows) {
            $handle.Dispose()
            Close-PdsSecurityDirectory -Directory $directory
        }
    }

    It 'refuses a stale approval, respects WhatIf, and restores exact present and absent values' -Skip:(-not $IsWindows) {
        $plan = Get-TransactionFixturePlan -Fixture $fixture -PlanId 'one-plan' -Actions @((Get-TransactionFixtureAction $fixture 'one'), (Get-TransactionFixtureAction $fixture 'two'))
        $approved = Register-PdsSecurityPlanInternal -Store $script:SecurityTransactionFixtureStore -Plan $plan
        { Invoke-PdsSecurityPlanInternal -Store $script:SecurityTransactionFixtureStore -PlanId 'one-plan' -ApprovedDigest ('b' * 64) -Confirm:$false } | Should -Throw
        Invoke-PdsSecurityPlanInternal -Store $script:SecurityTransactionFixtureStore -PlanId 'one-plan' -ApprovedDigest $approved -WhatIf | Out-Null
        $fixture.Writes.Count | Should -Be 0
        $transaction = Invoke-PdsSecurityPlanInternal -Store $script:SecurityTransactionFixtureStore -PlanId 'one-plan' -ApprovedDigest $approved -Confirm:$false
        $transaction.state | Should -Be 'verified'
        $retry = Invoke-PdsSecurityPlanInternal -Store $script:SecurityTransactionFixtureStore -PlanId 'one-plan' -ApprovedDigest $approved -Confirm:$false
        $retry.transaction_id | Should -Be $transaction.transaction_id
        ($fixture.Writes -join ',') | Should -Be 'apply:one,apply:two'
        Undo-PdsSecurityPlanInternal -Store $script:SecurityTransactionFixtureStore -TransactionId $transaction.transaction_id -WhatIf | Out-Null
        $fixture.Writes.Count | Should -Be 2
        $restored = Undo-PdsSecurityPlanInternal -Store $script:SecurityTransactionFixtureStore -TransactionId $transaction.transaction_id -Confirm:$false
        $restored.state | Should -Be 'rolled_back'
        $fixture.State.one.value | Should -Be 0
        $fixture.State.two.present | Should -BeFalse
        ($fixture.Writes -join ',') | Should -Be 'apply:one,apply:two,restore:two,restore:one'
    }

    It 'refuses rollback by an older owner even when the effective value is identical' -Skip:(-not $IsWindows) {
        $firstPlan = Get-TransactionFixturePlan -Fixture $fixture -PlanId 'first' -Actions @((Get-TransactionFixtureAction $fixture 'one'))
        $firstDigest = Register-PdsSecurityPlanInternal -Store $script:SecurityTransactionFixtureStore -Plan $firstPlan
        $first = Invoke-PdsSecurityPlanInternal -Store $script:SecurityTransactionFixtureStore -PlanId 'first' -ApprovedDigest $firstDigest -Confirm:$false
        $secondPlan = Get-TransactionFixturePlan -Fixture $fixture -PlanId 'second' -Actions @((Get-TransactionFixtureAction $fixture 'one' $first.transaction_id))
        $secondDigest = Register-PdsSecurityPlanInternal -Store $script:SecurityTransactionFixtureStore -Plan $secondPlan
        $second = Invoke-PdsSecurityPlanInternal -Store $script:SecurityTransactionFixtureStore -PlanId 'second' -ApprovedDigest $secondDigest -Confirm:$false
        $fixture.Writes.Count | Should -Be 1
        { Undo-PdsSecurityPlanInternal -Store $script:SecurityTransactionFixtureStore -TransactionId $first.transaction_id -Confirm:$false } | Should -Throw
        (Undo-PdsSecurityPlanInternal -Store $script:SecurityTransactionFixtureStore -TransactionId $second.transaction_id -Confirm:$false).state | Should -Be 'rolled_back'
        (Undo-PdsSecurityPlanInternal -Store $script:SecurityTransactionFixtureStore -TransactionId $first.transaction_id -Confirm:$false).state | Should -Be 'rolled_back'
        $fixture.State.one.value | Should -Be 0
    }

    It 'recovers an interrupted action in reverse and preserves a later external edit' -Skip:(-not $IsWindows) {
        $plan = Get-TransactionFixturePlan -Fixture $fixture -PlanId 'failure-plan' -Actions @((Get-TransactionFixtureAction $fixture 'one'), (Get-TransactionFixtureAction $fixture 'two'))
        $approved = Register-PdsSecurityPlanInternal -Store $script:SecurityTransactionFixtureStore -Plan $plan
        $fixture.FailResource = 'two'
        { Invoke-PdsSecurityPlanInternal -Store $script:SecurityTransactionFixtureStore -PlanId 'failure-plan' -ApprovedDigest $approved -Confirm:$false } | Should -Throw
        ($fixture.Writes -join ',') | Should -Be 'apply:one,apply:two,restore:two,restore:one'
        $fixture.State.one.value | Should -Be 0
        $fixture.State.two.present | Should -BeFalse
        $fixture.FailResource = ''
        $nextPlan = Get-TransactionFixturePlan -Fixture $fixture -PlanId 'next-plan' -Actions @((Get-TransactionFixtureAction $fixture 'one'))
        $nextDigest = Register-PdsSecurityPlanInternal -Store $script:SecurityTransactionFixtureStore -Plan $nextPlan
        $next = Invoke-PdsSecurityPlanInternal -Store $script:SecurityTransactionFixtureStore -PlanId 'next-plan' -ApprovedDigest $nextDigest -Confirm:$false
        $fixture.State.one = [pscustomobject]@{ present = $true; value = 7 }
        { Undo-PdsSecurityPlanInternal -Store $script:SecurityTransactionFixtureStore -TransactionId $next.transaction_id -Confirm:$false } | Should -Throw
        $fixture.State.one.value | Should -Be 7
        $ledger = Read-PdsSecurityTransactionLedger -Store $script:SecurityTransactionFixtureStore
        (Get-PdsSecurityTransactionRecord -Map $ledger.Data.transactions -Key $next.transaction_id).state | Should -Be 'recovery_required'
    }
}

Describe 'PDS disposable Windows administrative coordination store' {
    It 'creates a protected shared lock and stable private Windows host binding without replacing prior state' -Skip:(-not $IsWindows -or $env:PDS_SECURITY_NATIVE_WINDOWS_STORE -ne '1') {
        $paths = Get-PdsSecurityWindowsStorePath
        Test-Path -LiteralPath $paths.Root | Should -BeFalse
        Initialize-PdsSecurityWindowsHostStore -WhatIf
        Test-Path -LiteralPath $paths.Root | Should -BeFalse
        $initialized = Initialize-PdsSecurityWindowsHostStore -Confirm:$false
        $initialized.Root | Should -BeExactly $paths.Root
        Assert-PdsSecurityWindowsSharedRead -Path $paths.Root -Directory
        Assert-PdsSecurityWindowsSharedRead -Path $paths.Lock
        $transactions = Open-PdsSecurityDirectory -Path $paths.Transactions -Private -AdministratorOnly
        try {
            $binding = Get-PdsSecurityWindowsHostBinding -Directory $transactions
            $binding | Should -Match '^[a-f0-9]{64}$'
            $secretDigest = Get-PdsSecurityByteDigest -Content (Get-PdsSecurityWindowsBindingSecret -Directory $transactions)
            Write-PdsSecurityArtifact -Directory $transactions -Name 'fixture-journal.json' -Content ([Text.Encoding]::UTF8.GetBytes('retained local recovery evidence'))
        }
        finally { Close-PdsSecurityDirectory -Directory $transactions }
        $lock = Open-PdsSecurityOperationLock -Path $paths.Lock
        try {
            $lockIdentity = [Pds.Security.NativePath]::Identity($lock.Handle)
            { Initialize-PdsSecurityWindowsHostStore -Confirm:$false } | Should -Throw
        }
        finally {
            $lock.Handle.Dispose()
            Close-PdsSecurityDirectory -Directory $lock.Directory
        }
        $repeat = Initialize-PdsSecurityWindowsHostStore -Confirm:$false
        $repeat.Lock | Should -BeExactly $paths.Lock
        $lock = Open-PdsSecurityOperationLock -Path $paths.Lock
        try { [Pds.Security.NativePath]::Identity($lock.Handle) | Should -BeExactly $lockIdentity }
        finally {
            $lock.Handle.Dispose()
            Close-PdsSecurityDirectory -Directory $lock.Directory
        }
        $transactions = Open-PdsSecurityDirectory -Path $paths.Transactions -Private -AdministratorOnly
        try {
            (Get-PdsSecurityWindowsHostBinding -Directory $transactions) | Should -BeExactly $binding
            (Get-PdsSecurityByteDigest -Content (Get-PdsSecurityWindowsBindingSecret -Directory $transactions)) | Should -BeExactly $secretDigest
            [Text.Encoding]::UTF8.GetString((Read-PdsSecurityArtifact -Directory $transactions -Name 'fixture-journal.json')) | Should -BeExactly 'retained local recovery evidence'
        }
        finally { Close-PdsSecurityDirectory -Directory $transactions }
        # The hosted Datacenter edition is retained exactly. The fixture injects
        # an explicit resolved PDS-only policy to exercise the native coordinator
        # without treating Datacenter as a declared Standard edition.
        $source = Get-PdsSecurityDataDirectory
        $tools = Open-PdsSecurityDirectory -Path $paths.Tools -Private -AdministratorOnly
        $data = $null
        try {
            $data = New-PdsSecurityRunDirectory -Directory $tools -Name 'coordinator-data' -Confirm:$false
            foreach ($file in Get-ChildItem -LiteralPath $source -File) {
                Write-PdsSecurityArtifact -Directory $data -Name $file.Name -Content ([IO.File]::ReadAllBytes($file.FullName))
            }
            $script:SecurityCoordinatorData = $data.Path
            Mock Get-PdsSecurityDataDirectory { $script:SecurityCoordinatorData }
            $hostInfo = Get-PdsSecurityWindowsHostInfo
            $nativeRelease = if ($hostInfo.OperatingSystem.BuildNumber -eq '20348') { '2022' } else { '2025' }
            $actualEdition = [string]$hostInfo.CurrentVersion.EditionID
            $target = [ordered]@{ family = 'windows'; release = $nativeRelease; edition = $actualEdition; architecture = 'x64'; role = 'server' }
            $hostIdentity = [pscustomobject]@{ id = 'windows-coordinator-fixture'; family = 'windows'; release = $nativeRelease; edition = $actualEdition; architecture = 'x64'; role = 'server' }
            $catalogueDigest = Get-PdsSecurityByteDigest -Content (Read-PdsSecurityArtifact -Directory $data -Name 'controls.json')
            $policy = [pscustomobject]@{
                schema_version = 1; id = 'windows-coordinator-fixture'; revision = '1'; target = [pscustomobject]$target
                providers = @([pscustomobject]@{ id = 'pds'; profile = 'server'; version = '1'; digest = $catalogueDigest })
                rules     = @([pscustomobject]@{ provider = 'pds'; id = 'windows.process-creation-audit'; required = $true; selected = $true; expected = $true })
            }
            Write-PdsSecurityArtifact -Directory $data -Name 'fixture-policy.json' -Content ([Text.Encoding]::UTF8.GetBytes(($policy | ConvertTo-Json -Depth 20 -Compress)))
            $script:SecurityCoordinatorResolved = [pscustomobject]@{ policy = $policy; exceptions = @() }
            $script:SecurityCoordinatorHost = $hostIdentity
            Mock Get-PdsSecurityHostIdentity { $script:SecurityCoordinatorHost }
            Mock Resolve-PdsSecurityPolicyInternal { $script:SecurityCoordinatorResolved }
            Mock Get-PdsSecurityProfilesInternal { [pscustomobject]@{ role = 'server'; providers = @([pscustomobject]@{ id = 'pds' }) } }
            Mock Get-PdsSecurityWindowsRuntimeRevision { 'native-coordinator-fixture' }
            $fixturePolicy = Join-Path $data.Path 'fixture-policy.json'
            $before = Get-PdsSecurityWindowsControlEvidence
            $prepared = Initialize-PdsSecurityWindowsPolicyToolset -PolicyPath $fixturePolicy -HostIdentity $hostIdentity -Confirm:$false
            ($prepared.providers -join ',') | Should -BeExactly 'pds'
            $outputPath = Join-Path $paths.Root 'coordinator-reports'
            $null = [Pds.Security.NativePath]::CreateSecuredDirectory($outputPath, 'O:BAG:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)')
            $assessment = Invoke-PdsSecurityWindowsAssessmentInternal -PolicyPath $fixturePolicy -HostIdentity $hostIdentity -OutputDirectory $outputPath
            $jq = Join-Path $tools.Path (Get-PdsSecurityReleasePin -Id 'jq-windows-x64').filename
            $reportPath = Join-Path $outputPath $assessment.artifact
            $report = (Read-PdsSecurityAssessmentReport -Path $reportPath -JqExecutable $jq).Report
            $report.host.edition | Should -BeExactly $actualEdition
            $report.scope.privilege | Should -Be 'elevated'
            $report.artifacts.path | Should -Contain 'native/host-binding.json'
            $report.artifacts.path | Should -Contain 'native/policy-input-binding.json'
            $report.checks.Count | Should -Be 3
            # The fixture exercises the exact registered plan protocol on the
            # observed Datacenter edition. All ownership remains unqualified.
            $planPath = Join-Path $outputPath 'reviewed-plan.json'
            $preparedPlan = Invoke-PdsSecurityWindowsPlanOperationInternal -Operation plan -ReportPath $reportPath -OutputPath $planPath -Confirm:$false
            $preparedPlan.actions | Should -Be 0
            $preparedPlan.digest | Should -BeExactly (Get-FileHash -LiteralPath $planPath -Algorithm SHA256).Hash.ToLowerInvariant()
            { Invoke-PdsSecurityWindowsPlanOperationInternal -Operation apply -PlanPath $planPath -ApprovedDigest ('b' * 64) -Confirm:$false } | Should -Throw
            $transaction = Invoke-PdsSecurityWindowsPlanOperationInternal -Operation apply -PlanPath $planPath -ApprovedDigest $preparedPlan.digest -Confirm:$false
            $transaction.state | Should -Be 'verified'
            (Invoke-PdsSecurityWindowsPlanOperationInternal -Operation apply -PlanPath $planPath -ApprovedDigest $preparedPlan.digest -Confirm:$false).transaction_id | Should -BeExactly $transaction.transaction_id
            # Recovery must remain available when the original policy changes.
            Set-PdsSecurityJournal -Directory $data -Name 'fixture-policy.json' -Expected ([IO.File]::ReadAllBytes($fixturePolicy)) -Content ([Text.Encoding]::UTF8.GetBytes('{}')) -Confirm:$false
            { Invoke-PdsSecurityWindowsPlanOperationInternal -Operation apply -PlanPath $planPath -ApprovedDigest $preparedPlan.digest -Confirm:$false } | Should -Throw
            (Invoke-PdsSecurityWindowsPlanOperationInternal -Operation rollback -TransactionId $transaction.transaction_id -Confirm:$false).state | Should -Be 'rolled_back'
            $after = Get-PdsSecurityWindowsControlEvidence
            ($after.native | ConvertTo-Json -Depth 20 -Compress) | Should -BeExactly ($before.native | ConvertTo-Json -Depth 20 -Compress)
        }
        finally {
            if ($data) { Close-PdsSecurityDirectory -Directory $data }
            Close-PdsSecurityDirectory -Directory $tools
        }
    }
}

Describe 'PDS public Windows operation argument contract' {
    It 'returns structured refusal from the checkout process for unqualified setup and user audit scope' {
        $engineName = if ($IsWindows) { 'pwsh.exe' } else { 'pwsh' }
        $engine = Join-Path $PSHOME $engineName
        $cli = Join-Path $PSScriptRoot '../scripts/security.ps1'
        $setup = & $engine -NoLogo -NoProfile -File $cli setup --profile unqualified --json
        $LASTEXITCODE | Should -Be 2
        $setupResult = ($setup -join "`n") | ConvertFrom-Json -ErrorAction Stop
        $setupResult.schema_version | Should -Be 1
        $setupResult.status | Should -Be 'unsupported'
        $audit = & $engine -NoLogo -NoProfile -File $cli audit --policy fixture-policy.json --output fixture-output --target-user fixture --json
        $LASTEXITCODE | Should -Be 2
        $auditResult = ($audit -join "`n") | ConvertFrom-Json -ErrorAction Stop
        $auditResult.status | Should -Be 'unsupported'
        $plan = & $engine -NoLogo -NoProfile -File $cli plan --report invalid.json --output plan.json --json
        $LASTEXITCODE | Should -Be 2
        (($plan -join "`n") | ConvertFrom-Json).status | Should -Be 'invalid'
        $apply = & $engine -NoLogo -NoProfile -File $cli apply --plan plan.json --approve invalid --json
        $LASTEXITCODE | Should -Be 2
        (($apply -join "`n") | ConvertFrom-Json).status | Should -Be 'invalid'
        $rollback = & $engine -NoLogo -NoProfile -File $cli rollback --transaction '../invalid' --json
        $LASTEXITCODE | Should -Be 2
        (($rollback -join "`n") | ConvertFrom-Json).status | Should -Be 'invalid'
    }
}

Describe 'PDS Windows manual plan findings' {
    It 'retains unresolved selected findings without turning them into actions' {
        $report = [pscustomobject]@{ checks = @(
                [pscustomobject]@{ provider = 'pds'; id = 'failed'; selected = $true; waiver = $null; assessment = 'fail' },
                [pscustomobject]@{ provider = 'pds'; id = 'unknown'; selected = $true; waiver = $null; assessment = 'not_checked' },
                [pscustomobject]@{ provider = 'pds'; id = 'passed'; selected = $true; waiver = $null; assessment = 'pass' },
                [pscustomobject]@{ provider = 'pds'; id = 'waived'; selected = $true; waiver = @{ id = 'waiver' }; assessment = 'fail' },
                [pscustomobject]@{ provider = 'pds'; id = 'excluded'; selected = $false; waiver = $null; assessment = 'fail' })
        }
        $findings = @(Get-PdsSecurityWindowsManualFinding -Report $report)
        ($findings.id -join ',') | Should -BeExactly 'failed,unknown'
    }
}

Describe 'PDS individually reversible Windows process creation audit' {
    It 'refuses uncertain local policy ownership and masks that cannot be exactly restored' {
        $fixture = [pscustomobject]@{ present = $true; value = 2; metadata = [pscustomobject]@{ ownership = 'unknown'; policy_binding = $null } }
        $adapter = New-PdsSecurityProcessCreationAdapter -ReadSnapshot ({ $fixture }.GetNewClosure())
        { Get-PdsSecurityProcessCreationPlanAction -Adapter $adapter } | Should -Throw
        $fixture.metadata.ownership = 'local'
        $fixture.metadata.policy_binding = 'a' * 64
        $fixture.value = 0
        { Get-PdsSecurityProcessCreationPlanAction -Adapter $adapter } | Should -Throw
        $fixture.value = 4
        { Get-PdsSecurityProcessCreationPlanAction -Adapter $adapter } | Should -Throw
        $fixture.value = 2
        $action = Get-PdsSecurityProcessCreationPlanAction -Adapter $adapter
        $action.controls | Should -Contain 'windows.process-creation-audit'
        $action.before.value | Should -Be 2
        ($null -eq $action.previous_owner) | Should -BeTrue
        (& ($adapter.RecognizeInterrupted) $action 'fixture' $fixture) | Should -BeFalse
    }

    It 'enables native successful process creation audit and restores the exact disposable fixture and original mask' -Skip:(-not $IsWindows -or $env:PDS_SECURITY_NATIVE_LOCAL_POLICY -ne '1') {
        $original = Get-PdsSecurityProcessCreationAuditMask
        if ($original -notin @(1, 2, 3)) {
            Set-ItResult -Skipped -Because 'The native audit mask has no exactly restorable representation.'
            return
        }
        $management = Get-PdsSecurityWindowsManagementEvidence
        if ($management.domain_join -notin @('workgroup', 'unjoined') -or $management.mdm -eq 'registered') {
            Set-ItResult -Skipped -Because 'The disposable Windows fixture has a management ownership conflict.'
            return
        }
        $fixtureBefore = 2
        $fixtureAfter = 3
        $parent = Open-PdsSecurityDirectory -Path $TestDrive -Private
        try { $directory = New-PdsSecurityRunDirectory -Directory $parent -Name 'native-process-audit-transaction' }
        finally { Close-PdsSecurityDirectory -Directory $parent }
        $handle = $null
        try {
            # The known local ownership record is a fixture-only precondition on
            # a hosted disposable OS. Actual production ownership remains unknown.
            if ($original -ne $fixtureBefore) { Invoke-PdsSecurityProcessCreationAuditPol -Expected $original -Target $fixtureBefore -Confirm:$false }
            (Get-PdsSecurityProcessCreationAuditMask) | Should -Be $fixtureBefore
            $metadata = [pscustomobject]@{ ownership = 'local'; policy_binding = 'a' * 64; scope = 'disposable-native-fixture' }
            $snapshot = { [pscustomobject]@{ present = $true; value = [Pds.Security.NativeAuditPolicy]::ReadProcessCreationFlags(); metadata = $metadata } }.GetNewClosure()
            $enableCommand = Get-Command Enable-PdsSecurityProcessCreationSuccess -ErrorAction Stop
            $restoreCommand = Get-Command Restore-PdsSecurityProcessCreationSuccess -ErrorAction Stop
            $enable = { param ($previous) & $enableCommand -Original $previous -Confirm:$false }.GetNewClosure()
            $restore = { param ($applied, $previous) & $restoreCommand -Applied $applied -Original $previous -Confirm:$false }.GetNewClosure()
            $adapter = New-PdsSecurityProcessCreationAdapter -ReadSnapshot $snapshot -EnableSuccess $enable -RestoreSuccess $restore
            $action = Get-PdsSecurityProcessCreationPlanAction -Adapter $adapter
            Write-PdsSecurityArtifact -Directory $directory -Name 'fixture-operation.lock' -Content ([byte[]]@())
            $handle = [Pds.Security.NativePath]::OpenInput((Join-Path $directory.Path 'fixture-operation.lock'), $true)
            $digest = 'a' * 64
            $context = [pscustomobject]@{
                host_binding = $digest; scope = [pscustomobject]@{ kind = 'machine'; principal = $null; privilege = 'elevated' }
                policy = [pscustomobject]@{ id = 'process-audit-fixture'; revision = '1'; digest = $digest }; report_id = 'fixture-report'; report_digest = $digest
                tools = @([pscustomobject]@{ id = 'pds'; version = '1'; content_digest = $digest })
            }
            $store = Get-PdsSecurityTransactionStoreInternal -Directory $directory -LockHandle $handle -Context ({ $context }.GetNewClosure()) -AdapterFor ({ $adapter }.GetNewClosure())
            $plan = [pscustomobject]@{
                schema_version = 1; plan_id = 'process-creation-fixture'; created_at = [DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')
                host_binding = $context.host_binding; scope = $context.scope; policy = $context.policy; report_id = $context.report_id; report_digest = $context.report_digest
                tools = $context.tools; actions = @($action)
            }
            $approval = Register-PdsSecurityPlanInternal -Store $store -Plan $plan
            { Invoke-PdsSecurityPlanInternal -Store $store -PlanId $plan.plan_id -ApprovedDigest ('b' * 64) -Confirm:$false } | Should -Throw
            Invoke-PdsSecurityPlanInternal -Store $store -PlanId $plan.plan_id -ApprovedDigest $approval -WhatIf | Out-Null
            (Get-PdsSecurityProcessCreationAuditMask) | Should -Be $fixtureBefore
            $transaction = Invoke-PdsSecurityPlanInternal -Store $store -PlanId $plan.plan_id -ApprovedDigest $approval -Confirm:$false
            $transaction.state | Should -Be 'verified'
            try {
                (Get-PdsSecurityProcessCreationAuditMask) | Should -Be $fixtureAfter
                $auditpol = Join-Path ([Environment]::GetFolderPath('System')) 'auditpol.exe'
                $auditPath = Join-Path $directory.Path 'verified-audit.csv'
                & $auditpol /backup "/file:$auditPath" | Out-Null
                $LASTEXITCODE | Should -Be 0
                $row = @(Import-Csv -LiteralPath $auditPath | Where-Object { $_.'Policy Target' -eq 'System' -and $_.'Subcategory GUID' -eq '{0CCE922B-69AE-11D9-BED3-505054503030}' })
                $row.Count | Should -Be 1
                ([int]$row[0].'Setting Value' -band 3) | Should -Be ($fixtureAfter -band 3)
                (Invoke-PdsSecurityPlanInternal -Store $store -PlanId $plan.plan_id -ApprovedDigest $approval -Confirm:$false).transaction_id | Should -BeExactly $transaction.transaction_id
            }
            finally { (Undo-PdsSecurityPlanInternal -Store $store -TransactionId $transaction.transaction_id -Confirm:$false).state | Should -Be 'rolled_back' }
            (Get-PdsSecurityProcessCreationAuditMask) | Should -Be $fixtureBefore
        }
        finally {
            if ($handle) { $handle.Dispose() }
            Close-PdsSecurityDirectory -Directory $directory
            $current = Get-PdsSecurityProcessCreationAuditMask
            if ($current -ne $original -and $current -in @($fixtureBefore, $fixtureAfter)) {
                Invoke-PdsSecurityProcessCreationAuditPol -Expected $current -Target $original -Confirm:$false
            }
            (Get-PdsSecurityProcessCreationAuditMask) | Should -Be $original
        }
    }
}

Describe 'PDS individually reversible Windows inactivity policy' {
    It 'refuses unknown ownership and retains an already stricter nonzero value' {
        $fixture = [pscustomobject]@{ present = $true; value = 300; metadata = [pscustomobject]@{ key_present = $true; kind = 'DWord'; ownership = 'unknown'; policy_binding = $null } }
        $adapter = New-PdsSecurityInactivityAdapter -ReadSnapshot ({ $fixture }.GetNewClosure())
        { Get-PdsSecurityInactivityPlanAction -Adapter $adapter -Limit 900 } | Should -Throw
        $fixture.metadata.ownership = 'local'
        $fixture.metadata.policy_binding = 'a' * 64
        $action = Get-PdsSecurityInactivityPlanAction -Adapter $adapter -Limit 900
        (& ($adapter.Satisfied) $action $fixture) | Should -BeTrue
        (& ($adapter.RecognizeInterrupted) $action 'fixture' $fixture) | Should -BeFalse
    }

    It 'sets the native DWORD inactivity limit and exactly restores absent and present disposable fixture values' -Skip:(-not $IsWindows -or $env:PDS_SECURITY_NATIVE_LOCAL_POLICY -ne '1') {
        $initial = Get-PdsSecurityInactivitySnapshot
        if (-not $initial.metadata.key_present -or ($initial.present -and ($initial.metadata.kind -cne 'DWord' -or $initial.value -lt 0))) {
            Set-ItResult -Skipped -Because 'The native inactivity source has no exactly restorable representation.'
            return
        }
        $management = Get-PdsSecurityWindowsManagementEvidence
        if ($management.domain_join -notin @('workgroup', 'unjoined') -or $management.mdm -eq 'registered') {
            Set-ItResult -Skipped -Because 'The disposable Windows fixture has a management ownership conflict.'
            return
        }
        $parent = Open-PdsSecurityDirectory -Path $TestDrive -Private
        try { $directory = New-PdsSecurityRunDirectory -Directory $parent -Name 'native-inactivity-transaction' }
        finally { Close-PdsSecurityDirectory -Directory $parent }
        $handle = $null
        $registryPath = 'SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System'
        $fixtureWrite = {
            param ([bool]$present, [AllowNull()]$value)
            $base = [Microsoft.Win32.RegistryKey]::OpenBaseKey([Microsoft.Win32.RegistryHive]::LocalMachine, [Microsoft.Win32.RegistryView]::Registry64)
            try {
                $key = $base.OpenSubKey($registryPath, $true)
                try {
                    if ($present) { $key.SetValue('InactivityTimeoutSecs', [int]$value, [Microsoft.Win32.RegistryValueKind]::DWord) }
                    else { $key.DeleteValue('InactivityTimeoutSecs', $false) }
                }
                finally { $key.Dispose() }
            }
            finally { $base.Dispose() }
        }.GetNewClosure()
        try {
            # This ownership assertion is confined to the hosted disposable VM.
            # Production native evidence still requires independent local provenance.
            $readCommand = Get-Command Get-PdsSecurityInactivitySnapshot -ErrorAction Stop
            $setCommand = Get-Command Set-PdsSecurityInactivityControl -ErrorAction Stop
            $restoreCommand = Get-Command Restore-PdsSecurityInactivityControl -ErrorAction Stop
            $read = {
                $state = & $readCommand
                $state.metadata.ownership = 'local'
                $state.metadata.policy_binding = 'a' * 64
                $state
            }.GetNewClosure()
            $set = { param ($before, $limit) & $setCommand -Before $before -Limit $limit -Confirm:$false }.GetNewClosure()
            $restore = { param ($before, $expected) & $restoreCommand -Before $before -Expected $expected -Confirm:$false }.GetNewClosure()
            $adapter = New-PdsSecurityInactivityAdapter -ReadSnapshot $read -SetLimit $set -RestoreLimit $restore
            Write-PdsSecurityArtifact -Directory $directory -Name 'fixture-operation.lock' -Content ([byte[]]@())
            $handle = [Pds.Security.NativePath]::OpenInput((Join-Path $directory.Path 'fixture-operation.lock'), $true)
            $digest = 'a' * 64
            $context = [pscustomobject]@{
                host_binding = $digest; scope = [pscustomobject]@{ kind = 'machine'; principal = $null; privilege = 'elevated' }
                policy = [pscustomobject]@{ id = 'inactivity-fixture'; revision = '1'; digest = $digest }; report_id = 'fixture-report'; report_digest = $digest
                tools = @([pscustomobject]@{ id = 'pds'; version = '1'; content_digest = $digest })
            }
            $store = Get-PdsSecurityTransactionStoreInternal -Directory $directory -LockHandle $handle -Context ({ $context }.GetNewClosure()) -AdapterFor ({ $adapter }.GetNewClosure())
            foreach ($state in @([pscustomobject]@{ present = $false; value = $null }, [pscustomobject]@{ present = $true; value = 1800 })) {
                & $fixtureWrite $state.present $state.value
                $fixture = & $read
                $action = Get-PdsSecurityInactivityPlanAction -Adapter $adapter -Limit 900
                $plan = [pscustomobject]@{
                    schema_version = 1; plan_id = 'inactivity-' + [Guid]::NewGuid().ToString('N'); created_at = [DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')
                    host_binding = $context.host_binding; scope = $context.scope; policy = $context.policy; report_id = $context.report_id; report_digest = $context.report_digest
                    tools = $context.tools; actions = @($action)
                }
                $approval = Register-PdsSecurityPlanInternal -Store $store -Plan $plan
                Invoke-PdsSecurityPlanInternal -Store $store -PlanId $plan.plan_id -ApprovedDigest $approval -WhatIf | Out-Null
                (Test-PdsSecurityTransactionEquality (& $read) $fixture) | Should -BeTrue
                $transaction = Invoke-PdsSecurityPlanInternal -Store $store -PlanId $plan.plan_id -ApprovedDigest $approval -Confirm:$false
                try {
                    $transaction.state | Should -Be 'verified'
                    (Get-ItemPropertyValue -LiteralPath 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System' -Name 'InactivityTimeoutSecs' -ErrorAction Stop) | Should -Be 900
                    (Get-PdsSecurityInactivityState).kind | Should -Be 'DWord'
                }
                finally { (Undo-PdsSecurityPlanInternal -Store $store -TransactionId $transaction.transaction_id -Confirm:$false).state | Should -Be 'rolled_back' }
                (Test-PdsSecurityTransactionEquality (& $read) $fixture) | Should -BeTrue
            }
        }
        finally {
            if ($handle) { $handle.Dispose() }
            Close-PdsSecurityDirectory -Directory $directory
            $current = Get-PdsSecurityInactivitySnapshot
            if (-not (Test-PdsSecurityTransactionEquality $current $initial) -and $current.metadata.key_present -and
                (-not $current.present -or ($current.metadata.kind -ceq 'DWord' -and $current.value -in @(900, 1800)))) {
                & $fixtureWrite $initial.present $initial.value
            }
            (Test-PdsSecurityTransactionEquality (Get-PdsSecurityInactivitySnapshot) $initial) | Should -BeTrue
        }
    }
}
