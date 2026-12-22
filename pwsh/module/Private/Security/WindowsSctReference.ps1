function Get-PdsSecurityMicrosoftBaselinePin {
    param ([Parameter(Mandatory)][ValidateSet('microsoft-sct-25h2', 'microsoft-sct-2022', 'microsoft-sct-2025')][string]$Id)
    $manifest = (Read-PdsSecurityPolicyDocument -Path (Join-Path (Get-PdsSecurityDataDirectory) 'windows-baseline-sources.json')) | ConvertFrom-Json -ErrorAction Stop
    $candidates = @($manifest.archives | Where-Object id -CEQ $Id)
    if ($manifest.schema_version -ne 1 -or $candidates.Count -ne 1) { throw 'The Microsoft baseline source identity is unavailable or ambiguous.' }
    $pin = $candidates[0]
    $reference = @((Get-PdsSecuritySourceManifest).references | Where-Object id -CEQ $Id)
    if ($reference.Count -ne 1 -or $reference[0].source -cne 'microsoft-sct-reference' -or
        $reference[0].release -cne $pin.release -or $reference[0].sha256 -cne $pin.policy_sha256) {
        throw 'Microsoft reference content differs from the shared policy source lock.'
    }
    $uri = [Uri]$pin.url
    if ($uri.Scheme -cne 'https' -or $uri.Host -cne 'download.microsoft.com' -or $uri.Query -or $uri.Fragment -or $uri.UserInfo -or
        [Uri]::UnescapeDataString([IO.Path]::GetFileName($uri.AbsolutePath)) -cne $pin.publisher_filename -or $pin.filename -cne "$Id.zip" -or
        $pin.archive_sha256 -cnotmatch '^[a-f0-9]{64}$' -or $pin.policy_sha256 -cnotmatch '^[a-f0-9]{64}$' -or
        $pin.archive_bytes -lt 1 -or $pin.archive_bytes -gt 8MB -or $pin.policy_bytes -lt 1 -or $pin.policy_bytes -gt 4MB) {
        throw 'Invalid pinned Microsoft baseline identity.'
    }
    $pin
}

function ConvertFrom-PdsSecurityMicrosoftPolicyRuleSet {
    param ([Parameter(Mandatory)][byte[]]$Content, [Parameter(Mandatory)][psobject]$Pin)
    if ($Content.LongLength -ne $Pin.policy_bytes -or (Get-PdsSecurityByteDigest -Content $Content) -cne $Pin.policy_sha256) {
        throw 'The native Policy Analyzer reference differs from the pinned content identity.'
    }
    $settings = [Xml.XmlReaderSettings]::new()
    $settings.DtdProcessing = [Xml.DtdProcessing]::Prohibit
    $settings.XmlResolver = $null
    $settings.MaxCharactersInDocument = 4MB
    $settings.IgnoreWhitespace = $false
    $settings.IgnoreComments = $true
    $stream = [IO.MemoryStream]::new($Content)
    $reader = [Xml.XmlReader]::Create($stream, $settings)
    try {
        $document = [Xml.XmlDocument]::new()
        $document.XmlResolver = $null
        $document.PreserveWhitespace = $true
        $document.Load($reader)
    }
    finally {
        $reader.Dispose()
        $stream.Dispose()
    }
    if ($document.DocumentElement.LocalName -cne 'PolicyRules' -or $document.DocumentElement.NamespaceURI -or $document.DocumentElement.Attributes.Count) { throw 'Unexpected Microsoft Policy Analyzer reference schema.' }
    $fieldsByType = @{
        ComputerConfig   = @('Key', 'Value', 'RegType', 'RegData', 'PolicyName', 'SourceFile')
        UserConfig       = @('Key', 'Value', 'RegType', 'RegData', 'PolicyName', 'SourceFile')
        SecurityTemplate = @('LineItem', 'PolicyName', 'SourceFile')
        AuditSubcategory = @('GUID', 'Name', 'Setting', 'PolicyName', 'SourceFile')
        'CSE-Machine'    = @('GUID', 'Name')
        'CSE-User'       = @('GUID', 'Name')
    }
    $rules = [Collections.Generic.List[object]]::new()
    $extensions = [Collections.Generic.List[object]]::new()
    $identities = [Collections.Generic.HashSet[string]]::new([StringComparer]::Ordinal)
    $typeCounts = [Collections.Generic.Dictionary[string, int]]::new([StringComparer]::Ordinal)
    $policies = [Collections.Generic.Dictionary[string, int]]::new([StringComparer]::Ordinal)
    $sections = [Collections.Generic.Dictionary[string, int]]::new([StringComparer]::Ordinal)
    foreach ($node in $document.DocumentElement.ChildNodes) {
        if ($node.NodeType -in @([Xml.XmlNodeType]::Whitespace, [Xml.XmlNodeType]::SignificantWhitespace)) { continue }
        $kind = $node.LocalName
        if ($node.NodeType -ne [Xml.XmlNodeType]::Element -or $kind -cnotin @($fieldsByType.Keys) -or $node.NamespaceURI) {
            throw 'Unexpected Microsoft reference record type.'
        }
        $section = $null
        if ($kind -ceq 'SecurityTemplate') {
            $section = $node.GetAttribute('Section')
            if ($node.Attributes.Count -ne 1 -or $section -cnotin @('Registry Values', 'Privilege Rights', 'System Access', 'Service General Setting')) {
                throw 'Unexpected Microsoft security template section.'
            }
            $sections[$section] = if ($sections.ContainsKey($section)) { $sections[$section] + 1 } else { 1 }
        }
        elseif ($node.Attributes.Count -ne 0) { throw 'Unexpected Microsoft reference record attributes.' }
        $fields = [Collections.Generic.Dictionary[string, string]]::new([StringComparer]::Ordinal)
        foreach ($child in $node.ChildNodes) {
            if ($child.NodeType -in @([Xml.XmlNodeType]::Whitespace, [Xml.XmlNodeType]::SignificantWhitespace)) { continue }
            if ($child.NodeType -ne [Xml.XmlNodeType]::Element -or $child.Attributes.Count -ne 0 -or
                $child.NamespaceURI -or $child.LocalName -cnotin $fieldsByType[$kind] -or $fields.ContainsKey($child.LocalName) -or
                @($child.ChildNodes | Where-Object NodeType -EQ ([Xml.XmlNodeType]::Element)).Count) {
                throw 'Malformed or ambiguous Microsoft reference record.'
            }
            $fields.Add($child.LocalName, $child.InnerText)
        }
        if ($fields.Count -ne $fieldsByType[$kind].Count) { throw 'Incomplete Microsoft reference record.' }
        $typeCounts[$kind] = if ($typeCounts.ContainsKey($kind)) { $typeCounts[$kind] + 1 } else { 1 }
        if ($kind -cin @('CSE-Machine', 'CSE-User')) {
            $extensions.Add([pscustomobject]@{ kind = $kind; guid = $fields['GUID']; name = $fields['Name'] })
            continue
        }
        $policy = $fields['PolicyName']
        if (-not $policy -or -not $fields['SourceFile']) { throw 'The source GPO identity is unavailable.' }
        $policies[$policy] = if ($policies.ContainsKey($policy)) { $policies[$policy] + 1 } else { 1 }
        if ($kind -cin @('ComputerConfig', 'UserConfig')) {
            $resource = @($fields['Key'].ToLowerInvariant(), $fields['Value'].ToLowerInvariant())
            $setting = [pscustomobject]@{ key = $fields['Key']; value = $fields['Value']; type = $fields['RegType']; data = $fields['RegData'] }
        }
        elseif ($kind -ceq 'SecurityTemplate') {
            $resource = @($section.ToLowerInvariant(), ($fields['LineItem'] -split '=', 2)[0].Trim().ToLowerInvariant())
            $setting = [pscustomobject]@{ section = $section; line = $fields['LineItem'] }
        }
        else {
            $resource = @($fields['GUID'].ToLowerInvariant())
            $setting = [pscustomobject]@{ guid = $fields['GUID']; name = $fields['Name']; setting = $fields['Setting'] }
        }
        $identity = [ordered]@{ kind = $kind; policy = $policy.ToLowerInvariant(); resource = $resource }
        $id = 'sct-' + (Get-PdsSecurityByteDigest -Content ([Text.Encoding]::UTF8.GetBytes(($identity | ConvertTo-Json -Depth 10 -Compress))))
        if (-not $identities.Add($id)) { throw 'Duplicate Microsoft reference control identity.' }
        $rules.Add([pscustomobject]@{ id = $id; kind = $kind; policy = $policy; scope = if ($kind -ceq 'UserConfig') { 'user' } else { 'machine' }; setting = $setting })
    }
    if ($rules.Count -ne $Pin.rule_count -or $extensions.Count -ne $Pin.extension_count -or
        $typeCounts.Count -ne @($Pin.type_counts.PSObject.Properties).Count -or $policies.Count -ne @($Pin.policy_counts.PSObject.Properties).Count -or
        $sections.Count -ne @($Pin.section_counts.PSObject.Properties).Count) {
        throw 'Microsoft reference inventory differs from the published baseline.'
    }
    foreach ($field in $Pin.type_counts.PSObject.Properties) {
        if (-not $typeCounts.ContainsKey($field.Name) -or $typeCounts[$field.Name] -ne $field.Value) { throw 'Microsoft reference type inventory changed.' }
    }
    foreach ($field in $Pin.policy_counts.PSObject.Properties) {
        if (-not $policies.ContainsKey($field.Name) -or $policies[$field.Name] -ne $field.Value) { throw 'Microsoft source GPO selection inventory changed.' }
    }
    foreach ($field in $Pin.section_counts.PSObject.Properties) {
        if (-not $sections.ContainsKey($field.Name) -or $sections[$field.Name] -ne $field.Value) { throw 'Microsoft security template section inventory changed.' }
    }
    [pscustomobject]@{ release = $Pin.release; archive_sha256 = $Pin.archive_sha256; policy_sha256 = $Pin.policy_sha256; rules = $rules.ToArray(); extensions = $extensions.ToArray() }
}

function Get-PdsSecurityMicrosoftBaselineInventory {
    param ([Parameter(Mandatory)][psobject]$Pin, [Parameter(Mandatory)][psobject]$Directory)
    $bytes = Read-PdsSecurityArtifact -Directory $Directory -Name $Pin.filename -MaxBytes 8MB
    if ($bytes.LongLength -ne $Pin.archive_bytes -or (Get-PdsSecurityByteDigest -Content $bytes) -cne $Pin.archive_sha256) {
        throw 'The Microsoft baseline archive differs from the pinned reference.'
    }
    $stream = [IO.MemoryStream]::new($bytes)
    $archive = [IO.Compression.ZipArchive]::new($stream, [IO.Compression.ZipArchiveMode]::Read, $false)
    try {
        $members = @($archive.Entries | Where-Object FullName -CEQ $Pin.policy_member)
        if ($archive.Entries.Count -ne $Pin.archive_entries -or $members.Count -ne 1 -or $members[0].Length -ne $Pin.policy_bytes) {
            throw 'The Microsoft reference archive member inventory changed.'
        }
        $member = $members[0].Open()
        $buffer = [IO.MemoryStream]::new()
        try {
            $member.CopyTo($buffer)
            ConvertFrom-PdsSecurityMicrosoftPolicyRuleSet -Content $buffer.ToArray() -Pin $Pin
        }
        finally {
            $buffer.Dispose()
            $member.Dispose()
        }
    }
    finally {
        $archive.Dispose()
        $stream.Dispose()
    }
}

function Initialize-PdsSecurityMicrosoftBaselineReference {
    [CmdletBinding(SupportsShouldProcess)]
    param ([Parameter(Mandatory)][psobject]$Pin, [Parameter(Mandatory)][psobject]$Directory, [string]$OfflineDirectory)
    if (Test-Path -LiteralPath (Join-Path $Directory.Path $Pin.filename)) {
        return (Get-PdsSecurityMicrosoftBaselineInventory -Pin $Pin -Directory $Directory)
    }
    if (-not $PSCmdlet.ShouldProcess($Pin.filename, 'Acquire the exact publisher reference data')) { return }
    if ($OfflineDirectory) {
        $offline = Open-PdsSecurityDirectory -Path $OfflineDirectory
        try { $bytes = Read-PdsSecurityArtifact -Directory $offline -Name $Pin.filename -MaxBytes 8MB }
        finally { Close-PdsSecurityDirectory -Directory $offline }
    }
    else {
        $client = [Net.Http.HttpClient]::new()
        try {
            $client.Timeout = [TimeSpan]::FromSeconds(60)
            $client.MaxResponseContentBufferSize = 8MB
            $response = $client.GetAsync([Uri]$Pin.url).GetAwaiter().GetResult()
            try {
                $null = $response.EnsureSuccessStatusCode()
                if ($response.RequestMessage.RequestUri.Scheme -cne 'https' -or $response.RequestMessage.RequestUri.Host -cne 'download.microsoft.com') {
                    throw 'Microsoft reference download left the pinned publisher origin.'
                }
                $bytes = $response.Content.ReadAsByteArrayAsync().GetAwaiter().GetResult()
            }
            finally { $response.Dispose() }
        }
        finally { $client.Dispose() }
    }
    if ($bytes.LongLength -ne $Pin.archive_bytes -or (Get-PdsSecurityByteDigest -Content $bytes) -cne $Pin.archive_sha256) {
        throw 'The Microsoft baseline archive differs from the pinned reference.'
    }
    # The archive is data-only. Never extract or execute bundled GPO scripts.
    Write-PdsSecurityArtifact -Directory $Directory -Name $Pin.filename -Content $bytes
    Get-PdsSecurityMicrosoftBaselineInventory -Pin $Pin -Directory $Directory
}

function Get-PdsSecurityMicrosoftBaselinePolicyName {
    param ([psobject]$Pin, [ValidateSet('workstation', 'server')][string]$Role)
    if ($Role -ceq 'workstation' -and $Pin.release -ceq '25H2') {
        return @('MSFT Windows 11 25H2 - Computer', 'MSFT Windows 11 25H2 - User', 'MSFT Windows 11 25H2 - BitLocker',
            'MSFT Windows 11 25H2 - Credential Guard', 'MSFT Windows 11 25H2 - Defender Antivirus')
    }
    if ($Role -ceq 'server' -and $Pin.release -cin @('2022', '2602')) {
        $prefix = if ($Pin.release -ceq '2022') { 'MSFT Windows Server 2022' } else { 'MSFT Windows Server 2025 v2602' }
        return @("$prefix - Member Server", "$prefix - Member Server Credential Guard", "$prefix - Defender Antivirus")
    }
    throw 'The Microsoft reference baseline differs from the selected local role.'
}

function Get-PdsSecurityMicrosoftRegistryObservation {
    param ([psobject]$Setting, [string]$TargetSid)
    # These relative registry paths originate exclusively in a verified
    # publisher reference. No arbitrary policy-supplied key is executed.
    if ($Setting.key -notmatch '^(SOFTWARE|SYSTEM)\\' -or $Setting.type -cnotin @('REG_DWORD', 'REG_SZ')) {
        return [pscustomobject]@{ assessment = 'not_checked'; expected = $null; observed = $null; reason = 'unsupported_reference_type' }
    }
    $hive = [Microsoft.Win32.RegistryHive]::LocalMachine
    $path = $Setting.key
    if ($TargetSid) {
        if ($TargetSid -cnotmatch '^S-\d+(?:-\d+)+$') { throw 'An exact selected native user SID is required.' }
        $hive = [Microsoft.Win32.RegistryHive]::Users
        $path = "$TargetSid\$path"
    }
    $base = [Microsoft.Win32.RegistryKey]::OpenBaseKey($hive, [Microsoft.Win32.RegistryView]::Registry64)
    try {
        $key = $base.OpenSubKey($path, $false)
        if (-not $key) { return [pscustomobject]@{ assessment = 'not_checked'; expected = $null; observed = $null; reason = 'native_registry_key_absent' } }
        try {
            if ($Setting.value -notin $key.GetValueNames()) {
                return [pscustomobject]@{ assessment = 'not_checked'; expected = $null; observed = $null; reason = 'native_registry_value_absent' }
            }
            $kind = $key.GetValueKind($Setting.value)
            if ($Setting.type -ceq 'REG_DWORD' -and $kind -eq [Microsoft.Win32.RegistryValueKind]::DWord) {
                $expected = [uint32]0
                if (-not [uint32]::TryParse($Setting.data, [ref]$expected)) { throw 'Unexpected pinned DWORD reference representation.' }
                $raw = $key.GetValue($Setting.value, $null, [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
                if ($raw -isnot [int]) { throw 'Ambiguous native DWORD value.' }
                $observed = [BitConverter]::ToUInt32([BitConverter]::GetBytes($raw), 0)
                $assessment = if ($observed -eq $expected) { 'pass' } else { 'fail' }
                return [pscustomobject]@{ assessment = $assessment; expected = $expected; observed = $observed; reason = 'native_registry_dword_read' }
            }
            if ($Setting.type -ceq 'REG_SZ' -and $kind -eq [Microsoft.Win32.RegistryValueKind]::String) {
                $raw = $key.GetValue($Setting.value, $null, [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
                # Compare strings without exporting potentially sensitive local data.
                if ($raw -isnot [string]) { throw 'Ambiguous native string value.' }
                $assessment = if ($raw -ceq $Setting.data) { 'pass' } else { 'fail' }
                return [pscustomobject]@{ assessment = $assessment; expected = $null; observed = $null; reason = 'native_registry_string_comparison' }
            }
            [pscustomobject]@{ assessment = 'fail'; expected = $null; observed = $null; reason = 'native_registry_value_type_differs' }
        }
        finally { $key.Dispose() }
    }
    finally { $base.Dispose() }
}

function Get-PdsSecurityMicrosoftBaselineObservation {
    param ([psobject]$Rule, [string[]]$SelectedPolicy, [string]$TargetSid)
    if ($Rule.policy -cnotin $SelectedPolicy) {
        return [pscustomobject]@{ assessment = 'not_checked'; expected = $null; observed = $null; reason = 'source_policy_outside_selected_role' }
    }
    try {
        if ($Rule.kind -ceq 'ComputerConfig') {
            return (Get-PdsSecurityMicrosoftRegistryObservation -Setting $Rule.setting)
        }
        if ($Rule.kind -ceq 'UserConfig' -and $TargetSid) {
            return (Get-PdsSecurityMicrosoftRegistryObservation -Setting $Rule.setting -TargetSid $TargetSid)
        }
        if ($Rule.kind -ceq 'SecurityTemplate' -and $Rule.setting.section -ceq 'Registry Values' -and
            $Rule.setting.line -ceq 'MACHINE\Software\Microsoft\Windows\CurrentVersion\Policies\System\InactivityTimeoutSecs=4,900') {
            $native = Get-PdsSecurityInactivityState
            if ($native.present -and $native.kind -ceq 'DWord' -and $native.value -is [int]) {
                $assessment = if ($native.value -eq 900) { 'pass' } else { 'fail' }
                return [pscustomobject]@{ assessment = $assessment; expected = 900; observed = $native.value; reason = 'native_inactivity_value_read' }
            }
            return [pscustomobject]@{ assessment = 'not_checked'; expected = 900; observed = $null; reason = 'native_inactivity_value_unavailable' }
        }
        if ($Rule.kind -ceq 'AuditSubcategory' -and $Rule.setting.guid -eq '{0CCE922B-69AE-11D9-BED3-505054503030}' -and $Rule.setting.setting -ceq '1') {
            $native = Get-PdsSecurityProcessCreationAuditMask
            if ($native -notin @(0, 1, 2, 3, 4)) { throw 'Unexpected native process creation audit options.' }
            $assessment = if ($native -eq 1) { 'pass' } else { 'fail' }
            return [pscustomobject]@{ assessment = $assessment; expected = 1; observed = [int]$native; reason = 'native_process_creation_audit_mask_read' }
        }
        [pscustomobject]@{ assessment = 'not_checked'; expected = $null; observed = $null; reason = 'native_reference_adapter_unqualified' }
    }
    catch {
        [pscustomobject]@{ assessment = 'error'; expected = $null; observed = $null; reason = 'native_reference_read_failed' }
    }
}
