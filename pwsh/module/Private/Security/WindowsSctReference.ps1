function Get-PdsSecurityMicrosoftBaselinePin {
    param ([Parameter(Mandatory)][ValidateSet('microsoft-sct-25h2', 'microsoft-sct-2022', 'microsoft-sct-2025')][string]$Id)
    $manifest = (Read-PdsSecurityPolicyDocument -Path (Join-Path (Get-PdsSecurityDataDirectory) 'windows-baseline-sources.json')) | ConvertFrom-Json -ErrorAction Stop
    $candidates = @($manifest.archives | Where-Object id -CEQ $Id)
    if ($manifest.schema_version -ne 1 -or $candidates.Count -ne 1) { throw 'The Microsoft baseline source identity is unavailable or ambiguous.' }
    $pin = $candidates[0]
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
