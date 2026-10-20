$script:DenyCorePath = Join-Path $PSScriptRoot 'denycore.json'
$script:DenyCoreCache = $null
$script:DenyCoreCacheKey = $null
$script:DenyCoreBuiltUtc = $null
$script:DenyCoreTtlSeconds = 300
$script:DenyClock = { [datetime]::UtcNow }
$script:DescendantMatcherProvider = $null
$script:SoftDescendantMatcherProvider = $null
$script:GitDescendantMatcherProvider = $null
$script:AcceptanceSetCeiling = 1000000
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
$script:ProfileListProvider = {
    $listKey = 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList'
    foreach ($child in @(Get-ChildItem -LiteralPath $listKey -ErrorAction Stop)) {
        [pscustomobject]@{ Sid = $child.PSChildName; ImagePath = [string]$child.GetValue('ProfileImagePath') }
    }
}
$script:CurrentSidProvider = { [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value }
$script:TreeEntryProvider = {
    param($ProbeDirectory)
    (New-Object System.IO.DirectoryInfo -ArgumentList $ProbeDirectory).GetFileSystemInfos()
}
$script:DenyFloorSecretNames = @(
    '.ssh',
    '.aws',
    '.gnupg',
    '.kube',
    '.azure',
    '.netrc',
    '.npmrc',
    '.pypirc',
    '.pgpass',
    '.git-credentials',
    '.vault-token',
    '.docker\config.json',
    '.my.cnf',
    'hosts.yml',
    '.credentials*',
    'credentials*',
    'credentials.env*',
    'credentials.json',
    'Login Data',
    'Login Data*',
    'Cookies',
    'Cookies*',
    '.env',
    '.env.*',
    '*.pem',
    '*.key',
    '*.ppk',
    '*.p8',
    '*.p12',
    '*.pfx',
    '*.jks',
    '*.keystore',
    '*.kdbx',
    '*.token',
    '*.tfvars',
    'terraform.tfvars',
    '*.ovpn',
    'id_rsa',
    'id_rsa*',
    'id_dsa*',
    'id_ecdsa*',
    'id_ed25519',
    'id_ed25519*',
    'secrets.json',
    'secrets.*.json',
    'service-account*.json',
    'wallet.dat'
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

if ($env:OS -eq 'Windows_NT' -and -not ('FsSafe' -as [type])) {
    Add-Type -TypeDefinition @'
using System;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using Microsoft.Win32.SafeHandles;

public static class FsSafe {
  public static Action<string> OnDescend;
  public static Action<string> BeforeSeal;
  public static bool ShareDeleteForTests;

  const uint DELETE_ACCESS = 0x00010000;
  const uint READ_ATTRIBUTES = 0x00000080;
  const uint SHARE_READ_WRITE = 3;
  const uint SHARE_ALL = 7;
  const uint OPEN_EXISTING = 3;
  const uint BACKUP_AND_REPARSE = 0x02000000 | 0x00200000;
  const uint ATTR_DIRECTORY = 0x10;
  const uint ATTR_REPARSE = 0x400;

  [StructLayout(LayoutKind.Sequential)]
  struct HandleInfo {
    public uint Attributes;
    public uint C1, C2, A1, A2, W1, W2;
    public uint Volume, SizeHigh, SizeLow, Links, IndexHigh, IndexLow;
  }

  [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
  static extern SafeFileHandle CreateFileW(string name, uint access, uint share, IntPtr security, uint disposition, uint flags, IntPtr template);
  [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
  static extern uint GetFinalPathNameByHandleW(SafeFileHandle handle, StringBuilder buffer, uint size, uint flags);
  [DllImport("kernel32.dll", SetLastError = true)]
  static extern bool GetFileInformationByHandle(SafeFileHandle handle, out HandleInfo info);
  [DllImport("kernel32.dll", EntryPoint = "SetFileInformationByHandle", SetLastError = true)]
  static extern bool SetDispositionEx(SafeFileHandle handle, int infoClass, ref uint info, uint size);
  [DllImport("kernel32.dll", EntryPoint = "SetFileInformationByHandle", SetLastError = true)]
  static extern bool SetDispositionClassic(SafeFileHandle handle, int infoClass, ref byte info, uint size);

  static string Plain(string value) {
    if (value.StartsWith(@"\\?\UNC\", StringComparison.Ordinal)) { return @"\\" + value.Substring(8); }
    if (value.StartsWith(@"\\?\", StringComparison.Ordinal)) { return value.Substring(4); }
    return value;
  }

  static string FinalPath(SafeFileHandle handle) {
    StringBuilder buffer = new StringBuilder(1024);
    uint length = GetFinalPathNameByHandleW(handle, buffer, (uint)buffer.Capacity, 0);
    if (length == 0) { return null; }
    if (length >= buffer.Capacity) {
      buffer = new StringBuilder((int)length + 1);
      length = GetFinalPathNameByHandleW(handle, buffer, (uint)buffer.Capacity, 0);
      if (length == 0) { return null; }
    }
    return Plain(buffer.ToString());
  }

  static SafeFileHandle Open(string path, uint access, uint share) {
    return CreateFileW(path, access, share, IntPtr.Zero, OPEN_EXISTING, BACKUP_AND_REPARSE, IntPtr.Zero);
  }

  public static string CanonicalPath(string probePath) {
    using (SafeFileHandle handle = Open(probePath, READ_ATTRIBUTES, SHARE_ALL)) {
      if (handle.IsInvalid) { return null; }
      return FinalPath(handle);
    }
  }

  static bool MarkDelete(SafeFileHandle handle, out int error) {
    uint flags = 0x13;
    error = 0;
    if (SetDispositionEx(handle, 21, ref flags, 4)) { return true; }
    error = Marshal.GetLastWin32Error();
    if (error == 87 || error == 1) {
      flags = 0x11;
      if (SetDispositionEx(handle, 21, ref flags, 4)) { return true; }
      error = Marshal.GetLastWin32Error();
    }
    if (error == 87 || error == 1) {
      byte one = 1;
      if (SetDispositionClassic(handle, 4, ref one, 1)) { return true; }
      error = Marshal.GetLastWin32Error();
    }
    return false;
  }

  static bool SameName(string left, string right) {
    return left != null && right != null && string.Equals(left, right, StringComparison.Ordinal);
  }

  static bool Abort(FsDeleteOutcome outcome, string reason) {
    if (outcome.Abort == null) { outcome.Abort = reason; }
    return false;
  }

  static bool DeleteLeaf(string path, string expected, FsDeleteOutcome outcome) {
    using (SafeFileHandle handle = Open(path, DELETE_ACCESS | READ_ATTRIBUTES, SHARE_ALL)) {
      if (handle.IsInvalid) { return Abort(outcome, "win32:" + Marshal.GetLastWin32Error()); }
      if (!SameName(FinalPath(handle), expected)) { return Abort(outcome, "tree-changed"); }
      HandleInfo info;
      if (!GetFileInformationByHandle(handle, out info)) { return Abort(outcome, "win32:" + Marshal.GetLastWin32Error()); }
      bool link = (info.Attributes & ATTR_REPARSE) != 0;
      if ((info.Attributes & ATTR_DIRECTORY) != 0 && !link) { return Abort(outcome, "tree-changed"); }
      int error;
      if (!MarkDelete(handle, out error)) { return Abort(outcome, "win32:" + error); }
      if (link) { outcome.Links++; } else { outcome.Files++; }
      return true;
    }
  }

  static bool Scan(string path, string plain, string rel, int state, FsDeleteGuard guard, FsDeleteOutcome outcome) {
    FileSystemInfo[] children = new DirectoryInfo(path).GetFileSystemInfos();
    string prefix = plain.TrimEnd('\\') + "\\";
    string probePrefix = path.TrimEnd('\\') + "\\";
    foreach (FileSystemInfo child in children) {
      string childRel = rel.Length == 0 ? child.Name : rel + "\\" + child.Name;
      FileAttributes attributes = child.Attributes;
      bool isLink = (attributes & FileAttributes.ReparsePoint) != 0;
      bool isDirectory = (attributes & FileAttributes.Directory) != 0;
      int childState;
      if (!guard.Allows(childRel, prefix + child.Name, probePrefix + child.Name, state, isLink, isDirectory, out childState)) { return Abort(outcome, "tree-changed"); }
      if (isDirectory && !isLink) {
        if (!Scan(probePrefix + child.Name, prefix + child.Name, childRel, childState, guard, outcome)) { return false; }
      }
    }
    return true;
  }

  static bool WalkDirectory(string path, string expected, FsDeleteOutcome outcome, bool emptyOnly) {
    return WalkDirectory(path, expected, outcome, emptyOnly, null, "", 0);
  }

  static bool WalkDirectory(string path, string expected, FsDeleteOutcome outcome, bool emptyOnly, FsDeleteGuard guard, string rel, int state) {
    using (SafeFileHandle handle = Open(path, DELETE_ACCESS | READ_ATTRIBUTES, ShareDeleteForTests ? SHARE_ALL : SHARE_READ_WRITE)) {
      if (handle.IsInvalid) { return Abort(outcome, "win32:" + Marshal.GetLastWin32Error()); }
      string final = FinalPath(handle);
      if (!SameName(final, expected)) { return Abort(outcome, "tree-changed"); }
      HandleInfo info;
      if (!GetFileInformationByHandle(handle, out info)) { return Abort(outcome, "win32:" + Marshal.GetLastWin32Error()); }
      if ((info.Attributes & ATTR_DIRECTORY) == 0 || (info.Attributes & ATTR_REPARSE) != 0) { return Abort(outcome, "tree-changed"); }
      FileSystemInfo[] children = new DirectoryInfo(path).GetFileSystemInfos();
      if (emptyOnly && children.Length > 0) { return Abort(outcome, "not-empty"); }
      string prefix = final.TrimEnd('\\') + "\\";
      string probePrefix = path.TrimEnd('\\') + "\\";
      foreach (FileSystemInfo child in children) {
        string childPath = probePrefix + child.Name;
        string childExpected = prefix + child.Name;
        string childRel = rel.Length == 0 ? child.Name : rel + "\\" + child.Name;
        FileAttributes attributes = child.Attributes;
        bool isLink = (attributes & FileAttributes.ReparsePoint) != 0;
        bool isDirectory = (attributes & FileAttributes.Directory) != 0;
        int childState = 0;
        if (guard != null && !guard.Allows(childRel, childExpected, childPath, state, isLink, isDirectory, out childState)) { return Abort(outcome, "tree-changed"); }
        if (isDirectory && !isLink) {
          Action<string> hook = OnDescend;
          if (hook != null) { hook(childPath); }
          if (!WalkDirectory(childPath, childExpected, outcome, false, guard, childRel, childState)) { return false; }
        }
        else if (!DeleteLeaf(childPath, childExpected, outcome)) { return false; }
      }
      Action<string> seal = BeforeSeal;
      if (seal != null) { seal(path); }
      string again = FinalPath(handle);
      if (!SameName(again, final)) {
        outcome.Moved = true;
        outcome.MovedTo = again;
        return Abort(outcome, "moved");
      }
      int error;
      if (!MarkDelete(handle, out error)) { return Abort(outcome, error == 145 ? "not-empty" : "win32:" + error); }
      outcome.Dirs++;
      return true;
    }
  }

  public static FsDeleteOutcome Delete(string probePath, string approvedPlain, bool emptyOnly) {
    return Delete(probePath, approvedPlain, emptyOnly, null);
  }

  public static FsDeleteOutcome Delete(string probePath, string approvedPlain, bool emptyOnly, FsDeleteGuard guard) {
    FsDeleteOutcome outcome = new FsDeleteOutcome();
    try {
      string expected = approvedPlain;
      if (expected == null) { expected = CanonicalPath(probePath); }
      if (expected == null) { outcome.Abort = "canonical-unavailable"; return outcome; }
      FileAttributes attributes = File.GetAttributes(probePath);
      bool isLink = (attributes & FileAttributes.ReparsePoint) != 0;
      bool isDirectory = (attributes & FileAttributes.Directory) != 0;
      if (isLink || !isDirectory) {
        if (emptyOnly) { outcome.Abort = "not-a-directory"; return outcome; }
        outcome.Deleted = DeleteLeaf(probePath, expected, outcome);
      }
      else {
        int rootState = (guard != null && guard.RepositoryLayout(probePath)) ? 2 : 0;
        if (guard != null && !Scan(probePath, expected, "", rootState, guard, outcome)) { outcome.Deleted = false; return outcome; }
        outcome.Deleted = WalkDirectory(probePath, expected, outcome, emptyOnly, guard, "", rootState);
      }
    }
    catch (Exception ex) {
      outcome.Deleted = false;
      if (outcome.Abort == null) { outcome.Abort = "error:" + ex.GetType().Name; }
    }
    return outcome;
  }
}

public sealed class FsDeleteGuard {
  readonly System.Collections.Generic.List<string> rootSegments = new System.Collections.Generic.List<string>();
  readonly System.Collections.Generic.List<System.Text.RegularExpressions.Regex[]> secretParts = new System.Collections.Generic.List<System.Text.RegularExpressions.Regex[]>();
  readonly System.Collections.Generic.List<System.Text.RegularExpressions.Regex> hard = new System.Collections.Generic.List<System.Text.RegularExpressions.Regex>();
  readonly System.Collections.Generic.List<System.Text.RegularExpressions.Regex> soft = new System.Collections.Generic.List<System.Text.RegularExpressions.Regex>();
  readonly System.Collections.Generic.HashSet<string> secrets = new System.Collections.Generic.HashSet<string>(StringComparer.OrdinalIgnoreCase);
  readonly System.Collections.Generic.HashSet<string> devTree = new System.Collections.Generic.HashSet<string>(StringComparer.OrdinalIgnoreCase);
  readonly System.Collections.Generic.HashSet<string> links = new System.Collections.Generic.HashSet<string>(StringComparer.OrdinalIgnoreCase);
  readonly System.Collections.Generic.List<System.Text.RegularExpressions.Regex> git = new System.Collections.Generic.List<System.Text.RegularExpressions.Regex>();
  readonly System.Collections.Generic.HashSet<string> gitDirs = new System.Collections.Generic.HashSet<string>(StringComparer.OrdinalIgnoreCase);
  public void AddGit(System.Text.RegularExpressions.Regex value) { git.Add(value); }
  public void AllowGitDir(string rel) { gitDirs.Add(rel); }

  public void AddRootSegment(string value) { rootSegments.Add(value); }
  public void AddSecretPattern(string[] parts) {
    System.Text.RegularExpressions.Regex[] compiled = new System.Text.RegularExpressions.Regex[parts.Length];
    for (int i = 0; i < parts.Length; i++) {
      compiled[i] = new System.Text.RegularExpressions.Regex(parts[i], System.Text.RegularExpressions.RegexOptions.IgnoreCase | System.Text.RegularExpressions.RegexOptions.CultureInvariant);
    }
    secretParts.Add(compiled);
  }
  public void AddHard(System.Text.RegularExpressions.Regex value) { hard.Add(value); }
  public void AddSoft(System.Text.RegularExpressions.Regex value) { soft.Add(value); }
  public void AllowSecret(string rel) { secrets.Add(rel); }
  public void AllowDevTree(string rel) { devTree.Add(rel); }
  public void AllowLink(string rel) { links.Add(rel); }

  bool SecretShaped(string rel) {
    System.Collections.Generic.List<string> segments = new System.Collections.Generic.List<string>(rootSegments);
    segments.AddRange(rel.Split('\\'));
    int count = segments.Count;
    foreach (System.Text.RegularExpressions.Regex[] parts in secretParts) {
      int width = parts.Length;
      if (width == 0 || width > count) { continue; }
      bool match = true;
      for (int j = 0; j < width; j++) {
        if (!parts[j].IsMatch(segments[count - width + j])) { match = false; break; }
      }
      if (match) { return true; }
    }
    return false;
  }

  public bool RepositoryLayout(string probe) {
    if (git.Count == 0) { return false; }
    try {
      string bas = probe.TrimEnd('\\') + "\\";
      return File.Exists(bas + "HEAD") && Directory.Exists(bas + "objects") && Directory.Exists(bas + "refs");
    }
    catch (Exception) { return false; }
  }

  public bool Allows(string rel, string plain, string probe, int parentState, bool isLink, bool isDirectory, out int state) {
    bool secret = (parentState & 1) != 0 || SecretShaped(rel);
    bool underGit = (parentState & 2) != 0;
    int cut = rel.LastIndexOf('\\');
    string name = cut < 0 ? rel : rel.Substring(cut + 1);
    bool gitName = !isLink && git.Count > 0 && string.Equals(name, ".git", StringComparison.OrdinalIgnoreCase);
    bool repoDir = isDirectory && !isLink && RepositoryLayout(probe);
    state = (secret ? 1 : 0) | ((underGit || gitName || repoDir) ? 2 : 0);
    foreach (System.Text.RegularExpressions.Regex regex in hard) { if (regex.IsMatch(plain)) { return false; } }
    if (isLink && !links.Contains(rel)) { return false; }
    if (gitName || repoDir) { return gitDirs.Contains(rel); }
    if (secret) { return secrets.Contains(rel); }
    if (isLink) { return true; }
    if (underGit) { return gitDirs.Contains(rel); }
    foreach (System.Text.RegularExpressions.Regex regex in git) {
      if (regex.IsMatch(plain)) { return gitDirs.Contains(rel); }
    }
    foreach (System.Text.RegularExpressions.Regex regex in soft) {
      if (regex.IsMatch(plain)) { return devTree.Contains(rel); }
    }
    return true;
  }
}

public sealed class FsDeleteOutcome {
  public bool Deleted;
  public bool Moved;
  public string MovedTo;
  public string Abort;
  public int Files;
  public int Links;
  public int Dirs;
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

function Get-CanonicalPath {
    param([string]$Path)
    $normalized = ConvertTo-DenyPath -Path $Path
    if (-not $normalized.Ok) { return [pscustomobject]@{ Ok = $false; Reason = $normalized.Reason; Path = $null } }
    if ($env:OS -ne 'Windows_NT') { return [pscustomobject]@{ Ok = $true; Reason = $null; Path = $normalized.Path } }
    $probe = ConvertTo-ProbePath -Path $normalized.Path
    $final = $null
    if ($null -ne $probe) { $final = [FsSafe]::CanonicalPath($probe) }
    if ([string]::IsNullOrEmpty($final)) { return [pscustomobject]@{ Ok = $false; Reason = 'canonical-unavailable'; Path = $null } }
    [pscustomobject]@{ Ok = $true; Reason = $null; Path = $final }
}

function Get-DescendantMatchers {
    if ($null -eq $script:DescendantMatcherProvider) { return @() }
    $found = & $script:DescendantMatcherProvider
    if ($null -eq $found) { return @() }
    @($found)
}

function Get-SoftDescendantMatchers {
    if ($null -eq $script:SoftDescendantMatcherProvider) { return @() }
    $found = & $script:SoftDescendantMatcherProvider
    if ($null -eq $found) { return @() }
    @($found)
}

function Test-RepositoryLayout {
    param([string]$Path)
    $probe = ConvertTo-ProbePath -Path $Path
    if ($null -eq $probe) { return $false }
    $base = $probe.TrimEnd('\') + '\'
    try {
        return ([System.IO.File]::Exists($base + 'HEAD') -and [System.IO.Directory]::Exists($base + 'objects') -and [System.IO.Directory]::Exists($base + 'refs'))
    }
    catch { return $false }
}

function Get-GitDescendantMatchers {
    if ($null -eq $script:GitDescendantMatcherProvider) { return @() }
    $found = & $script:GitDescendantMatcherProvider
    if ($null -eq $found) { return @() }
    @($found)
}

function Get-PathSetSha256 {
    param($Paths)
    $list = @($Paths)
    if ($list.Count -eq 0) { return $null }
    $separator = [char]0
    $keys = New-Object 'string[]' $list.Count
    for ($i = 0; $i -lt $list.Count; $i++) {
        $value = [string]$list[$i]
        if ($value.Length -eq 0 -or $value -match '[\x00-\x1f]') { throw 'path-set-invalid' }
        $keys[$i] = $value.ToUpperInvariant() + [string]$separator + $value
    }
    [System.Array]::Sort($keys, [System.StringComparer]::Ordinal)
    $encoding = New-Object System.Text.UTF8Encoding($false, $true)
    $hash = [System.Security.Cryptography.IncrementalHash]::CreateHash([System.Security.Cryptography.HashAlgorithmName]::SHA256)
    try {
        $prefix = New-Object 'byte[]' 4
        foreach ($key in $keys) {
            $bytes = $encoding.GetBytes($key.Substring($key.IndexOf($separator) + 1))
            $length = $bytes.Length
            $prefix[0] = [byte](($length -shr 24) -band 0xFF)
            $prefix[1] = [byte](($length -shr 16) -band 0xFF)
            $prefix[2] = [byte](($length -shr 8) -band 0xFF)
            $prefix[3] = [byte]($length -band 0xFF)
            $hash.AppendData($prefix)
            $hash.AppendData($bytes)
        }
        $digest = $hash.GetHashAndReset()
        return (($digest | ForEach-Object { $_.ToString('x2') }) -join '')
    }
    finally { $hash.Dispose() }
}

function New-DenyCoreFailure {
    param([string]$Reason)
    [pscustomobject]@{
        Valid          = $false
        Reason         = $Reason
        Entries        = @()
        SecretNames    = @()
        SecretParts    = @()
        AllowUnc       = @()
        ProfilesDir    = $null
        OwnProfileName = $null
    }
}

function Reset-DenyCore {
    [CmdletBinding()]
    param([switch]$Refresh)
    $script:DenyCoreCache = $null
    $script:DenyCoreCacheKey = $null
    $script:DenyCoreBuiltUtc = $null
    if ($Refresh) { return Get-DenyCore -Refresh }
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
            $sid = [string](& $script:CurrentSidProvider)
            $children = @(& $script:ProfileListProvider)
            if ($children.Count -eq 0 -or [string]::IsNullOrEmpty($sid)) { return New-DenyCoreFailure -Reason 'denycore-incomplete' }
            foreach ($child in $children) {
                if ([string]$child.Sid -eq $sid) { continue }
                $imagePath = [string]$child.ImagePath
                if ([string]::IsNullOrWhiteSpace($imagePath)) { continue }
                $expanded = Expand-DenyPlaceholder -Value $imagePath
                if ($null -eq $expanded) { return New-DenyCoreFailure -Reason 'denycore-incomplete' }
                $normalized = ConvertTo-DenyPath -Path $expanded
                if (-not $normalized.Ok) { return New-DenyCoreFailure -Reason 'denycore-incomplete' }
                if ($normalized.IsRoot) { continue }
                $resolved = Resolve-DenyLongPath -Path $normalized.Path
                if ($ownProfile -and $resolved.Equals($ownProfile, [System.StringComparison]::OrdinalIgnoreCase)) { continue }
                $entries.Add([pscustomobject]@{ Id = 'other-profile'; Path = $resolved; Scope = 'tree' })
            }
        }
        catch { return New-DenyCoreFailure -Reason 'denycore-incomplete' }
    }
    $secrets = New-Object 'System.Collections.Generic.List[string]'
    $secretParts = New-Object 'System.Collections.Generic.List[string[]]'
    foreach ($name in (@($script:DenyFloorSecretNames) + @($json.secret_names))) {
        if ($name -is [string] -and $name.Length -gt 0 -and -not $secrets.Contains($name)) {
            $secrets.Add($name)
            $secretParts.Add([string[]]@($name.Split($script:Backslash, [System.StringSplitOptions]::RemoveEmptyEntries)))
        }
    }
    $allowUnc = New-Object 'System.Collections.Generic.List[string]'
    foreach ($candidate in @($json.allow_unc)) {
        if ($candidate -isnot [string]) { continue }
        $normalizedUnc = ConvertTo-DenyPath -Path $candidate
        if (-not $normalizedUnc.Ok -or $normalizedUnc.Base -notmatch '^\\\\[^\\]+\\[^\\]+$') { continue }
        $allowUnc.Add($normalizedUnc.Path)
    }
    [pscustomobject]@{
        Valid          = $true
        Reason         = $null
        Entries        = $entries.ToArray()
        SecretNames    = $secrets.ToArray()
        SecretParts    = $secretParts.ToArray()
        AllowUnc       = $allowUnc.ToArray()
        ProfilesDir    = $profilesDir
        OwnProfileName = $ownName
    }
}

function Get-DenyCore {
    [CmdletBinding()]
    param([switch]$Refresh)
    $key = $script:DenyCorePath
    $now = [datetime](& $script:DenyClock)
    if (-not $Refresh -and $null -ne $script:DenyCoreCache -and $script:DenyCoreCacheKey -eq $key -and $null -ne $script:DenyCoreBuiltUtc) {
        $age = ($now - $script:DenyCoreBuiltUtc).TotalSeconds
        if ($age -ge 0 -and $age -lt $script:DenyCoreTtlSeconds) { return $script:DenyCoreCache }
    }
    $core = Build-DenyCore -JsonPath $key
    if ($core.Valid) {
        $script:DenyCoreCache = $core
        $script:DenyCoreCacheKey = $key
        $script:DenyCoreBuiltUtc = $now
    }
    else {
        $script:DenyCoreCache = $null
        $script:DenyCoreCacheKey = $null
        $script:DenyCoreBuiltUtc = $null
    }
    return $core
}

function New-DenyResult {
    param([bool]$Denied, [string]$Reason, [string]$Path)
    [pscustomobject]@{ Denied = $Denied; Reason = $Reason; Path = $Path }
}

function Test-SecretShape {
    param([string[]]$Segments, $SecretParts, [switch]$TailOnly)
    $count = @($Segments).Count
    foreach ($parts in $SecretParts) {
        $width = @($parts).Count
        if ($width -eq 0 -or $width -gt $count) { continue }
        $first = if ($TailOnly) { $count - $width } else { 0 }
        for ($i = $first; $i -le $count - $width; $i++) {
            $match = $true
            for ($j = 0; $j -lt $width; $j++) {
                if (-not ($Segments[$i + $j] -like $parts[$j])) { $match = $false; break }
            }
            if ($match) { return $true }
        }
    }
    return $false
}

function Test-UncAllowed {
    param([string]$Path, $Core)
    foreach ($allowed in @($Core.AllowUnc)) {
        if (Test-PathBoundaryPrefix -Path $Path -Prefix $allowed) { return $true }
    }
    return $false
}

function New-DenyContext {
    param($Core, [string[]]$ExtraDeny = @())
    $entries = New-Object 'System.Collections.Generic.List[object]'
    $entries.AddRange([object[]]@($Core.Entries))
    foreach ($extra in @($ExtraDeny)) {
        if ([string]::IsNullOrWhiteSpace($extra)) { continue }
        $expandedExtra = Expand-DenyPlaceholder -Value $extra
        $normalizedExtra = if ($null -ne $expandedExtra) { ConvertTo-DenyPath -Path $expandedExtra } else { $null }
        if ($null -eq $normalizedExtra -or -not $normalizedExtra.Ok) { return $null }
        $entries.Add([pscustomobject]@{
                Id    = 'extra-deny'
                Path  = (Resolve-DenyLongPath -Path $normalizedExtra.Path)
                Scope = 'tree'
            })
    }
    [pscustomobject]@{
        Core    = $Core
        Ordered = @($entries | Sort-Object { $_.Path.Length } -Descending)
    }
}

function Get-DenyVerdict {
    param($Context, $Normalized, [string]$Full, [switch]$Descendant)
    $core = $Context.Core
    $tail = $Full.Substring($Normalized.Base.Length)
    $segments = @($tail.Split($script:Backslash, [System.StringSplitOptions]::RemoveEmptyEntries))
    $ordered = @($Context.Ordered)

    foreach ($entry in $ordered) {
        $inside = Test-PathBoundaryPrefix -Path $Full -Prefix $entry.Path
        if (-not $inside) { continue }
        $same = Test-PathBoundaryPrefix -Path $entry.Path -Prefix $Full
        if ($entry.Scope -eq 'tree' -or $same) { return New-DenyResult -Denied $true -Reason $entry.Id -Path $Full }
    }
    foreach ($entry in @($ordered | Sort-Object { $_.Path.Length })) {
        if (Test-PathBoundaryPrefix -Path $entry.Path -Prefix $Full) {
            return New-DenyResult -Denied $true -Reason ('ancestor-of:' + $entry.Id) -Path $Full
        }
    }

    if ($core.ProfilesDir -and (Test-PathBoundaryPrefix -Path $Full -Prefix $core.ProfilesDir)) {
        $below = $Full.Substring($core.ProfilesDir.Length).TrimStart('\')
        $first = $below.Split([char]'\')[0]
        if ($first -and -not $first.Equals($core.OwnProfileName, [System.StringComparison]::OrdinalIgnoreCase)) {
            return New-DenyResult -Denied $true -Reason 'other-profile' -Path $Full
        }
    }
    if ($Descendant) { return New-DenyResult -Denied $false -Reason '' -Path $Full }

    if (Test-SecretShape -Segments (@($segments) + @($Normalized.Segments)) -SecretParts $core.SecretParts) {
        return New-DenyResult -Denied $true -Reason 'secret-shape' -Path $Full
    }
    return $null
}

function Test-DenyPath {
    [CmdletBinding()]
    param([Parameter(Position = 0)][string]$Path, [string[]]$ExtraDeny = @(), [switch]$Refresh)
    try {
        $core = Get-DenyCore -Refresh:$Refresh
        if (-not $core.Valid) { return New-DenyResult -Denied $true -Reason $core.Reason -Path $null }
        $normalized = ConvertTo-DenyPath -Path $Path
        if (-not $normalized.Ok) { return New-DenyResult -Denied $true -Reason $normalized.Reason -Path $null }
        if ($normalized.Base.StartsWith('\\') -and -not (Test-UncAllowed -Path $normalized.Path -Core $core)) {
            return New-DenyResult -Denied $true -Reason 'unc-not-allowed' -Path $null
        }
        $full = Resolve-DenyLongPath -Path $normalized.Path
        $tail = $full.Substring($normalized.Base.Length)
        $segments = @($tail.Split($script:Backslash, [System.StringSplitOptions]::RemoveEmptyEntries))
        if ($segments.Count -eq 0) { return New-DenyResult -Denied $true -Reason 'drive-root' -Path $full }

        $context = New-DenyContext -Core $core -ExtraDeny $ExtraDeny
        if ($null -eq $context) { return New-DenyResult -Denied $true -Reason 'extra-deny-invalid' -Path $full }
        $verdict = Get-DenyVerdict -Context $context -Normalized $normalized -Full $full
        if ($null -ne $verdict) { return $verdict }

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

function Get-TreeProfile {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory, Position = 0)][string]$Path,
        [string[]]$ExtraDeny = @(),
        [ValidateRange(1, 2147483647)][int]$MaxEntries = 200000,
        [object[]]$Matchers,
        [object[]]$SoftMatchers,
        [object[]]$GitMatchers,
        [ValidateRange(0, 86400)][double]$BudgetSeconds = 0
    )
    $clock = [System.Diagnostics.Stopwatch]::StartNew()
    $result = [ordered]@{
        Root               = $null
        Reason             = ''
        Entries            = 0
        Files              = 0
        Dirs               = 0
        Bytes              = [long]0
        NewestWriteUtc     = $null
        OldestWriteUtc     = $null
        LinksInside        = 0
        SecretShaped       = 0
        Protected          = @()
        ProtectedCount     = 0
        ProtectedHardCount = 0
        DevTreeCount       = 0
        GitDirCount        = 0
        RootIsRepository   = $false
        Unverifiable       = 0
        Truncated          = $false
    }
    $protectedList = New-Object 'System.Collections.Generic.List[string]'
    $secretList = New-Object 'System.Collections.Generic.List[string]'
    $softList = New-Object 'System.Collections.Generic.List[string]'
    $linkList = New-Object 'System.Collections.Generic.List[string]'
    $gitList = New-Object 'System.Collections.Generic.List[string]'
    $descendantMatchers = @()
    $softCandidates = @()
    $gitCandidates = @()
    try {
        if ($PSBoundParameters.ContainsKey('Matchers')) { $descendantMatchers = @($Matchers) }
        else { $descendantMatchers = @(Get-DescendantMatchers) }
        if ($PSBoundParameters.ContainsKey('SoftMatchers')) { $softCandidates = @($SoftMatchers) }
        elseif (-not $PSBoundParameters.ContainsKey('Matchers')) { $softCandidates = @(Get-SoftDescendantMatchers) }
        if ($PSBoundParameters.ContainsKey('GitMatchers')) { $gitCandidates = @($GitMatchers) }
        elseif (-not $PSBoundParameters.ContainsKey('Matchers')) { $gitCandidates = @(Get-GitDescendantMatchers) }
    }
    catch {
        $result.Reason = 'matchers-unavailable'
        $result.Unverifiable = 1
        return (Complete-TreeProfile -Fields $result -SecretList $secretList -SoftList $softList -LinkList $linkList -GitList $gitList)
    }
    $softSet = New-Object 'System.Collections.Generic.List[object]'
    foreach ($candidate in $softCandidates) { if ($null -ne $candidate) { $softSet.Add($candidate) } }
    $gitSet = New-Object 'System.Collections.Generic.List[object]'
    foreach ($candidate in $gitCandidates) { if ($null -ne $candidate) { $gitSet.Add($candidate) } }
    $classified = New-Object 'System.Collections.Generic.List[object]'
    $classified.AddRange($softSet)
    $classified.AddRange($gitSet)
    $hardMatchers = New-Object 'System.Collections.Generic.List[object]'
    foreach ($matcher in $descendantMatchers) {
        if ($null -eq $matcher) { continue }
        $isSoft = $false
        foreach ($soft in $classified) {
            if ([object]::ReferenceEquals($matcher, $soft)) { $isSoft = $true; break }
        }
        if (-not $isSoft) { $hardMatchers.Add($matcher) }
    }
    try {
        $core = Get-DenyCore
        if (-not $core.Valid) { $result.Reason = $core.Reason; $result.Unverifiable = 1; return (Complete-TreeProfile -Fields $result -SecretList $secretList -SoftList $softList -LinkList $linkList -GitList $gitList) }
        $normalized = ConvertTo-DenyPath -Path $Path
        if (-not $normalized.Ok) { $result.Reason = $normalized.Reason; $result.Unverifiable = 1; return (Complete-TreeProfile -Fields $result -SecretList $secretList -SoftList $softList -LinkList $linkList -GitList $gitList) }
        if ($normalized.Base.StartsWith('\\') -and -not (Test-UncAllowed -Path $normalized.Path -Core $core)) {
            $result.Reason = 'unc-not-allowed'
            $result.Unverifiable = 1
            return (Complete-TreeProfile -Fields $result -SecretList $secretList -SoftList $softList -LinkList $linkList -GitList $gitList)
        }
        $root = Resolve-DenyLongPath -Path $normalized.Path
        $result.Root = $root
        $context = New-DenyContext -Core $core -ExtraDeny $ExtraDeny
        if ($null -eq $context) { $result.Reason = 'extra-deny-invalid'; $result.Unverifiable = 1; return (Complete-TreeProfile -Fields $result -SecretList $secretList -SoftList $softList -LinkList $linkList -GitList $gitList) }
        $related = New-Object 'System.Collections.Generic.List[object]'
        foreach ($entry in @($context.Ordered)) {
            if ((Test-PathBoundaryPrefix -Path $entry.Path -Prefix $root) -or (Test-PathBoundaryPrefix -Path $root -Prefix $entry.Path)) {
                $related.Add($entry)
            }
        }
        $scoped = [pscustomobject]@{ Core = $core; Ordered = $related.ToArray() }

        $state = Get-PathState -Path $root
        if ($state -ne 'present') { $result.Reason = $state; $result.Unverifiable = 1; return (Complete-TreeProfile -Fields $result -SecretList $secretList -SoftList $softList -LinkList $linkList -GitList $gitList) }
        $rootLink = [DenyNative]::LinkProbe($root)
        if ($rootLink -eq 1) {
            $result.Reason = 'root-is-link'
            $result.LinksInside = 1
            $result.Unverifiable = 1
            return (Complete-TreeProfile -Fields $result -SecretList $secretList -SoftList $softList -LinkList $linkList -GitList $gitList)
        }
        if ($rootLink -ne 0) { $result.Reason = 'unverifiable'; $result.Unverifiable = 1; return (Complete-TreeProfile -Fields $result -SecretList $secretList -SoftList $softList -LinkList $linkList -GitList $gitList) }
        $rootAttributes = & $script:PathAttributeProvider (ConvertTo-ProbePath -Path $root)
        if (-not ($rootAttributes -band [System.IO.FileAttributes]::Directory)) {
            $result.Reason = 'not-a-directory'
            $result.Unverifiable = 1
            return (Complete-TreeProfile -Fields $result -SecretList $secretList -SoftList $softList -LinkList $linkList -GitList $gitList)
        }

        $rootSegments = [string[]]@($normalized.Segments)
        $seed = Test-SecretShape -Segments $rootSegments -SecretParts $core.SecretParts
        $stack = New-Object 'System.Collections.Generic.Stack[object]'
        $rootGit = $gitSet.Count -gt 0 -and (Test-RepositoryLayout -Path $root)
        if ($rootGit) { $result.RootIsRepository = $true }
        $stack.Push([pscustomobject]@{ Dir = $root; Rel = ''; Segments = $rootSegments; Secret = $seed; Git = $rootGit })
        $newest = $null
        $oldest = $null
        $bytes = [long]0
        while ($stack.Count -gt 0 -and -not $result.Truncated) {
            if ($BudgetSeconds -gt 0 -and $clock.Elapsed.TotalSeconds -gt $BudgetSeconds) {
                $result.Reason = 'budget-exceeded'
                $result.Truncated = $true
                $result.Unverifiable++
                break
            }
            $item = $stack.Pop()
            $probeDirectory = ConvertTo-ProbePath -Path $item.Dir
            try {
                if ($null -eq $probeDirectory) { throw 'unprobeable' }
                $children = @(& $script:TreeEntryProvider $probeDirectory)
            }
            catch {
                $result.Unverifiable++
                continue
            }
            $prefix = $item.Dir.TrimEnd('\') + '\'
            foreach ($child in $children) {
                if ($result.Entries -ge $MaxEntries) { $result.Truncated = $true; break }
                if ($BudgetSeconds -gt 0 -and ($result.Entries % 1024) -eq 1023 -and $clock.Elapsed.TotalSeconds -gt $BudgetSeconds) {
                    $result.Reason = 'budget-exceeded'
                    $result.Truncated = $true
                    $result.Unverifiable++
                    break
                }
                $result.Entries++
                $name = $null
                try {
                    $name = [string]$child.Name
                    $attributes = $child.Attributes
                    $isDirectory = [bool]($attributes -band [System.IO.FileAttributes]::Directory)
                    $isReparse = [bool]($attributes -band [System.IO.FileAttributes]::ReparsePoint)
                    $written = [datetime]$child.LastWriteTimeUtc
                    $length = [long]0
                    if (-not $isDirectory -and -not $isReparse) { $length = [long]$child.Length }
                }
                catch {
                    $result.Unverifiable++
                    continue
                }
                $childPath = $prefix + $name
                $relative = if ($item.Rel) { $item.Rel + '\' + $name } else { $name }
                $isLink = $false
                if ($isReparse) {
                    $probe = [DenyNative]::LinkProbe($childPath)
                    if ($probe -eq 1) { $isLink = $true }
                    elseif ($probe -ne 0) { $result.Unverifiable++; continue }
                    else { try { if (-not $isDirectory) { $length = [long]$child.Length } } catch { $result.Unverifiable++; continue } }
                }
                if ($isDirectory) { $result.Dirs++ } else { $result.Files++ }
                if (-not $isLink) { $bytes += $length }
                if ($null -eq $newest -or $written -gt $newest) { $newest = $written }
                if ($null -eq $oldest -or $written -lt $oldest) { $oldest = $written }

                $segments = [string[]]@($item.Segments + $name)
                $secret = $item.Secret -or (Test-SecretShape -Segments $segments -SecretParts $core.SecretParts -TailOnly)
                if ($secret) { $result.SecretShaped++ }
                if ($isLink) { $result.LinksInside++; $linkList.Add($relative) }
                $category = $null
                $childNormalized = ConvertTo-DenyPath -Path $childPath
                if (-not $childNormalized.Ok) { $category = 'hard' }
                else {
                    $verdict = Get-DenyVerdict -Context $scoped -Normalized $childNormalized -Full $childNormalized.Path -Descendant
                    if ($verdict.Denied) { $category = 'hard' }
                    else {
                        foreach ($matcher in $hardMatchers) {
                            if ($matcher.IsMatch($childNormalized.Path)) { $category = 'hard'; break }
                        }
                    }
                }
                $gitName = $gitSet.Count -gt 0 -and -not $isLink -and $name.Equals('.git', [System.StringComparison]::OrdinalIgnoreCase)
                $repoDir = $gitSet.Count -gt 0 -and $isDirectory -and -not $isLink -and (Test-RepositoryLayout -Path $childPath)
                $underGit = [bool]$item.Git
                if ($gitName -and -not $item.Rel) { $result.RootIsRepository = $true }
                if ($null -eq $category) {
                    if ($gitName -or $repoDir) { $category = 'git' }
                    elseif ($secret) { $category = 'secret' }
                    elseif ($isLink) { $category = 'link' }
                    elseif ($underGit) { $category = 'git' }
                    else {
                        foreach ($matcher in $gitSet) {
                            if ($matcher.IsMatch($childNormalized.Path)) { $category = 'git'; break }
                        }
                        if ($null -eq $category) {
                            foreach ($matcher in $softSet) {
                                if ($matcher.IsMatch($childNormalized.Path)) { $category = 'soft'; break }
                            }
                        }
                    }
                }
                if ($null -ne $category) {
                    $result.ProtectedCount++
                    if ($protectedList.Count -lt 200) { $protectedList.Add($relative) }
                    if ($category -eq 'secret') { $secretList.Add($relative) }
                    elseif ($category -eq 'soft') { $softList.Add($relative); $result.DevTreeCount++ }
                    elseif ($category -eq 'git') { $gitList.Add($relative); $result.GitDirCount++ }
                    elseif ($category -eq 'hard') { $result.ProtectedHardCount++ }
                    if ($secretList.Count -gt $script:AcceptanceSetCeiling -or $softList.Count -gt $script:AcceptanceSetCeiling -or $linkList.Count -gt $script:AcceptanceSetCeiling -or $gitList.Count -gt $script:AcceptanceSetCeiling) {
                        $result.Truncated = $true
                        $result.Unverifiable++
                        break
                    }
                }
                if ($isDirectory -and -not $isLink) {
                    $stack.Push([pscustomobject]@{ Dir = $childPath; Rel = $relative; Segments = $segments; Secret = $secret; Git = ($underGit -or $repoDir -or $gitName) })
                }
            }
        }
        $result.Bytes = $bytes
        $result.NewestWriteUtc = $newest
        $result.OldestWriteUtc = $oldest
    }
    catch {
        $result.Reason = 'walk-failed'
        $result.Unverifiable++
    }
    $result.Protected = $protectedList.ToArray()
    Complete-TreeProfile -Fields $result -SecretList $secretList -SoftList $softList -LinkList $linkList -GitList $gitList
}

function Complete-TreeProfile {
    param([System.Collections.IDictionary]$Fields, $SecretList, $SoftList, $LinkList, $GitList)
    $Fields['SecretPaths'] = $SecretList.ToArray()
    $Fields['DevTreePaths'] = $SoftList.ToArray()
    $Fields['LinkPaths'] = $LinkList.ToArray()
    $Fields['GitDirPaths'] = $GitList.ToArray()
    $Fields['SecretSetSha256'] = $null
    $Fields['DevTreeSetSha256'] = $null
    $Fields['GitDirSetSha256'] = $null
    try {
        $Fields['SecretSetSha256'] = Get-PathSetSha256 -Paths $Fields['SecretPaths']
        $Fields['DevTreeSetSha256'] = Get-PathSetSha256 -Paths $Fields['DevTreePaths']
        $Fields['GitDirSetSha256'] = Get-PathSetSha256 -Paths $Fields['GitDirPaths']
    }
    catch {
        $Fields['SecretSetSha256'] = $null
        $Fields['DevTreeSetSha256'] = $null
        $Fields['GitDirSetSha256'] = $null
        if (-not $Fields['Reason']) { $Fields['Reason'] = 'set-hash-failed' }
        $Fields['Unverifiable'] = [int]$Fields['Unverifiable'] + 1
    }
    [pscustomobject]$Fields
}
