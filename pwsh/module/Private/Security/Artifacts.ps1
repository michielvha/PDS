function Initialize-PdsSecurityNativePath {
    if (-not ('Pds.Security.NativePath' -as [type])) {
        Add-Type -Path (Join-Path $PSScriptRoot 'NativePath.cs') -ErrorAction Stop
    }
}

function Assert-PdsSecurityArtifactName {
    param ([Parameter(Mandatory)][string]$Name)

    if ($Name -notmatch '^[A-Za-z0-9][A-Za-z0-9._-]{0,254}$' -or $Name.EndsWith('.') -or
        $Name -match '^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)') {
        throw 'Expected a single, safe artifact filename.'
    }
}

function Assert-PdsSecurityTrustedAcl {
    [CmdletBinding()]
    param (
        [Parameter(Mandatory)][string]$Path,
        [switch]$Private,
        [switch]$OwnerOnly,
        [switch]$AdministratorOnly
    )

    $trusted = @('S-1-5-18', 'S-1-5-32-544')
    try {
        $installer = [Security.Principal.NTAccount]::new('NT SERVICE\TrustedInstaller')
        $trusted += $installer.Translate([Security.Principal.SecurityIdentifier]).Value
    }
    catch [Security.Principal.IdentityNotMappedException] {
        Write-Verbose 'TrustedInstaller identity is unavailable; using SYSTEM and Administrators.'
    }
    if (-not $AdministratorOnly) {
        $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
        try {
            $trusted += $identity.User.Value
        }
        finally {
            $identity.Dispose()
        }
    }
    $acl = Get-Acl -LiteralPath $Path -ErrorAction Stop
    $owner = $acl.GetOwner([Security.Principal.SecurityIdentifier]).Value
    if ($trusted -notcontains $owner) {
        throw 'The artifact owner is not trusted.'
    }
    if ($OwnerOnly) { return }
    $writeRights = [Security.AccessControl.FileSystemRights]::Write -bor
    [Security.AccessControl.FileSystemRights]::Delete -bor
    [Security.AccessControl.FileSystemRights]::DeleteSubdirectoriesAndFiles -bor
    [Security.AccessControl.FileSystemRights]::ChangePermissions -bor
    [Security.AccessControl.FileSystemRights]::TakeOwnership
    foreach ($rule in $acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])) {
        if ($rule.AccessControlType -ne [Security.AccessControl.AccessControlType]::Allow -or
            ($rule.PropagationFlags -band [Security.AccessControl.PropagationFlags]::InheritOnly) -or
            $trusted -contains $rule.IdentityReference.Value) {
            continue
        }
        if ($Private -or ($rule.FileSystemRights -band $writeRights)) {
            throw 'The artifact ACL grants access to an untrusted principal.'
        }
    }
}

function Open-PdsSecurityDirectory {
    [CmdletBinding()]
    param (
        [Parameter(Mandatory)][string]$Path,
        [switch]$Private,
        [switch]$AdministratorOnly
    )

    if ($PSVersionTable.PSEdition -eq 'Core' -and -not $IsWindows) {
        throw 'Windows artifact path primitives require Windows.'
    }
    if ($Path -notmatch '^[A-Za-z]:[\\/]' -or $Path -match '(?:^|[\\/])\.\.(?:[\\/]|$)' -or $Path.Substring(2).Contains(':')) {
        throw 'A local, absolute Windows directory without parent traversal is required.'
    }
    Initialize-PdsSecurityNativePath
    $fullPath = [IO.Path]::GetFullPath($Path)
    $root = [IO.Path]::GetPathRoot($fullPath)
    $handles = [System.Collections.Generic.List[Microsoft.Win32.SafeHandles.SafeFileHandle]]::new()
    $currentPath = $root
    try {
        $handles.Add([Pds.Security.NativePath]::HoldDirectory($currentPath))
        Assert-PdsSecurityTrustedAcl -Path $currentPath -OwnerOnly -AdministratorOnly:$AdministratorOnly
        foreach ($component in ($fullPath.Substring($root.Length) -split '[\\/]' | Where-Object { $_ })) {
            $currentPath = Join-Path $currentPath $component
            $handles.Add([Pds.Security.NativePath]::HoldDirectory($currentPath))
            Assert-PdsSecurityTrustedAcl -Path $currentPath -OwnerOnly -AdministratorOnly:$AdministratorOnly
        }
        Assert-PdsSecurityTrustedAcl -Path $fullPath -Private:$Private -AdministratorOnly:$AdministratorOnly
        [pscustomobject]@{
            Path              = $fullPath
            Handles           = $handles
            Identity          = [Pds.Security.NativePath]::Identity($handles[$handles.Count - 1])
            Private           = [bool]$Private
            AdministratorOnly = [bool]$AdministratorOnly
        }
    }
    catch {
        foreach ($handle in $handles) { $handle.Dispose() }
        throw
    }
}

function Close-PdsSecurityDirectory {
    param ([Parameter(Mandatory)][psobject]$Directory)
    for ($index = $Directory.Handles.Count - 1; $index -ge 0; $index--) {
        $Directory.Handles[$index].Dispose()
    }
}

function Assert-PdsSecurityDirectoryCurrent {
    param ([Parameter(Mandatory)][psobject]$Directory)
    $handle = [Pds.Security.NativePath]::HoldDirectory($Directory.Path)
    try {
        if ([Pds.Security.NativePath]::Identity($handle) -ne $Directory.Identity) {
            throw 'The trusted artifact directory was replaced.'
        }
        Assert-PdsSecurityTrustedAcl -Path $Directory.Path -Private:$Directory.Private -AdministratorOnly:$Directory.AdministratorOnly
    }
    finally {
        $handle.Dispose()
    }
}

function New-PdsSecurityRunDirectory {
    [CmdletBinding(SupportsShouldProcess)]
    param ([Parameter(Mandatory)][psobject]$Directory, [Parameter(Mandatory)][string]$Name)
    Assert-PdsSecurityArtifactName -Name $Name
    Assert-PdsSecurityDirectoryCurrent -Directory $Directory
    $path = Join-Path $Directory.Path $Name
    if ($PSCmdlet.ShouldProcess($path, 'Create private run directory')) {
        [Pds.Security.NativePath]::CreateDirectory($path)
        Open-PdsSecurityDirectory -Path $path -Private -AdministratorOnly:$Directory.AdministratorOnly
    }
}

function Read-PdsSecurityArtifact {
    [CmdletBinding()]
    [OutputType([byte[]])]
    param (
        [Parameter(Mandatory)][psobject]$Directory,
        [Parameter(Mandatory)][string]$Name,
        [ValidateRange(1, [long]::MaxValue)][long]$MaxBytes = [long]::MaxValue
    )
    Assert-PdsSecurityArtifactName -Name $Name
    Assert-PdsSecurityDirectoryCurrent -Directory $Directory
    $path = Join-Path $Directory.Path $Name
    $handle = [Pds.Security.NativePath]::OpenInput($path, $false)
    try {
        Assert-PdsSecurityTrustedAcl -Path $path -Private:$Directory.Private -AdministratorOnly:$Directory.AdministratorOnly
        $stream = [IO.FileStream]::new($handle, [IO.FileAccess]::Read)
        $buffer = [IO.MemoryStream]::new()
        try {
            if ($stream.Length -gt $MaxBytes) {
                throw 'Input exceeds the size limit.'
            }
            $stream.CopyTo($buffer)
            if ($buffer.Length -gt $MaxBytes) {
                throw 'Input exceeds the size limit.'
            }
            Assert-PdsSecurityDirectoryCurrent -Directory $Directory
            Write-Output -NoEnumerate -InputObject ($buffer.ToArray())
        }
        finally {
            $buffer.Dispose()
            $stream.Dispose()
        }
    }
    finally {
        $handle.Dispose()
    }
}

function Write-PdsSecurityArtifact {
    [CmdletBinding()]
    param ([Parameter(Mandatory)][psobject]$Directory, [Parameter(Mandatory)][string]$Name, [Parameter(Mandatory)][AllowEmptyCollection()][byte[]]$Content)
    Assert-PdsSecurityArtifactName -Name $Name
    Assert-PdsSecurityDirectoryCurrent -Directory $Directory
    if (-not $Directory.Private) { throw 'Artifact output requires a private run directory.' }
    $path = Join-Path $Directory.Path $Name
    $temporary = Join-Path $Directory.Path ('.pds-' + [Guid]::NewGuid().ToString('N'))
    $stream = [IO.FileStream]::new($temporary, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
    try {
        try {
            $stream.Write($Content, 0, $Content.Length)
            $stream.Flush($true)
        }
        finally {
            $stream.Dispose()
        }
        Assert-PdsSecurityTrustedAcl -Path $temporary -Private -AdministratorOnly:$Directory.AdministratorOnly
        Assert-PdsSecurityDirectoryCurrent -Directory $Directory
        [IO.File]::Move($temporary, $path)
        $temporary = $null
    }
    finally {
        if ($temporary) { [IO.File]::Delete($temporary) }
    }
}

function Test-PdsSecuritySharingFailure {
    param ([Parameter(Mandatory)][Exception]$Exception)
    $current = $Exception
    while ($current) {
        if (($current -is [ComponentModel.Win32Exception] -and $current.NativeErrorCode -in @(32, 33)) -or
            ($current -is [IO.IOException] -and ($current.HResult -band 0xffff) -in @(32, 33))) { return $true }
        $current = $current.InnerException
    }
    $false
}

function Open-PdsSecurityOperationLock {
    [CmdletBinding()]
    param ([Parameter(Mandatory)][string]$Path)

    $directory = Open-PdsSecurityDirectory -Path ([IO.Path]::GetDirectoryName($Path)) -AdministratorOnly
    $name = [IO.Path]::GetFileName($Path)
    try {
        Assert-PdsSecurityArtifactName -Name $name
        $validated = [Pds.Security.NativePath]::OpenInput($Path, $false)
        try {
            Assert-PdsSecurityTrustedAcl -Path $Path -AdministratorOnly
            $expectedIdentity = [Pds.Security.NativePath]::Identity($validated)
        }
        finally {
            $validated.Dispose()
        }
        $handle = [Pds.Security.NativePath]::OpenInput($Path, $true)
        if ([Pds.Security.NativePath]::Identity($handle) -ne $expectedIdentity) {
            $handle.Dispose()
            throw 'The coordination lock was replaced.'
        }
        [pscustomobject]@{ Handle = $handle; Directory = $directory }
    }
    catch {
        Close-PdsSecurityDirectory -Directory $directory
        throw
    }
}

function Set-PdsSecurityJournal {
    [CmdletBinding(SupportsShouldProcess)]
    param (
        [Parameter(Mandatory)][psobject]$Directory,
        [Parameter(Mandatory)][string]$Name,
        [Parameter(Mandatory)][byte[]]$Expected,
        [Parameter(Mandatory)][byte[]]$Content
    )
    Assert-PdsSecurityArtifactName -Name $Name
    Assert-PdsSecurityDirectoryCurrent -Directory $Directory
    if (-not $Directory.Private) { throw 'Journal output requires a private run directory.' }
    if ([Convert]::ToBase64String((Read-PdsSecurityArtifact -Directory $Directory -Name $Name)) -cne [Convert]::ToBase64String($Expected)) {
        throw 'Journal does not have the expected previous content.'
    }
    $path = Join-Path $Directory.Path $Name
    if ($PSCmdlet.ShouldProcess($path, 'Replace verified journal')) {
        $temporaryName = 'journal-' + [Guid]::NewGuid().ToString('N')
        $temporary = Join-Path $Directory.Path $temporaryName
        Write-PdsSecurityArtifact -Directory $Directory -Name $temporaryName -Content $Content
        try {
            if ([Convert]::ToBase64String((Read-PdsSecurityArtifact -Directory $Directory -Name $Name)) -cne [Convert]::ToBase64String($Expected)) {
                throw 'Journal changed before replacement.'
            }
            Assert-PdsSecurityDirectoryCurrent -Directory $Directory
            [IO.File]::Replace($temporary, $path, [NullString]::Value)
            $temporary = $null
        }
        finally {
            if ($temporary) { [IO.File]::Delete($temporary) }
        }
    }
}

function Close-PdsSecurityOperationLock {
    param ([Parameter(Mandatory)][psobject]$Lock)
    $Lock.Handle.Dispose()
    Close-PdsSecurityDirectory -Directory $Lock.Directory
}
