$script:BaselineProtectedPatterns = @(
    '[\\/]\.git($|[\\/])', '[\\/]node_modules($|[\\/])', '[\\/]\.venv($|[\\/])',
    '[\\/]site-packages($|[\\/])', '\.dist-info($|[\\/])'
)
$script:Config = $null
$script:ProtectedPatterns = $script:BaselineProtectedPatterns

if (-not ('FsSafe' -as [type])) {
    Add-Type -TypeDefinition @'
using System; using System.IO;
public static class FsSafe {
  public static void DeleteTree(string path) {
    var di = new DirectoryInfo(path);
    if ((di.Attributes & FileAttributes.ReparsePoint) != 0) { di.Delete(false); return; }
    foreach (var fsi in di.GetFileSystemInfos()) {
      if ((fsi.Attributes & FileAttributes.ReparsePoint) != 0) { if (fsi is DirectoryInfo) ((DirectoryInfo)fsi).Delete(false); else fsi.Delete(); }
      else if (fsi is DirectoryInfo) { DeleteTree(fsi.FullName); }
      else { if ((fsi.Attributes & FileAttributes.ReadOnly)!=0) fsi.Attributes &= ~FileAttributes.ReadOnly; fsi.Delete(); }
    }
    if ((di.Attributes & FileAttributes.ReadOnly)!=0) di.Attributes &= ~FileAttributes.ReadOnly;
    di.Delete(false);
  }
}
'@
}

function Import-MaintenanceConfig {
    param([string]$Path)
    if (-not $Path) {
        $root = Split-Path -Parent $PSScriptRoot
        $Path = Join-Path $root 'config/maintenance.json'
        if (-not (Test-Path -LiteralPath $Path)) {
            $Path = Join-Path $root 'config/maintenance.example.json'
        }
    }
    $cfg = Get-Content -LiteralPath $Path -Raw | ConvertFrom-Json
    $script:Config = $cfg

    $patterns = @() + $script:BaselineProtectedPatterns
    if ($cfg.protected_patterns) { $patterns += $cfg.protected_patterns }
    if ($cfg.protected_paths) {
        foreach ($p in $cfg.protected_paths) {
            $patterns += ('^' + [regex]::Escape($p))
        }
    }
    $script:ProtectedPatterns = $patterns
    return $cfg
}

function Get-MaintenanceConfig {
    if ($null -eq $script:Config) { Import-MaintenanceConfig | Out-Null }
    return $script:Config
}

function Test-ProtectedPath {
    param([string]$Path)
    foreach ($p in $script:ProtectedPatterns) { if ($Path -match $p) { return $true } }
    return $false
}

function Get-FreeGB { param([string]$Drive) [math]::Round((Get-Volume -DriveLetter $Drive).SizeRemaining / 1GB, 2) }

function Invoke-SafeDelete {
    param([string]$Path)
    if (Test-ProtectedPath $Path) { return [pscustomobject]@{ Path = $Path; Status = 'PROTECTED' } }
    if (-not (Test-Path -LiteralPath $Path)) { return [pscustomobject]@{ Path = $Path; Status = 'absent' } }
    Remove-Item -LiteralPath $Path -Recurse -Force -ErrorAction SilentlyContinue
    if (Test-Path -LiteralPath $Path) { try { [FsSafe]::DeleteTree($Path) } catch {} }
    $status = if (Test-Path -LiteralPath $Path) { 'LEFT' } else { 'removed' }
    [pscustomobject]@{ Path = $Path; Status = $status }
}

function Measure-Recovery {
    param([scriptblock]$Action, [string[]]$Drives = $null)
    if (-not $Drives) {
        $cfgDrives = (Get-MaintenanceConfig).drives
        if ($cfgDrives -and $cfgDrives.Count -gt 0) {
            $Drives = $cfgDrives
        } else {
            $Drives = @(Get-Volume | Where-Object { $_.DriveType -eq 'Fixed' -and $_.DriveLetter } | ForEach-Object { $_.DriveLetter })
        }
    }
    $before = @{}; foreach ($d in $Drives) { $before[$d] = Get-FreeGB $d }
    & $Action
    foreach ($d in $Drives) {
        $after = Get-FreeGB $d
        '{0}: {1} -> {2} GB (recovered {3})' -f $d, $before[$d], $after, [math]::Round($after - $before[$d], 2)
    }
}

function Remove-EmptyFolders {
    param([string]$Root, [int]$MaxDepth = 6)
    if (-not (Test-Path -LiteralPath $Root)) { return }
    $removed = 0
    Get-ChildItem -LiteralPath $Root -Recurse -Directory -Force -ErrorAction SilentlyContinue |
        Where-Object { -not ($_.Attributes -match 'ReparsePoint') -and -not (Test-ProtectedPath $_.FullName) } |
        Sort-Object { $_.FullName.Length } -Descending |
        ForEach-Object {
            if (-not (Get-ChildItem -LiteralPath $_.FullName -Force -ErrorAction SilentlyContinue)) {
                Remove-Item -LiteralPath $_.FullName -Force -ErrorAction SilentlyContinue
                if (-not (Test-Path -LiteralPath $_.FullName)) { $removed++ }
            }
        }
    "empty folders removed under ${Root}: $removed"
}

function Get-CloudOnlyState {
    param([string]$Path)
    $all = Get-ChildItem -LiteralPath $Path -Recurse -Force -File -ErrorAction SilentlyContinue
    $offline = ($all | Where-Object { $_.Attributes -match 'Offline' }).Count
    [pscustomobject]@{ Total = $all.Count; CloudOnly = $offline; LocalOnly = ($all.Count - $offline) }
}

function Get-PathLocker {
    param([string]$Path)
    if (-not ('HandleScan' -as [type])) {
        Add-Type -TypeDefinition @'
using System; using System.Collections.Generic; using System.Runtime.InteropServices; using System.Threading;
public static class HandleScan {
  [DllImport("ntdll.dll")] static extern int NtQuerySystemInformation(int c, IntPtr b, int l, out int r);
  [DllImport("ntdll.dll")] static extern int NtQueryObject(IntPtr h, int c, IntPtr b, int l, out int r);
  [DllImport("kernel32.dll",SetLastError=true)] static extern IntPtr OpenProcess(int a, bool i, int pid);
  [DllImport("kernel32.dll",SetLastError=true)] static extern bool DuplicateHandle(IntPtr sp, IntPtr sh, IntPtr dp, out IntPtr dh, int a, bool i, int o);
  [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr h);
  [DllImport("kernel32.dll")] static extern IntPtr GetCurrentProcess();
  [StructLayout(LayoutKind.Sequential)] struct HE { public IntPtr Obj; public IntPtr Pid; public IntPtr Handle; public uint Access; public ushort CBTI; public ushort Type; public uint Attr; public uint Res; }
  static string QName(IntPtr dup){ string nm=null; var t=new Thread(()=>{ try{ int len=0x2000; IntPtr b=Marshal.AllocHGlobal(len); try{ int rl; if(NtQueryObject(dup,1,b,len,out rl)==0){ short sl=Marshal.ReadInt16(b); IntPtr sb=Marshal.ReadIntPtr(b,8); if(sb!=IntPtr.Zero&&sl>0) nm=Marshal.PtrToStringUni(sb,sl/2); } } finally{ Marshal.FreeHGlobal(b);} }catch{} }); t.IsBackground=true; t.Start(); if(!t.Join(120)) return null; return nm; }
  public static List<int> Who(string needle){
    var res=new List<int>(); int len=0x100000,rl; IntPtr buf=Marshal.AllocHGlobal(len);
    while(NtQuerySystemInformation(0x40,buf,len,out rl)==unchecked((int)0xC0000004)){ Marshal.FreeHGlobal(buf); len*=2; buf=Marshal.AllocHGlobal(len); }
    try{ long cnt=(long)Marshal.ReadIntPtr(buf); IntPtr cur=(IntPtr)((long)buf+16); int es=Marshal.SizeOf(typeof(HE));
      var ph=new Dictionary<int,IntPtr>(); IntPtr me=GetCurrentProcess();
      for(long i=0;i<cnt;i++){ var e=(HE)Marshal.PtrToStructure((IntPtr)((long)cur+i*es),typeof(HE));
        if(e.Access==0x0012019f) continue; int pid=(int)e.Pid; if(pid<=4) continue;
        IntPtr hp; if(!ph.TryGetValue(pid,out hp)){ hp=OpenProcess(0x40,false,pid); ph[pid]=hp; } if(hp==IntPtr.Zero) continue;
        IntPtr dup; if(DuplicateHandle(hp,e.Handle,me,out dup,0,false,0)){ string nm=QName(dup); CloseHandle(dup);
          if(nm!=null && nm.IndexOf(needle,StringComparison.OrdinalIgnoreCase)>=0 && !res.Contains(pid)) res.Add(pid); } }
      foreach(var kv in ph) if(kv.Value!=IntPtr.Zero) CloseHandle(kv.Value);
    } finally { Marshal.FreeHGlobal(buf); } return res;
  }
}
'@
    }
    $needle = $Path -replace '^[A-Za-z]:', ''
    [HandleScan]::Who($needle) | ForEach-Object { Get-Process -Id $_ -ErrorAction SilentlyContinue } | Where-Object { $_ } | Select-Object Id, ProcessName, Path
}
