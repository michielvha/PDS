BeforeAll {
    $script:SecurityRoot = Join-Path -Path $PSScriptRoot -ChildPath '../module/Private/Security'
    . (Join-Path $script:SecurityRoot 'Profiles.ps1')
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

    It 'uses the identical shared policy validator for Windows inputs' -Skip:(-not (Get-Command jq -ErrorAction SilentlyContinue)) {
        $digest = 'a' * 64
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
        $jqExecutable = (Get-Command jq -ErrorAction Stop).Source
        $resolved = Resolve-PdsSecurityPolicyInternal -PolicyPath $policyPath -HostPath $hostPath -JqExecutable $jqExecutable -Date '2026-12-19'
        $resolved.policy.id | Should -Be 'fixture-policy'
        $policy.rules[0].expected = 0
        $policy | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $policyPath -Encoding utf8
        { Resolve-PdsSecurityPolicyInternal -PolicyPath $policyPath -HostPath $hostPath -JqExecutable $jqExecutable -Date '2026-12-19' } | Should -Throw
    }
}
