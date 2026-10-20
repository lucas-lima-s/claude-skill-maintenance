if (-not (Get-Command -Name ConvertTo-ProbePath -ErrorAction SilentlyContinue)) {
    . (Join-Path $PSScriptRoot 'denycore.ps1')
}

if ($env:OS -eq 'Windows_NT' -and -not ('MaintNative' -as [type])) {
    Add-Type -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using Microsoft.Win32.SafeHandles;

public class MaintScan {
  public long Allocated;
  public long Logical;
  public long Recoverable;
  public long SharedOutside;
  public long CloudLogical;
  public long CloudFiles;
  public long CloudDirs;
  public long Files;
  public long Directories;
  public long Hardlinks;
  public long AlreadyCounted;
  public long SecretShaped;
  public long Errors;
  public List<string> Links = new List<string>();
  public List<string> ErrorPaths = new List<string>();
}

public static class MaintNative {
  [StructLayout(LayoutKind.Sequential)]
  struct BY_HANDLE_FILE_INFORMATION {
    public uint dwFileAttributes;
    public System.Runtime.InteropServices.ComTypes.FILETIME ftCreationTime;
    public System.Runtime.InteropServices.ComTypes.FILETIME ftLastAccessTime;
    public System.Runtime.InteropServices.ComTypes.FILETIME ftLastWriteTime;
    public uint dwVolumeSerialNumber;
    public uint nFileSizeHigh;
    public uint nFileSizeLow;
    public uint nNumberOfLinks;
    public uint nFileIndexHigh;
    public uint nFileIndexLow;
  }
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
  static extern SafeFileHandle CreateFileW(string name, uint access, uint share, IntPtr security, uint disposition, uint flags, IntPtr template);
  [DllImport("kernel32.dll", SetLastError = true)]
  static extern bool GetFileInformationByHandle(SafeFileHandle handle, out BY_HANDLE_FILE_INFORMATION info);
  [DllImport("kernel32.dll", SetLastError = true)]
  static extern bool GetFileInformationByHandleEx(SafeFileHandle handle, int infoClass, IntPtr buffer, uint size);
  [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
  static extern uint GetFinalPathNameByHandleW(SafeFileHandle handle, StringBuilder buffer, uint size, uint flags);
  [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
  static extern bool GetVolumePathNameW(string file, StringBuilder buffer, uint size);
  [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
  static extern bool GetVolumeNameForVolumeMountPointW(string mountPoint, StringBuilder buffer, uint size);
  [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
  static extern bool GetDiskFreeSpaceW(string root, out uint sectorsPerCluster, out uint bytesPerSector, out uint freeClusters, out uint totalClusters);
  [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
  static extern bool GetDiskFreeSpaceExW(string directory, out ulong available, out ulong total, out ulong free);
  [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
  static extern uint GetCompressedFileSizeW(string name, out uint high);
  [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
  static extern IntPtr FindFirstFileW(string name, out WIN32_FIND_DATA data);
  [DllImport("kernel32.dll")]
  static extern bool FindClose(IntPtr handle);

  const uint BackupSemantics = 0x02000000;
  const uint OpenReparsePoint = 0x00200000;
  const uint OpenNoRecall = 0x00100000;
  const uint ReadAttributes = 0x80;
  const uint ShareAll = 7;
  const uint OpenExisting = 3;
  const uint CloudMask = 0x00400000 | 0x00040000 | 0x00001000 | 0x00080000 | 0x00100000;

  static SafeFileHandle OpenQuery(string probe, bool openReparse) {
    uint flags = BackupSemantics | OpenNoRecall;
    if (openReparse) { flags |= OpenReparsePoint; }
    return CreateFileW(probe, ReadAttributes, ShareAll, IntPtr.Zero, OpenExisting, flags, IntPtr.Zero);
  }

  public static string Identity(string probe, bool openReparse) {
    using (SafeFileHandle handle = OpenQuery(probe, openReparse)) {
      if (handle.IsInvalid) { return null; }
      BY_HANDLE_FILE_INFORMATION info;
      if (!GetFileInformationByHandle(handle, out info)) { return null; }
      string key = null;
      IntPtr buffer = Marshal.AllocHGlobal(32);
      try {
        if (GetFileInformationByHandleEx(handle, 18, buffer, 24)) {
          byte[] raw = new byte[24];
          Marshal.Copy(buffer, raw, 0, 24);
          key = BitConverter.ToString(raw).Replace("-", "");
        }
      }
      finally { Marshal.FreeHGlobal(buffer); }
      if (key == null) {
        key = info.dwVolumeSerialNumber.ToString("x8") + info.nFileIndexHigh.ToString("x8") + info.nFileIndexLow.ToString("x8");
      }
      return key + "|" + info.nNumberOfLinks.ToString() + "|" + info.dwFileAttributes.ToString();
    }
  }

  public static long ReparseTag(string probe) {
    WIN32_FIND_DATA data;
    IntPtr handle = FindFirstFileW(probe, out data);
    if (handle == new IntPtr(-1)) { return -1; }
    FindClose(handle);
    if ((data.dwFileAttributes & 0x400) == 0) { return 0; }
    return (long)data.dwReserved0;
  }

  public static string FinalPath(string probe) {
    using (SafeFileHandle handle = CreateFileW(probe, ReadAttributes, ShareAll, IntPtr.Zero, OpenExisting, BackupSemantics | OpenNoRecall, IntPtr.Zero)) {
      if (handle.IsInvalid) { return null; }
      StringBuilder builder = new StringBuilder(32768);
      uint length = GetFinalPathNameByHandleW(handle, builder, (uint)builder.Capacity, 0);
      if (length == 0 || length >= builder.Capacity) { return null; }
      return builder.ToString();
    }
  }

  public static string VolumeInfo(string probe) {
    string path = probe;
    if (path.StartsWith("\\\\?\\UNC\\", StringComparison.OrdinalIgnoreCase)) {
      string[] parts = path.Substring(8).Split('\\');
      if (parts.Length < 2) { return null; }
      string share = "\\\\" + parts[0] + "\\" + parts[1] + "\\";
      return share.ToLowerInvariant() + "|" + share;
    }
    StringBuilder root = new StringBuilder(1024);
    if (!GetVolumePathNameW(path, root, 1024)) { return null; }
    string rootPath = root.ToString();
    if (rootPath.StartsWith("\\\\?\\", StringComparison.Ordinal)) { rootPath = rootPath.Substring(4); }
    if (!rootPath.EndsWith("\\")) { rootPath += "\\"; }
    StringBuilder name = new StringBuilder(1024);
    if (!GetVolumeNameForVolumeMountPointW(rootPath, name, 1024)) { return null; }
    return name.ToString().ToLowerInvariant() + "|" + rootPath;
  }

  public static long ClusterSize(string rootPath) {
    uint sectors; uint bytes; uint free; uint total;
    if (!GetDiskFreeSpaceW(rootPath, out sectors, out bytes, out free, out total)) { return 0; }
    return (long)sectors * (long)bytes;
  }

  public static string FreeBytes(string path) {
    ulong available; ulong total; ulong free;
    if (!GetDiskFreeSpaceExW(path, out available, out total, out free)) { return null; }
    return available.ToString() + "|" + total.ToString();
  }

  public static long CompressedSize(string probe) {
    uint high;
    uint low = GetCompressedFileSizeW(probe, out high);
    if (low == 0xFFFFFFFF && Marshal.GetLastWin32Error() != 0) { return -1; }
    return ((long)high << 32) | (long)low;
  }

  public static string Sha256(string probe) {
    using (FileStream stream = new FileStream(probe, FileMode.Open, FileAccess.Read, FileShare.Read, 1048576, FileOptions.SequentialScan))
    using (SHA256 sha = SHA256.Create()) {
      byte[] hash = sha.ComputeHash(stream);
      StringBuilder builder = new StringBuilder(64);
      foreach (byte b in hash) { builder.Append(b.ToString("x2")); }
      return builder.ToString();
    }
  }

  static long RoundUp(long length, long cluster) {
    if (length <= 0) { return 0; }
    if (cluster <= 0) { return length; }
    return ((length + cluster - 1) / cluster) * cluster;
  }

  static void NoteError(MaintScan result, string path) {
    result.Errors++;
    if (result.ErrorPaths.Count < 50) { result.ErrorPaths.Add(path); }
  }

  static void Visit(MaintScan result, Stack<string> pending, Dictionary<string, long[]> local, string full, string name, uint attrs, long length, long cluster, HashSet<string> seen, Regex secret) {
    bool isDir = (attrs & 0x10) != 0;
    if (secret != null && secret.IsMatch(name)) {
      result.SecretShaped++;
      if (!isDir) {
        result.Files++;
        result.Logical += length;
        result.Allocated += RoundUp(length, cluster);
      }
      return;
    }
    bool useCompressed = (attrs & 0x800) != 0 || (attrs & 0x200) != 0;
    bool cloud = (attrs & CloudMask) != 0;
    if ((attrs & 0x400) != 0) {
      long tag = ReparseTag(full);
      if (tag < 0) { NoteError(result, full); return; }
      if ((tag & 0xFFFF0FFF) == 0x9000001A) {
        cloud = true;
      }
      else if (tag == 0x80000017 || tag == 0x80000013) {
        useCompressed = true;
      }
      else {
        result.Links.Add(full + "|" + tag.ToString("x8"));
        return;
      }
    }
    if (cloud) {
      if (isDir) { result.CloudDirs++; }
      else {
        result.CloudFiles++;
        result.Files++;
        result.Logical += length;
        result.CloudLogical += length;
      }
      return;
    }
    if (isDir) {
      result.Directories++;
      pending.Push(full);
      return;
    }
    result.Files++;
    result.Logical += length;
    string identity = Identity(full, true);
    long physical = length;
    if (useCompressed) {
      long compressed = CompressedSize(full);
      if (compressed >= 0) { physical = compressed; }
    }
    long allocated = RoundUp(physical, cluster);
    if (identity == null) {
      NoteError(result, full);
      result.Allocated += allocated;
      return;
    }
    string[] parts = identity.Split('|');
    string key = parts[0];
    long links = long.Parse(parts[1]);
    long[] record;
    if (local.TryGetValue(key, out record)) {
      record[2]++;
      result.AlreadyCounted++;
      result.Files--;
      result.Logical -= length;
      return;
    }
    record = new long[] { allocated, links, 1 };
    local[key] = record;
    if (seen != null && !seen.Add(key)) {
      record[0] = -1;
      result.AlreadyCounted++;
      result.Files--;
      result.Logical -= length;
      return;
    }
    if (links > 1) { result.Hardlinks++; }
    result.Allocated += allocated;
    result.Recoverable += allocated;
  }

  public static MaintScan Scan(string root, long cluster, HashSet<string> seen, Regex secret) {
    MaintScan result = new MaintScan();
    Dictionary<string, long[]> local = new Dictionary<string, long[]>();
    Stack<string> pending = new Stack<string>();
    try {
      uint attrs = (uint)File.GetAttributes(root);
      string name = root.TrimEnd('\\');
      int cut = name.LastIndexOf('\\');
      if (cut >= 0) { name = name.Substring(cut + 1); }
      long length = 0;
      if ((attrs & 0x10) == 0) { length = new FileInfo(root).Length; }
      Visit(result, pending, local, root, name, attrs, length, cluster, seen, secret);
    }
    catch (Exception) {
      NoteError(result, root);
      return result;
    }
    while (pending.Count > 0) {
      string directory = pending.Pop();
      try {
        DirectoryInfo info = new DirectoryInfo(directory);
        foreach (FileSystemInfo entry in info.EnumerateFileSystemInfos()) {
          try {
            uint entryAttrs = (uint)entry.Attributes;
            long entryLength = 0;
            if ((entryAttrs & 0x10) == 0) { entryLength = ((FileInfo)entry).Length; }
            Visit(result, pending, local, directory + "\\" + entry.Name, entry.Name, entryAttrs, entryLength, cluster, seen, secret);
          }
          catch (Exception) { NoteError(result, directory + "\\" + entry.Name); }
        }
      }
      catch (Exception) { NoteError(result, directory); }
    }
    foreach (KeyValuePair<string, long[]> pair in local) {
      long[] record = pair.Value;
      if (record[0] >= 0 && record[1] > 1 && record[2] < record[1]) {
        result.SharedOutside += record[0];
      }
    }
    result.Recoverable -= result.SharedOutside;
    return result;
  }
}
'@
}

$script:MeasureDefaultCluster = 4096
$script:MeasureClock = { [datetime]::UtcNow }
$script:MeasureSleep = { param($Seconds) Start-Sleep -Seconds $Seconds }
$script:VolumeProvider = {
    param($ProbePath)
    $raw = [MaintNative]::VolumeInfo($ProbePath)
    if ($null -eq $raw) { return $null }
    $cut = $raw.IndexOf('|')
    [pscustomobject]@{ Id = $raw.Substring(0, $cut); Path = $raw.Substring($cut + 1) }
}
$script:ClusterSizeProvider = {
    param($Volume, $ProbePath)
    [long][MaintNative]::ClusterSize($Volume.Path)
}
$script:FreeSpaceProvider = {
    param($Root)
    $raw = [MaintNative]::FreeBytes($Root)
    if ($null -eq $raw) { return $null }
    $parts = $raw.Split('|')
    [pscustomobject]@{ Free = [long]$parts[0]; Total = [long]$parts[1] }
}

function ConvertFrom-ProbePath {
    param([string]$Path)
    if ([string]::IsNullOrEmpty($Path)) { return $Path }
    if ($Path.StartsWith('\\?\UNC\', [System.StringComparison]::OrdinalIgnoreCase)) { return '\\' + $Path.Substring(8) }
    if ($Path.StartsWith('\\?\', [System.StringComparison]::Ordinal)) { return $Path.Substring(4) }
    $Path
}

function Get-MaintVolume {
    [CmdletBinding()]
    param([Parameter(Mandatory)][string]$ProbePath)
    try { & $script:VolumeProvider $ProbePath }
    catch { $null }
}

function New-AllocatedSeenSet {
    New-Object 'System.Collections.Generic.HashSet[string]'
}

function ConvertTo-SecretRegex {
    param([string[]]$Names)
    $parts = foreach ($name in @($Names)) {
        if ([string]::IsNullOrEmpty($name)) { continue }
        $escaped = [regex]::Escape($name).Replace('\*', '.*').Replace('\?', '.')
        '(?:' + $escaped + ')'
    }
    if (@($parts).Count -eq 0) { return $null }
    $options = [System.Text.RegularExpressions.RegexOptions]::IgnoreCase -bor [System.Text.RegularExpressions.RegexOptions]::CultureInvariant
    $pattern = '^(?:' + (@($parts) -join '|') + ')$'
    New-Object System.Text.RegularExpressions.Regex -ArgumentList @($pattern, $options)
}

function New-AllocatedResult {
    param([string]$Path)
    [pscustomobject]@{
        Path                = $Path
        Complete            = $true
        Reasons             = @()
        AllocatedBytes      = [long]0
        LogicalBytes        = [long]0
        RecoverableBytes    = [long]0
        SharedOutsideBytes  = [long]0
        CloudLogicalBytes   = [long]0
        CloudFileCount      = [long]0
        CloudDirectoryCount = [long]0
        FileCount           = [long]0
        DirectoryCount      = [long]0
        HardlinkFileCount   = [long]0
        AlreadyCountedCount = [long]0
        SecretShapedCount   = [long]0
        ErrorCount          = [long]0
        ByVolume            = @()
        Links               = @()
    }
}

function Add-AllocatedReason {
    param($Result, [string]$Reason)
    if ($Reason -notin $Result.Reasons) { $Result.Reasons = @($Result.Reasons) + $Reason }
    $Result.Complete = $false
}

function Get-AllocatedSize {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)][string]$Path,
        [switch]$IncludeLinkTargets,
        [System.Collections.Generic.HashSet[string]]$SeenIds
    )
    $result = New-AllocatedResult -Path $Path
    $core = Get-DenyCore
    if (-not $core.Valid) {
        Add-AllocatedReason -Result $result -Reason 'denycore-invalid'
        return $result
    }
    $probe = ConvertTo-ProbePath -Path $Path
    if ($null -eq $probe) {
        Add-AllocatedReason -Result $result -Reason 'invalid-path'
        return $result
    }
    $secret = ConvertTo-SecretRegex -Names $core.SecretNames
    if ($null -eq $SeenIds) { $SeenIds = New-AllocatedSeenSet }
    $queue = New-Object 'System.Collections.Generic.Queue[string]'
    $queue.Enqueue($probe)
    $visited = @{}
    $volumes = @{}
    $links = New-Object 'System.Collections.Generic.List[object]'
    while ($queue.Count -gt 0) {
        $root = $queue.Dequeue()
        $visitKey = $root.ToLowerInvariant()
        if ($visited.ContainsKey($visitKey)) { continue }
        $visited[$visitKey] = $true
        $volume = Get-MaintVolume -ProbePath $root
        if ($null -eq $volume) {
            Add-AllocatedReason -Result $result -Reason 'volume-unknown'
            continue
        }
        $cluster = [long]0
        try { $cluster = [long](& $script:ClusterSizeProvider $volume $root) } catch { $cluster = 0 }
        if ($cluster -le 0) {
            $cluster = [long]$script:MeasureDefaultCluster
            Add-AllocatedReason -Result $result -Reason 'cluster-size-assumed'
        }
        $scan = [MaintNative]::Scan($root, $cluster, $SeenIds, $secret)
        $bucket = $volumes[$volume.Id]
        if ($null -eq $bucket) {
            $bucket = [pscustomobject]@{
                Volume           = $volume.Id
                VolumePath       = $volume.Path
                ClusterSize      = $cluster
                AllocatedBytes   = [long]0
                LogicalBytes     = [long]0
                RecoverableBytes = [long]0
            }
            $volumes[$volume.Id] = $bucket
        }
        $bucket.AllocatedBytes += $scan.Allocated
        $bucket.LogicalBytes += $scan.Logical
        $bucket.RecoverableBytes += $scan.Recoverable
        $result.AllocatedBytes += $scan.Allocated
        $result.LogicalBytes += $scan.Logical
        $result.RecoverableBytes += $scan.Recoverable
        $result.SharedOutsideBytes += $scan.SharedOutside
        $result.CloudLogicalBytes += $scan.CloudLogical
        $result.CloudFileCount += $scan.CloudFiles
        $result.CloudDirectoryCount += $scan.CloudDirs
        $result.FileCount += $scan.Files
        $result.DirectoryCount += $scan.Directories
        $result.HardlinkFileCount += $scan.Hardlinks
        $result.AlreadyCountedCount += $scan.AlreadyCounted
        $result.SecretShapedCount += $scan.SecretShaped
        $result.ErrorCount += $scan.Errors
        if ($scan.Errors -gt 0) { Add-AllocatedReason -Result $result -Reason ('scan-errors:' + $scan.Errors) }
        foreach ($entry in $scan.Links) {
            $cut = $entry.LastIndexOf('|')
            $linkPath = $entry.Substring(0, $cut)
            $tag = $entry.Substring($cut + 1)
            $target = [MaintNative]::FinalPath($linkPath)
            $targetVolume = $null
            $counted = 'broken'
            if ($null -ne $target) {
                $targetInfo = Get-MaintVolume -ProbePath $target
                if ($null -ne $targetInfo) { $targetVolume = $targetInfo.Id }
                if ($IncludeLinkTargets) {
                    if ($visited.ContainsKey($target.ToLowerInvariant())) { $counted = 'already-measured' }
                    else {
                        $counted = 'followed-as-target'
                        $queue.Enqueue($target)
                    }
                }
                else { $counted = 'not-followed' }
            }
            $links.Add([pscustomobject]@{
                    Path         = ConvertFrom-ProbePath -Path $linkPath
                    Tag          = $tag
                    Target       = ConvertFrom-ProbePath -Path $target
                    TargetVolume = $targetVolume
                    SameVolume   = ($null -ne $targetVolume -and $targetVolume -eq $volume.Id)
                    Counted      = $counted
                })
        }
    }
    $result.ByVolume = @($volumes.Values | Sort-Object Volume)
    $result.Links = $links.ToArray()
    $result
}

function ConvertTo-FreeSpaceRoot {
    param([string]$Drive)
    if ($Drive -match '^[A-Za-z]:?\\?$') { return ($Drive.Substring(0, 1).ToUpperInvariant() + ':\') }
    if ($Drive -match '^[A-Za-z]:\\.+') {
        if (-not $Drive.EndsWith('\')) { return $Drive + '\' }
        return $Drive
    }
    return $null
}

function Get-FreeSpaceSample {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)][string]$Drive,
        [scriptblock]$Clock,
        [scriptblock]$FreeSpaceProvider
    )
    $root = ConvertTo-FreeSpaceRoot -Drive $Drive
    if ($null -eq $root) { throw "invalid drive: $Drive" }
    if ($null -eq $Clock) { $Clock = $script:MeasureClock }
    if ($null -eq $FreeSpaceProvider) { $FreeSpaceProvider = $script:FreeSpaceProvider }
    $info = & $FreeSpaceProvider $root
    if ($null -eq $info) { throw "free space unavailable: $Drive" }
    [pscustomobject]@{
        Drive      = $Drive
        Root       = $root
        FreeBytes  = [long]$info.Free
        TotalBytes = [long]$info.Total
        SampledUtc = [datetime](& $Clock)
    }
}

function Measure-FreeSpace {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)][string]$Drive,
        [scriptblock]$Action,
        [ValidateRange(0, 3600)][int]$SettleSeconds = 0,
        [scriptblock]$Clock,
        [scriptblock]$FreeSpaceProvider,
        [scriptblock]$Sleep
    )
    $sampleArgs = @{ Drive = $Drive }
    if ($null -ne $Clock) { $sampleArgs['Clock'] = $Clock }
    if ($null -ne $FreeSpaceProvider) { $sampleArgs['FreeSpaceProvider'] = $FreeSpaceProvider }
    $before = Get-FreeSpaceSample @sampleArgs
    if ($null -eq $Action) { return $before }
    if ($null -eq $Sleep) { $Sleep = $script:MeasureSleep }
    $succeeded = $true
    $actionError = $null
    try { & $Action | Out-Null }
    catch {
        $succeeded = $false
        $actionError = [string]$_.Exception.Message
    }
    if ($SettleSeconds -gt 0) { & $Sleep $SettleSeconds | Out-Null }
    $after = Get-FreeSpaceSample @sampleArgs
    [pscustomobject]@{
        Drive           = $Drive
        FreeBeforeBytes = $before.FreeBytes
        FreeAfterBytes  = $after.FreeBytes
        DeltaBytes      = [long]($after.FreeBytes - $before.FreeBytes)
        WindowStartUtc  = $before.SampledUtc
        WindowEndUtc    = $after.SampledUtc
        WindowSeconds   = [double]($after.SampledUtc - $before.SampledUtc).TotalSeconds
        SettleSeconds   = $SettleSeconds
        ActionSucceeded = $succeeded
        ActionError     = $actionError
    }
}

function Test-MeasurementContaminated {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)][long]$Deleted,
        [Parameter(Mandatory)][long]$FreeBefore,
        [Parameter(Mandatory)][long]$FreeAfter,
        [long]$Tolerance = 104857600,
        [double]$TolerancePercent = 10
    )
    if ($Deleted -lt 0) { throw 'deleted bytes must not be negative' }
    if ($Tolerance -lt 0 -or $TolerancePercent -lt 0) { throw 'tolerance must not be negative' }
    $observed = [long]($FreeAfter - $FreeBefore)
    $toleranceBytes = [long][math]::Max([double]$Tolerance, [math]::Ceiling([double]$Deleted * $TolerancePercent / 100.0))
    $difference = [long]($observed - $Deleted)
    $direction = 'consistent'
    $alert = $null
    if ($difference -gt $toleranceBytes) {
        $direction = 'more-freed'
        $alert = "contaminated: free space grew by $difference bytes more than the deleted $Deleted bytes; a parallel session or another process also freed space, so the result is joint and must not be attributed to this run"
    }
    elseif ($difference -lt (-1 * $toleranceBytes)) {
        $direction = 'less-freed'
        $alert = "contaminated: free space grew by $([math]::Abs($difference)) bytes less than the deleted $Deleted bytes; another process consumed space or the removal did not free it (shared hardlinks, cloud files, snapshots, trash), so the deleted size must not be reported as recovered"
    }
    [pscustomobject]@{
        Contaminated   = ($null -ne $alert)
        Direction      = $direction
        DeletedBytes   = $Deleted
        ObservedBytes  = $observed
        DifferenceBytes = $difference
        ToleranceBytes = $toleranceBytes
        Joint          = ($null -ne $alert)
        Alert          = $alert
    }
}
