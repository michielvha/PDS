function Get-PdsSecurityLgpoLock {
    [CmdletBinding()]
    param ()
    $directory = Open-PdsSecurityDirectory -Path (Get-PdsSecurityDataDirectory)
    try {
        $document = [Text.Encoding]::UTF8.GetString((Read-PdsSecurityArtifact -Directory $directory -Name 'windows-tool-lock.json' -MaxBytes 64KB)) | ConvertFrom-Json -ErrorAction Stop
        $pin = $document.lgpo
        if ($document.schema_version -ne 1 -or $pin.registry -cne 'https://community.chocolatey.org/api/v2/' -or $pin.package -cne 'lgpo' -or
            $pin.version -cne $pin.qualified_package_version -or $pin.version -cnotmatch '^\d+\.\d+\.\d+$' -or
            $pin.release -cne '3.0' -or $pin.file_version -cne '3.0.2004.13001' -or $pin.url -cne 'https://download.microsoft.com/download/8/5/C/85C25433-A1B0-4FFA-9429-7E023E7DA8D8/LGPO.zip' -or
            $pin.executable_member -cne 'LGPO_30/LGPO.exe' -or $pin.archive_bytes -le 0 -or $pin.archive_bytes -gt 8MB -or
            $pin.executable_bytes -le 0 -or $pin.executable_bytes -gt 8MB -or
            $pin.archive_sha256 -cnotmatch '^[a-f0-9]{64}$' -or $pin.executable_sha256 -cnotmatch '^[a-f0-9]{64}$' -or $pin.signer_sha256 -cnotmatch '^[a-f0-9]{64}$') {
            throw 'The Windows local policy tool release requires independent qualification.'
        }
        $pin
    }
    finally { Close-PdsSecurityDirectory -Directory $directory }
}

function Get-PdsSecurityLgpoIdentity {
    [CmdletBinding()]
    param ([Parameter(Mandatory)][psobject]$Directory)
    $pin = Get-PdsSecurityLgpoLock
    Assert-PdsSecurityDirectoryCurrent -Directory $Directory
    if (-not $Directory.Private) { throw 'Local policy tool verification requires a private source directory.' }
    $path = Join-Path $Directory.Path 'LGPO.exe'
    $handle = [Pds.Security.NativePath]::OpenInput($path, $false)
    try {
        $bytes = Read-PdsSecurityArtifact -Directory $Directory -Name 'LGPO.exe' -MaxBytes 8MB
        if ($bytes.LongLength -ne $pin.executable_bytes -or (Get-PdsSecurityByteDigest -Content $bytes) -cne $pin.executable_sha256) {
            throw 'Local policy executable differs from the verified release.'
        }
        $signature = Microsoft.PowerShell.Security\Get-AuthenticodeSignature -LiteralPath $path -ErrorAction Stop
        if ($signature.Status -ne 'Valid' -or -not $signature.SignerCertificate -or
            (Get-PdsSecurityByteDigest -Content $signature.SignerCertificate.RawData) -cne $pin.signer_sha256) {
            throw 'Local policy tool Authenticode identity is not verified.'
        }
        $version = [Diagnostics.FileVersionInfo]::GetVersionInfo($path)
        if ($version.FileVersion -cne $pin.file_version) { throw 'Unexpected local policy tool file version.' }
        Assert-PdsSecurityDirectoryCurrent -Directory $Directory
        [pscustomobject]@{
            id             = 'lgpo'
            release        = $pin.release
            file_version   = $version.FileVersion
            archive_sha256 = $pin.archive_sha256
            content_sha256 = $pin.executable_sha256
            signer_sha256  = $pin.signer_sha256
            status         = 'Valid'
        }
    }
    finally { $handle.Dispose() }
}

function Save-PdsSecurityLgpoTool {
    [CmdletBinding(SupportsShouldProcess)]
    param (
        [Parameter(Mandatory)][psobject]$Destination,
        [string]$OfflineDirectory
    )
    $pin = Get-PdsSecurityLgpoLock
    Assert-PdsSecurityDirectoryCurrent -Directory $Destination
    if (-not $Destination.Private) { throw 'Local policy tool acquisition requires private storage.' }
    if (-not $PSCmdlet.ShouldProcess($Destination.Path, 'Stage verified Microsoft LGPO tool')) { return }
    if ($PSBoundParameters.ContainsKey('OfflineDirectory')) {
        $offline = Open-PdsSecurityDirectory -Path $OfflineDirectory -Private
        try { $bytes = Read-PdsSecurityArtifact -Directory $offline -Name 'LGPO.zip' -MaxBytes 8MB }
        finally { Close-PdsSecurityDirectory -Directory $offline }
    }
    else {
        Add-Type -AssemblyName System.Net.Http
        $client = [Net.Http.HttpClient]::new()
        $response = $null
        try {
            $client.Timeout = [TimeSpan]::FromSeconds(60)
            $client.MaxResponseContentBufferSize = 8MB
            $response = $client.GetAsync($pin.url).GetAwaiter().GetResult()
            $null = $response.EnsureSuccessStatusCode()
            if ($response.RequestMessage.RequestUri.Scheme -cne 'https' -or $response.RequestMessage.RequestUri.Host -cne 'download.microsoft.com') {
                throw 'Unexpected local policy tool source redirect.'
            }
            $bytes = $response.Content.ReadAsByteArrayAsync().GetAwaiter().GetResult()
        }
        finally {
            if ($response) { $response.Dispose() }
            $client.Dispose()
        }
    }
    if ($bytes.LongLength -ne $pin.archive_bytes -or (Get-PdsSecurityByteDigest -Content $bytes) -cne $pin.archive_sha256) {
        throw 'Microsoft LGPO archive differs from the pinned independently verified checksum.'
    }
    Add-Type -AssemblyName System.IO.Compression
    $stream = [IO.MemoryStream]::new($bytes)
    $archive = [IO.Compression.ZipArchive]::new($stream, [IO.Compression.ZipArchiveMode]::Read, $false)
    try {
        $members = @($archive.Entries | Where-Object { -not $_.FullName.EndsWith('/') })
        $expected = @('LGPO_30/LGPO.exe', 'LGPO_30/LGPO.pdf', 'LGPO_30/Microsoft Security Compliance Toolkit - Standalone Use Terms.pdf')
        if ((($members.FullName | Sort-Object -CaseSensitive) -join ',') -cne (($expected | Sort-Object -CaseSensitive) -join ',')) {
            throw 'Microsoft LGPO archive member inventory differs from the qualified release.'
        }
        $entry = @($members | Where-Object FullName -CEQ $pin.executable_member)
        if ($entry.Count -ne 1 -or $entry[0].Length -ne $pin.executable_bytes) { throw 'Invalid pinned local policy tool member.' }
        $memberStream = $entry[0].Open()
        $buffer = [IO.MemoryStream]::new()
        try {
            $memberStream.CopyTo($buffer)
            $executable = $buffer.ToArray()
            if ($executable.LongLength -ne $pin.executable_bytes -or (Get-PdsSecurityByteDigest -Content $executable) -cne $pin.executable_sha256) {
                throw 'Microsoft LGPO executable member differs from the qualified release.'
            }
        }
        finally {
            $buffer.Dispose()
            $memberStream.Dispose()
        }
    }
    finally {
        $archive.Dispose()
        $stream.Dispose()
    }
    # Use fixed local artifact names, never arbitrary archive member paths.
    Write-PdsSecurityArtifact -Directory $Destination -Name 'LGPO.zip' -Content $bytes
    Write-PdsSecurityArtifact -Directory $Destination -Name 'LGPO.exe' -Content $executable
    Get-PdsSecurityLgpoIdentity -Directory $Destination
}

function Get-PdsSecurityLocalPolicyBackupInventory {
    param ([Parameter(Mandatory)][psobject]$Directory)

    if (-not $Directory.Private) { throw 'Private local policy backup storage is required.' }
    $pending = [Collections.Generic.Stack[object]]::new()
    $pending.Push([pscustomobject]@{ path = $Directory.Path; relative = ''; depth = 0 })
    $inventory = [Collections.Generic.SortedDictionary[string, string]]::new([StringComparer]::Ordinal)
    $entries = 0
    while ($pending.Count -gt 0) {
        Assert-PdsSecurityDirectoryCurrent -Directory $Directory
        $next = $pending.Pop()
        $current = Open-PdsSecurityDirectory -Path $next.path -Private -AdministratorOnly:$Directory.AdministratorOnly
        try {
            foreach ($item in Get-ChildItem -LiteralPath $current.Path -Force -ErrorAction Stop) {
                $entries++
                if ($entries -gt 8192 -or $next.depth -ge 24) { throw 'Local policy backup inventory exceeds its limit.' }
                if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Reparse points are not local policy backup artifacts.' }
                # Native GPO exports include GUID directories and directory names with spaces.
                if ($item.Name -cnotmatch '^[A-Za-z0-9{}][A-Za-z0-9{} ._-]{0,254}$' -or $item.Name.EndsWith('.')) {
                    throw 'Unexpected local policy backup entry name.'
                }
                $relative = if ($next.relative) { "$($next.relative)/$($item.Name)" } else { $item.Name }
                if ($item.PSIsContainer) {
                    $pending.Push([pscustomobject]@{ path = $item.FullName; relative = $relative; depth = $next.depth + 1 })
                }
                else {
                    $raw = Read-PdsSecurityArtifact -Directory $current -Name $item.Name -MaxBytes 64MB
                    $inventory.Add($relative, (Get-PdsSecurityByteDigest -Content $raw))
                }
            }
            Assert-PdsSecurityDirectoryCurrent -Directory $current
        }
        finally { Close-PdsSecurityDirectory -Directory $current }
    }
    Assert-PdsSecurityDirectoryCurrent -Directory $Directory
    foreach ($entry in $inventory.GetEnumerator()) {
        [pscustomobject]@{ path = $entry.Key; sha256 = $entry.Value }
    }
}

function Export-PdsSecurityLocalPolicyEvidence {
    [CmdletBinding(SupportsShouldProcess)]
    param (
        [Parameter(Mandatory)][psobject]$Source,
        [Parameter(Mandatory)][psobject]$Destination
    )

    $principal = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw 'Local policy export requires elevation.' }
    if (-not $Source.Private -or -not $Destination.Private) { throw 'Local policy export requires private source and destination storage.' }
    Assert-PdsSecurityDirectoryCurrent -Directory $Destination
    if (@(Get-ChildItem -LiteralPath $Destination.Path -Force -ErrorAction Stop).Count) { throw 'Local policy export requires an unused destination.' }
    if (-not $PSCmdlet.ShouldProcess($Destination.Path, 'Export a private local policy backup')) { return }
    $executable = Join-Path $Source.Path 'LGPO.exe'
    $handle = [Pds.Security.NativePath]::OpenInput($executable, $false)
    $backup = $null
    $scratch = $null
    $process = $null
    try {
        $identity = Get-PdsSecurityLgpoIdentity -Directory $Source
        $backup = New-PdsSecurityRunDirectory -Directory $Destination -Name 'backup' -Confirm:$false
        $scratch = New-PdsSecurityRunDirectory -Directory $Destination -Name 'scratch' -Confirm:$false
        $start = [Diagnostics.ProcessStartInfo]::new()
        $start.FileName = $executable
        $start.Arguments = '/b "' + $backup.Path + '" /n "PDS local policy evidence"'
        $start.WorkingDirectory = $scratch.Path
        $start.UseShellExecute = $false
        $start.CreateNoWindow = $true
        $start.RedirectStandardOutput = $true
        $start.RedirectStandardError = $true
        $start.EnvironmentVariables['PATH'] = [Environment]::GetFolderPath('System')
        $start.EnvironmentVariables['TEMP'] = $scratch.Path
        $start.EnvironmentVariables['TMP'] = $scratch.Path
        Assert-PdsSecurityDirectoryCurrent -Directory $backup
        $process = [Diagnostics.Process]::Start($start)
        $stdout = $process.StandardOutput.ReadToEndAsync()
        $stderr = $process.StandardError.ReadToEndAsync()
        $completed = $process.WaitForExit(120000)
        if (-not $completed) {
            $process.Kill()
            $process.WaitForExit()
        }
        Write-PdsSecurityArtifact -Directory $Destination -Name 'stdout.txt' -Content ([Text.Encoding]::UTF8.GetBytes($stdout.GetAwaiter().GetResult()))
        Write-PdsSecurityArtifact -Directory $Destination -Name 'stderr.txt' -Content ([Text.Encoding]::UTF8.GetBytes($stderr.GetAwaiter().GetResult()))
        if (-not $completed -or $process.ExitCode -ne 0) { throw 'Verified local policy export did not complete successfully.' }
        $inventory = @(Get-PdsSecurityLocalPolicyBackupInventory -Directory $backup)
        if (-not $inventory.Count) { throw 'The verified local policy export returned no backup artifacts.' }
        $result = [pscustomobject]@{
            schema_version = 1
            tool           = $identity
            artifacts      = $inventory
            ownership      = 'unknown'
        }
        Write-PdsSecurityArtifact -Directory $Destination -Name 'backup-manifest.json' -Content ([Text.Encoding]::UTF8.GetBytes(($result | ConvertTo-Json -Depth 10 -Compress)))
        $result
    }
    finally {
        if ($process) { $process.Dispose() }
        if ($scratch) { Close-PdsSecurityDirectory -Directory $scratch }
        if ($backup) { Close-PdsSecurityDirectory -Directory $backup }
        $handle.Dispose()
    }
}
