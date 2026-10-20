$script:DenyCorePath = Join-Path $PSScriptRoot 'denycore.json'
$script:DenyCoreCache = $null
$script:DenyCoreCacheKey = $null
$script:Backslash = [char[]]@('\')
$script:ProbeSyntaxPattern = '[\x00-\x1f*?"<>|]'
$script:ReservedDeviceNamePattern = '^(?i:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])$'
$script:PathAttributeProvider = { param($ProbePath) [System.IO.File]::GetAttributes($ProbePath) }
$script:DirectoryProbe = {
    param($ProbePath)
    $enumerator = [System.IO.Directory]::EnumerateFileSystemEntries($ProbePath).GetEnumerator()
    try { $enumerator.MoveNext() } finally { $enumerator.Dispose() }
}
$script:DenyFloorEntries = @(
    @{ id = 'windows-installer'; path = '%SystemRoot%\Installer'; scope = 'tree' },
    @{ id = 'package-cache'; path = '%ProgramData%\Package Cache'; scope = 'tree' },
    @{ id = 'windows-apps'; path = '%ProgramFiles%\WindowsApps'; scope = 'tree' },
    @{ id = 'system-root'; path = '%SystemRoot%'; scope = 'tree' },
    @{ id = 'profile-root'; path = '%USERPROFILE%'; scope = 'root' }
)
$script:DenyFloorSecretNames = @(
    '.ssh', '.aws', 'Login Data*', 'Cookies*', '.env', '.env.*', '*.pem', '*.key', '*.p12', 'credentials*'
)

if ($env:OS -eq 'Windows_NT' -and -not ('DenyNative' -as [type])) {
    Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
using System.Text;
public static class DenyNative {
  [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
  struct WIN32_FIND_DATA {
    public uint dwFileAttributes;
    public System.Runtime.InteropServices.ComTypes.FILETIME ftCreationTime;
    public System.Runtime.InteropServices.ComTypes.FILETIME ftLastAccessTime;
    public System.Runtime.InteropServices.ComTypes.FILETIME ftLastWriteTime;
    public uint nFileSizeHigh;
    public uint nFileSizeLow;
    public uint dwReserved0;
    public uint dwReserved1;
    [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 260)] public string cFileName;
    [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 14)] public string cAlternateFileName;
  }
  [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
  static extern IntPtr FindFirstFileW(string name, out WIN32_FIND_DATA data);
  [DllImport("kernel32.dll")]
  static extern bool FindClose(IntPtr handle);
  [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
  static extern uint GetLongPathNameW(string shortPath, StringBuilder buffer, uint size);
  static string Extend(string p) {
    if (p.StartsWith(@"\\")) { return @"\\?\UNC\" + p.Substring(2); }
    return @"\\?\" + p;
  }
  static string Plain(string p) {
    if (p.StartsWith(@"\\?\UNC\")) { return @"\\" + p.Substring(8); }
    if (p.StartsWith(@"\\?\")) { return p.Substring(4); }
    return p;
  }
  public static string LongPath(string p) {
    string current = p;
    string tail = "";
    while (current.Length > 3) {
      StringBuilder sb = new StringBuilder(32768);
      uint n = GetLongPathNameW(Extend(current), sb, (uint)sb.Capacity);
      if (n > 0 && n < sb.Capacity) { return Plain(sb.ToString()) + tail; }
      int i = current.LastIndexOf('\\');
      if (i < 2) { break; }
      tail = current.Substring(i) + tail;
      current = current.Substring(0, i);
    }
    return p;
  }
  public static int LinkProbe(string p) {
    WIN32_FIND_DATA data;
    IntPtr handle = FindFirstFileW(Extend(p), out data);
    if (handle == new IntPtr(-1)) {
      int error = Marshal.GetLastWin32Error();
      if (error == 2 || error == 3) { return 2; }
      return 3;
    }
    FindClose(handle);
    if ((data.dwFileAttributes & 0x400) == 0) { return 0; }
    uint tag = data.dwReserved0;
    if ((tag & 0xFFFF0FFF) == 0x9000001A) { return 0; }
    if (tag == 0x80000017 || tag == 0x80000013) { return 0; }
    return 1;
  }
}
'@
}

function New-NormalizedResult {
    param([string]$Reason, [string]$Path, [string]$Base, [string[]]$Segments = @())
    [pscustomobject]@{
        Ok       = [string]::IsNullOrEmpty($Reason)
        Reason   = $Reason
        Path     = $Path
        Base     = $Base
        Segments = $Segments
        IsRoot   = (-not [string]::IsNullOrEmpty($Path)) -and $Segments.Count -eq 0
    }
}

function ConvertTo-DenyPath {
    param([string]$Path)
    if ([string]::IsNullOrWhiteSpace($Path)) { return New-NormalizedResult -Reason 'empty-path' }
    $ordinal = [System.StringComparison]::OrdinalIgnoreCase
    $s = $Path.Replace('/', '\')
    if ($s.StartsWith('\\?\UNC\', $ordinal)) {
        $s = '\\' + $s.Substring(8)
    }
    elseif ($s.StartsWith('\\?\', $ordinal)) {
        $s = $s.Substring(4)
        if ($s -notmatch '^[A-Za-z]:\\') { return New-NormalizedResult -Reason 'device-path' }
    }
    elseif ($s.StartsWith('\\.\', $ordinal) -or $s.StartsWith('\??\', $ordinal)) {
        return New-NormalizedResult -Reason 'device-path'
    }
    if ($s -match $script:ProbeSyntaxPattern) { return New-NormalizedResult -Reason 'invalid-characters' }
    if ($s -match '^[A-Za-z]:\\') {
        $base = $s.Substring(0, 2).ToUpperInvariant()
        $rest = $s.Substring(3)
        $isDrive = $true
    }
    elseif ($s.StartsWith('\\')) {
        $isDrive = $false
        $parts = @($s.Substring(2).Split($script:Backslash, [System.StringSplitOptions]::RemoveEmptyEntries))
        if ($parts.Count -eq 0) { return New-NormalizedResult -Reason 'not-absolute' }
        if ($parts.Count -eq 1) {
            $base = '\\' + $parts[0]
            $rest = ''
        }
        else {
            $base = '\\' + $parts[0] + '\' + $parts[1]
            $rest = ($parts | Select-Object -Skip 2) -join '\'
        }
    }
    else {
        return New-NormalizedResult -Reason 'not-absolute'
    }
    if ($s.Substring(2).Contains(':')) { return New-NormalizedResult -Reason 'alternate-data-stream' }
    $stack = New-Object 'System.Collections.Generic.List[string]'
    foreach ($segment in @($rest.Split($script:Backslash, [System.StringSplitOptions]::RemoveEmptyEntries))) {
        if ($segment -eq '.') { continue }
        if ($segment -eq '..') {
            if ($stack.Count -gt 0) { $stack.RemoveAt($stack.Count - 1) }
            continue
        }
        if ($segment.EndsWith('.') -or $segment.EndsWith(' ')) {
            return New-NormalizedResult -Reason 'trailing-dot-or-space'
        }
        $stem = $segment.Split([char]'.')[0].Trim()
        if ($stem -match $script:ReservedDeviceNamePattern) {
            return New-NormalizedResult -Reason 'reserved-device-name'
        }
        $stack.Add($segment)
    }
    if ($stack.Count -gt 0) { $joined = $base + '\' + ($stack -join '\') }
    elseif ($isDrive) { $joined = $base + '\' }
    else { $joined = $base }
    New-NormalizedResult -Path $joined -Base $base -Segments $stack.ToArray()
}

function Test-PathBoundaryPrefix {
    param([string]$Path, [string]$Prefix)
    if ([string]::IsNullOrEmpty($Path) -or [string]::IsNullOrEmpty($Prefix)) { return $false }
    $candidate = $Path.Replace('/', '\').TrimEnd('\')
    $root = $Prefix.Replace('/', '\').TrimEnd('\')
    if ($root.Length -eq 0) { return $false }
    $ordinal = [System.StringComparison]::OrdinalIgnoreCase
    if ($candidate.Equals($root, $ordinal)) { return $true }
    return $candidate.StartsWith($root + '\', $ordinal)
}

function Expand-DenyPlaceholder {
    param([string]$Value)
    $expanded = [System.Environment]::ExpandEnvironmentVariables($Value)
    if ($expanded.Contains('%')) { return $null }
    return $expanded
}

function Resolve-DenyLongPath {
    param([string]$Path)
    if ($env:OS -ne 'Windows_NT') { return $Path }
    return [DenyNative]::LongPath($Path)
}

function New-DenyCoreFailure {
    param([string]$Reason)
    [pscustomobject]@{
        Valid          = $false
        Reason         = $Reason
        Entries        = @()
        SecretNames    = @()
        ProfilesDir    = $null
        OwnProfileName = $null
    }
}

function Reset-DenyCore {
    $script:DenyCoreCache = $null
    $script:DenyCoreCacheKey = $null
}

function Build-DenyCore {
    param([string]$JsonPath)
    if (-not (Test-Path -LiteralPath $JsonPath -PathType Leaf)) { return New-DenyCoreFailure -Reason 'denycore-invalid' }
    try { $json = Get-Content -LiteralPath $JsonPath -Raw -Encoding UTF8 | ConvertFrom-Json }
    catch { return New-DenyCoreFailure -Reason 'denycore-invalid' }
    $declared = New-Object 'System.Collections.Generic.List[object]'
    foreach ($floor in $script:DenyFloorEntries) {
        $declared.Add([pscustomobject]@{ Id = $floor.id; Path = $floor.path; Scope = $floor.scope; Required = $true })
    }
    foreach ($item in @($json.protected)) {
        if ($null -eq $item -or -not $item.id -or -not $item.path) { continue }
        if ($item.scope -notin @('root', 'tree')) { continue }
        $declared.Add([pscustomobject]@{ Id = [string]$item.id; Path = [string]$item.path; Scope = [string]$item.scope; Required = $false })
    }
    $entries = New-Object 'System.Collections.Generic.List[object]'
    $seen = @{}
    foreach ($entry in $declared) {
        $expanded = Expand-DenyPlaceholder -Value $entry.Path
        $normalized = if ($null -ne $expanded) { ConvertTo-DenyPath -Path $expanded } else { $null }
        if ($null -eq $normalized -or -not $normalized.Ok) {
            if ($entry.Required) { return New-DenyCoreFailure -Reason 'denycore-invalid' }
            continue
        }
        $resolved = Resolve-DenyLongPath -Path $normalized.Path
        $key = ($entry.Id + '|' + $resolved).ToLowerInvariant()
        if ($seen.ContainsKey($key)) { continue }
        $seen[$key] = $true
        $entries.Add([pscustomobject]@{ Id = $entry.Id; Path = $resolved; Scope = $entry.Scope })
    }
    $ownProfile = $null
    $profilesDir = $null
    $ownName = $null
    $ownExpanded = Expand-DenyPlaceholder -Value '%USERPROFILE%'
    if ($null -ne $ownExpanded) {
        $ownNormalized = ConvertTo-DenyPath -Path $ownExpanded
        if ($ownNormalized.Ok -and -not $ownNormalized.IsRoot) {
            $ownProfile = Resolve-DenyLongPath -Path $ownNormalized.Path
            $cut = $ownProfile.LastIndexOf('\')
            $ownName = $ownProfile.Substring($cut + 1)
            $parent = $ownProfile.Substring(0, $cut)
            if ($parent -notmatch '^[A-Za-z]:$' -and $parent.Length -gt 2) { $profilesDir = $parent }
        }
    }
    if ($env:OS -eq 'Windows_NT') {
        try {
            $sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
            $listKey = 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList'
            foreach ($child in Get-ChildItem -LiteralPath $listKey -ErrorAction Stop) {
                if ($child.PSChildName -eq $sid) { continue }
                $imagePath = $child.GetValue('ProfileImagePath')
                if (-not $imagePath) { continue }
                $expanded = Expand-DenyPlaceholder -Value ([string]$imagePath)
                if ($null -eq $expanded) { continue }
                $normalized = ConvertTo-DenyPath -Path $expanded
                if (-not $normalized.Ok -or $normalized.IsRoot) { continue }
                $resolved = Resolve-DenyLongPath -Path $normalized.Path
                if ($ownProfile -and $resolved.Equals($ownProfile, [System.StringComparison]::OrdinalIgnoreCase)) { continue }
                $entries.Add([pscustomobject]@{ Id = 'other-profile'; Path = $resolved; Scope = 'tree' })
            }
        }
        catch { $null = $_ }
    }
    $secrets = New-Object 'System.Collections.Generic.List[string]'
    foreach ($name in (@($script:DenyFloorSecretNames) + @($json.secret_names))) {
        if ($name -is [string] -and $name.Length -gt 0 -and -not $secrets.Contains($name)) { $secrets.Add($name) }
    }
    [pscustomobject]@{
        Valid          = $true
        Reason         = $null
        Entries        = $entries.ToArray()
        SecretNames    = $secrets.ToArray()
        ProfilesDir    = $profilesDir
        OwnProfileName = $ownName
    }
}

function Get-DenyCore {
    $key = $script:DenyCorePath
    if ($null -ne $script:DenyCoreCache -and $script:DenyCoreCacheKey -eq $key) { return $script:DenyCoreCache }
    $core = Build-DenyCore -JsonPath $key
    $script:DenyCoreCache = $core
    $script:DenyCoreCacheKey = $key
    return $core
}

function New-DenyResult {
    param([bool]$Denied, [string]$Reason, [string]$Path)
    [pscustomobject]@{ Denied = $Denied; Reason = $Reason; Path = $Path }
}

function Test-DenyPath {
    [CmdletBinding()]
    param([Parameter(Position = 0)][string]$Path, [string[]]$ExtraDeny = @())
    try {
        $core = Get-DenyCore
        if (-not $core.Valid) { return New-DenyResult -Denied $true -Reason $core.Reason -Path $null }
        $normalized = ConvertTo-DenyPath -Path $Path
        if (-not $normalized.Ok) { return New-DenyResult -Denied $true -Reason $normalized.Reason -Path $null }
        $full = Resolve-DenyLongPath -Path $normalized.Path
        $tail = $full.Substring($normalized.Base.Length)
        $segments = @($tail.Split($script:Backslash, [System.StringSplitOptions]::RemoveEmptyEntries))
        if ($segments.Count -eq 0) { return New-DenyResult -Denied $true -Reason 'drive-root' -Path $full }

        $entries = New-Object 'System.Collections.Generic.List[object]'
        $entries.AddRange([object[]]@($core.Entries))
        foreach ($extra in @($ExtraDeny)) {
            if ([string]::IsNullOrWhiteSpace($extra)) { continue }
            $expandedExtra = Expand-DenyPlaceholder -Value $extra
            $normalizedExtra = if ($null -ne $expandedExtra) { ConvertTo-DenyPath -Path $expandedExtra } else { $null }
            if ($null -eq $normalizedExtra -or -not $normalizedExtra.Ok) {
                return New-DenyResult -Denied $true -Reason 'extra-deny-invalid' -Path $full
            }
            $entries.Add([pscustomobject]@{
                    Id    = 'extra-deny'
                    Path  = (Resolve-DenyLongPath -Path $normalizedExtra.Path)
                    Scope = 'tree'
                })
        }
        $ordered = @($entries | Sort-Object { $_.Path.Length } -Descending)

        foreach ($entry in $ordered) {
            $inside = Test-PathBoundaryPrefix -Path $full -Prefix $entry.Path
            if (-not $inside) { continue }
            $same = Test-PathBoundaryPrefix -Path $entry.Path -Prefix $full
            if ($entry.Scope -eq 'tree' -or $same) { return New-DenyResult -Denied $true -Reason $entry.Id -Path $full }
        }
        foreach ($entry in @($ordered | Sort-Object { $_.Path.Length })) {
            if (Test-PathBoundaryPrefix -Path $entry.Path -Prefix $full) {
                return New-DenyResult -Denied $true -Reason ('ancestor-of:' + $entry.Id) -Path $full
            }
        }

        if ($core.ProfilesDir -and (Test-PathBoundaryPrefix -Path $full -Prefix $core.ProfilesDir)) {
            $below = $full.Substring($core.ProfilesDir.Length).TrimStart('\')
            $first = $below.Split([char]'\')[0]
            if ($first -and -not $first.Equals($core.OwnProfileName, [System.StringComparison]::OrdinalIgnoreCase)) {
                return New-DenyResult -Denied $true -Reason 'other-profile' -Path $full
            }
        }

        foreach ($segment in (@($segments) + @($normalized.Segments))) {
            foreach ($pattern in $core.SecretNames) {
                if ($segment -like $pattern) { return New-DenyResult -Denied $true -Reason 'secret-shape' -Path $full }
            }
        }

        $current = $normalized.Base
        for ($i = 0; $i -lt $segments.Count; $i++) {
            $current = $current + '\' + $segments[$i]
            $probe = [DenyNative]::LinkProbe($current)
            if ($probe -eq 2) { break }
            if ($probe -eq 3) { return New-DenyResult -Denied $true -Reason 'unverifiable' -Path $full }
            if ($probe -eq 1) {
                $reason = if ($i -eq $segments.Count - 1) { 'reparse-point' } else { 'reparse-ancestor' }
                return New-DenyResult -Denied $true -Reason $reason -Path $full
            }
        }
        return New-DenyResult -Denied $false -Reason '' -Path $full
    }
    catch {
        return New-DenyResult -Denied $true -Reason 'check-failed' -Path $null
    }
}

function ConvertTo-ProbePath {
    param([string]$Path)
    if ([string]::IsNullOrWhiteSpace($Path) -or $Path -match $script:ProbeSyntaxPattern) { return $null }
    $s = $Path.Replace('/', '\')
    if ($s.StartsWith('\\?\', [System.StringComparison]::Ordinal)) { return $s }
    if ($s -notmatch '^([A-Za-z]:\\|\\\\[^\\])') { return $null }
    foreach ($segment in $s.Split([char]'\')) {
        if ($segment.Length -eq 0 -or $segment -eq '.' -or $segment -eq '..') { continue }
        if ($segment.EndsWith('.') -or $segment.EndsWith(' ')) { return $null }
    }
    if ($s -match '(^|\\)\.\.?(\\|$)') {
        $s = [System.IO.Path]::GetFullPath($s)
    }
    if ($s.StartsWith('\\')) { return '\\?\UNC\' + $s.Substring(2) }
    return '\\?\' + $s
}

function Get-PathState {
    [CmdletBinding()]
    param([Parameter(Position = 0)][string]$Path)
    $probePath = ConvertTo-ProbePath -Path $Path
    if ($null -eq $probePath) { return 'unknown' }
    try {
        $null = & $script:PathAttributeProvider $probePath
        return 'present'
    }
    catch [System.IO.FileNotFoundException] { return 'absent' }
    catch [System.IO.DirectoryNotFoundException] { return 'absent' }
    catch [System.UnauthorizedAccessException] { return 'denied' }
    catch { return 'unknown' }
}

function Get-DirectoryEmptyState {
    [CmdletBinding()]
    param([Parameter(Position = 0)][string]$Path)
    $state = Get-PathState -Path $Path
    if ($state -ne 'present') { return $state }
    $probePath = ConvertTo-ProbePath -Path $Path
    try {
        $attributes = & $script:PathAttributeProvider $probePath
        if (-not ($attributes -band [System.IO.FileAttributes]::Directory)) { return 'unknown' }
        if ($attributes -band [System.IO.FileAttributes]::ReparsePoint) { return 'unknown' }
        if (& $script:DirectoryProbe $probePath) { return 'nonempty' }
        return 'empty'
    }
    catch [System.IO.FileNotFoundException] { return 'absent' }
    catch [System.IO.DirectoryNotFoundException] { return 'absent' }
    catch [System.UnauthorizedAccessException] { return 'denied' }
    catch { return 'unknown' }
}
