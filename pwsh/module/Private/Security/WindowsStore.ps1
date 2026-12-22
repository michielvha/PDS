function Get-PdsSecurityWindowsStorePath {
    $root = Join-Path ([Environment]::GetFolderPath('CommonApplicationData')) 'PDS-Security'
    [pscustomobject]@{
        Root         = $root
        Lock         = Join-Path $root 'operation.lock'
        Transactions = Join-Path $root 'transactions'
        Tools        = Join-Path $root 'tools'
    }
}

function Assert-PdsSecurityWindowsStoreParent {
    param ([Parameter(Mandatory)][string]$Path)
    Assert-PdsSecurityTrustedAcl -Path $Path -OwnerOnly -AdministratorOnly
    $acl = Get-Acl -LiteralPath $Path -ErrorAction Stop
    $trusted = @('S-1-5-18', 'S-1-5-32-544', 'S-1-3-0')
    try { $trusted += ([Security.Principal.NTAccount]::new('NT SERVICE\TrustedInstaller')).Translate([Security.Principal.SecurityIdentifier]).Value }
    catch [Security.Principal.IdentityNotMappedException] { Write-Verbose 'TrustedInstaller identity is unavailable.' }
    $destructive = [Security.AccessControl.FileSystemRights]::DeleteSubdirectoriesAndFiles -bor
    [Security.AccessControl.FileSystemRights]::Delete -bor [Security.AccessControl.FileSystemRights]::ChangePermissions -bor [Security.AccessControl.FileSystemRights]::TakeOwnership
    foreach ($rule in $acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])) {
        if ($rule.AccessControlType -eq [Security.AccessControl.AccessControlType]::Allow -and
            -not ($rule.PropagationFlags -band [Security.AccessControl.PropagationFlags]::InheritOnly) -and
            $trusted -notcontains $rule.IdentityReference.Value -and ($rule.FileSystemRights -band $destructive)) {
            throw 'The Windows coordination-store parent permits untrusted replacement of child state.'
        }
    }
}

function Assert-PdsSecurityWindowsSharedRead {
    param ([Parameter(Mandatory)][string]$Path, [switch]$Directory)
    Assert-PdsSecurityTrustedAcl -Path $Path -AdministratorOnly
    $acl = Get-Acl -LiteralPath $Path -ErrorAction Stop
    if (-not $acl.AreAccessRulesProtected) { throw 'The Windows coordination ACL is not protected from inheritance.' }
    $required = if ($Directory) { [Security.AccessControl.FileSystemRights]::ReadAndExecute } else { [Security.AccessControl.FileSystemRights]::Read }
    $rules = @($acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier]) | Where-Object {
            $_.AccessControlType -eq [Security.AccessControl.AccessControlType]::Allow -and
            -not ($_.PropagationFlags -band [Security.AccessControl.PropagationFlags]::InheritOnly) -and
            $_.IdentityReference.Value -eq 'S-1-5-32-545' -and ($_.FileSystemRights -band $required) -eq $required
        })
    if (-not $rules.Count) { throw 'The Windows coordination path does not grant ordinary user read access.' }
}

function Get-PdsSecurityWindowsBindingSecret {
    param ([Parameter(Mandatory)][psobject]$Directory)
    if (-not $Directory.Private -or -not $Directory.AdministratorOnly) { throw 'Private Windows administrative storage is required.' }
    $secret = Read-PdsSecurityArtifact -Directory $Directory -Name 'host-binding.key' -MaxBytes 32
    if ($secret.Length -ne 32) { throw 'Invalid administrative host binding secret.' }
    Write-Output -NoEnumerate -InputObject $secret
}

function Get-PdsSecurityWindowsApplicationIdentity {
    $base = [Microsoft.Win32.RegistryKey]::OpenBaseKey([Microsoft.Win32.RegistryHive]::LocalMachine, [Microsoft.Win32.RegistryView]::Registry64)
    try {
        $crypto = $base.OpenSubKey('SOFTWARE\Microsoft\Cryptography', $false)
        if (-not $crypto) { throw 'The local Windows installation identity is unavailable.' }
        try {
            $native = [Guid]::Empty
            if (-not [Guid]::TryParse([string]$crypto.GetValue('MachineGuid'), [ref]$native) -or $native -eq [Guid]::Empty) {
                throw 'The local Windows installation identity is unavailable.'
            }
        }
        finally { $crypto.Dispose() }
    }
    finally { $base.Dispose() }
    $hmac = [Security.Cryptography.HMACSHA256]::new($native.ToByteArray())
    try { Write-Output -NoEnumerate -InputObject ($hmac.ComputeHash([Text.Encoding]::UTF8.GetBytes('PDS security compliance machine identity v1 Windows'))) }
    finally { $hmac.Dispose() }
}

function Get-PdsSecurityWindowsHostBinding {
    param ([Parameter(Mandatory)][psobject]$Directory)
    $secret = Get-PdsSecurityWindowsBindingSecret -Directory $Directory
    $pseudonym = Get-PdsSecurityWindowsApplicationIdentity
    $binding = [Security.Cryptography.HMACSHA256]::new($secret)
    try { ([BitConverter]::ToString($binding.ComputeHash($pseudonym))).Replace('-', '').ToLowerInvariant() }
    finally { $binding.Dispose() }
}

function Initialize-PdsSecurityWindowsHostStore {
    [CmdletBinding(SupportsShouldProcess)]
    param ()
    $principal = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw 'Windows host coordination setup requires elevation.' }
    $paths = Get-PdsSecurityWindowsStorePath
    if (-not $PSCmdlet.ShouldProcess($paths.Root, 'Provision the protected Windows security coordination store')) { return }
    Initialize-PdsSecurityNativePath
    $parentPath = [IO.Path]::GetDirectoryName($paths.Root)
    $parent = [Pds.Security.NativePath]::HoldDirectory($parentPath)
    $root = $null
    $lock = $null
    try {
        Assert-PdsSecurityWindowsStoreParent -Path $parentPath
        $sharedAcl = 'O:BAG:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FRFX;;;BU)'
        $privateAcl = 'O:BAG:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)'
        $lockAcl = 'O:BAG:BAD:P(A;;FA;;;SY)(A;;FA;;;BA)(A;;FR;;;BU)'
        $null = [Pds.Security.NativePath]::CreateSecuredDirectory($paths.Root, $sharedAcl)
        $root = Open-PdsSecurityDirectory -Path $paths.Root -AdministratorOnly
        Assert-PdsSecurityWindowsSharedRead -Path $paths.Root -Directory
        $null = [Pds.Security.NativePath]::CreateSecuredEmptyFile($paths.Lock, $lockAcl)
        Assert-PdsSecurityWindowsSharedRead -Path $paths.Lock
        $lockBytes = Read-PdsSecurityArtifact -Directory $root -Name 'operation.lock' -MaxBytes 1
        if ($lockBytes.Length -ne 0) { throw 'The Windows coordination lock contains unexpected bytes.' }
        $lock = Open-PdsSecurityOperationLock -Path $paths.Lock
        foreach ($path in @($paths.Transactions, $paths.Tools)) {
            $null = [Pds.Security.NativePath]::CreateSecuredDirectory($path, $privateAcl)
            $directory = Open-PdsSecurityDirectory -Path $path -Private -AdministratorOnly
            try {
                if (-not (Get-Acl -LiteralPath $directory.Path -ErrorAction Stop).AreAccessRulesProtected) { throw 'The Windows administrative store ACL is not protected from inheritance.' }
                if ($path -ceq $paths.Transactions) {
                    $secretPath = Join-Path $directory.Path 'host-binding.key'
                    if (-not (Test-Path -LiteralPath $secretPath)) {
                        if (@(Get-ChildItem -LiteralPath $directory.Path -Force -ErrorAction Stop).Count) {
                            throw 'An existing Windows transaction store has no recorded host binding.'
                        }
                        $secret = [byte[]]::new(32)
                        [Security.Cryptography.RandomNumberGenerator]::Fill($secret)
                        Write-PdsSecurityArtifact -Directory $directory -Name 'host-binding.key' -Content $secret
                    }
                    $null = Get-PdsSecurityWindowsBindingSecret -Directory $directory
                }
            }
            finally { Close-PdsSecurityDirectory -Directory $directory }
        }
        Assert-PdsSecurityDirectoryCurrent -Directory $root
        Assert-PdsSecurityWindowsStoreParent -Path $parentPath
        $paths
    }
    finally {
        if ($lock) {
            $lock.Handle.Dispose()
            Close-PdsSecurityDirectory -Directory $lock.Directory
        }
        if ($root) { Close-PdsSecurityDirectory -Directory $root }
        $parent.Dispose()
    }
}
