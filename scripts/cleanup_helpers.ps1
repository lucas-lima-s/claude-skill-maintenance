. (Join-Path $PSScriptRoot 'denycore.ps1')
. (Join-Path $PSScriptRoot 'plan.ps1')
. (Join-Path $PSScriptRoot 'measure.ps1')
. (Join-Path $PSScriptRoot 'execution_log.ps1')
. (Join-Path $PSScriptRoot 'quarantine.ps1')

$script:BaselineProtectedPatterns = @(
    '[\\/]\.git($|[\\/])', '[\\/]node_modules($|[\\/])', '[\\/]\.venv($|[\\/])',
    '[\\/]site-packages($|[\\/])', '\.dist-info($|[\\/])'
)
$script:Config = $null
$script:ConfigState = $null
$script:ProtectedPatterns = $script:BaselineProtectedPatterns
$script:ProtectedPathPatterns = @()
$script:ProtectedLiterals = @()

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

function ConvertTo-ProtectedPathPattern {
    param([string]$Path)
    if ([string]::IsNullOrWhiteSpace($Path)) { return $null }
    $normalized = $Path.Trim().Replace('/', '\').TrimEnd('\')
    if ($normalized.Length -eq 0) { return $null }
    $escaped = [regex]::Escape($normalized).Replace('\*', '[^\\]*').Replace('\?', '[^\\]')
    return '(?i)^' + $escaped + '($|\\)'
}

function Import-MaintenanceConfig {
    param([string]$Path)
    if (-not $Path) {
        $root = Split-Path -Parent $PSScriptRoot
        $Path = Join-Path $root 'config/maintenance.json'
    }
    $script:ProtectedPathPatterns = @()
    $script:ProtectedLiterals = @()
    if (-not (Test-Path -LiteralPath $Path)) {
        $script:Config = $null
        $script:ConfigState = 'not configured'
        $script:ProtectedPatterns = $script:BaselineProtectedPatterns
        return $null
    }
    $cfg = Get-Content -LiteralPath $Path -Raw | ConvertFrom-Json
    $script:ConfigState = 'configured'
    $script:Config = $cfg

    $patterns = @() + $script:BaselineProtectedPatterns
    if ($cfg.protected_patterns) { $patterns += $cfg.protected_patterns }
    $script:ProtectedPatterns = $patterns

    $pathPatterns = @()
    $literals = @()
    foreach ($p in @($cfg.protected_paths)) {
        $pattern = ConvertTo-ProtectedPathPattern -Path ([string]$p)
        if ($null -eq $pattern) { continue }
        $pathPatterns += $pattern
        if (([string]$p) -notmatch '[*?]') {
            $converted = ConvertTo-DenyPath -Path ([System.Environment]::ExpandEnvironmentVariables([string]$p))
            if ($converted.Ok) { $literals += [string]$p }
        }
    }
    $script:ProtectedPathPatterns = $pathPatterns
    $script:ProtectedLiterals = $literals
    return $cfg
}

function Get-MaintenanceConfig {
    if ($null -eq $script:Config -and $script:ConfigState -ne 'not configured') { Import-MaintenanceConfig | Out-Null }
    return $script:Config
}

function Test-MaintenanceConfigured {
    return $null -ne (Get-MaintenanceConfig)
}

function Get-DeleteDenial {
    param([string]$Path, [bool]$IsLink = $false)
    if ([string]::IsNullOrWhiteSpace($Path)) { return 'empty-path' }
    foreach ($p in $script:ProtectedPatterns) { if ($Path -match $p) { return 'protected-pattern' } }
    $normalized = $Path.Replace('/', '\')
    foreach ($p in $script:ProtectedPathPatterns) { if ($normalized -match $p) { return 'protected-path' } }
    $verdict = Test-DenyPath -Path $Path -ExtraDeny $script:ProtectedLiterals
    if ($verdict.Denied -and -not ($IsLink -and $verdict.Reason -eq 'reparse-point')) { return [string]$verdict.Reason }
    return $null
}

function Test-ProtectedPath {
    param([string]$Path)
    return $null -ne (Get-DeleteDenial -Path $Path)
}

function Get-FreeGB { param([string]$Drive) [math]::Round((Get-Volume -DriveLetter $Drive).SizeRemaining / 1GB, 2) }

function New-DeleteResult {
    param([string]$Path, [string]$Status, [string]$Reason = '')
    [pscustomobject]@{ Path = $Path; Status = $Status; Reason = $Reason }
}

function Invoke-SafeDeleteCore {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)][string]$Path,
        $Plan = $null,
        [string]$ItemId = '',
        [switch]$Exempt
    )
    $planned = $null
    if ($null -ne $Plan) {
        if ([string]::IsNullOrWhiteSpace($ItemId)) { return New-DeleteResult -Path $Path -Status 'REFUSED' -Reason 'item-id-required' }
        try { $planned = Assert-PlanItemUnchanged -Plan $Plan -ItemId $ItemId -ExtraDeny $script:ProtectedLiterals }
        catch { return New-DeleteResult -Path $Path -Status 'REFUSED' -Reason ([string]$_.Exception.Message) }
        if ([string]$planned.action -ne 'delete') { return New-DeleteResult -Path $Path -Status 'REFUSED' -Reason 'plan-item-not-delete' }
    }
    elseif (-not $Exempt) {
        return New-DeleteResult -Path $Path -Status 'NO-PLAN' -Reason 'a plan item or -Exempt is required'
    }

    $state = Get-PathState -Path $Path
    if ($state -eq 'absent') { return New-DeleteResult -Path $Path -Status 'absent' }
    if ($state -ne 'present') { return New-DeleteResult -Path $Path -Status 'unknown' -Reason $state }
    $probe = ConvertTo-ProbePath -Path $Path
    $attributes = [System.IO.File]::GetAttributes($probe)
    $isLink = [bool]($attributes -band [System.IO.FileAttributes]::ReparsePoint)
    $isDirectory = [bool]($attributes -band [System.IO.FileAttributes]::Directory)
    $denial = Get-DeleteDenial -Path $Path -IsLink $isLink
    if ($null -ne $denial) { return New-DeleteResult -Path $Path -Status 'PROTECTED' -Reason $denial }
    if ($null -ne $planned) {
        $resolved = (Test-DenyPath -Path $Path -ExtraDeny $script:ProtectedLiterals).Path
        if (-not ([string]$planned.path).Equals($resolved, [System.StringComparison]::OrdinalIgnoreCase)) {
            return New-DeleteResult -Path $Path -Status 'REFUSED' -Reason 'plan-item-path-mismatch'
        }
    }

    if ($isLink) {
        try {
            if ($isDirectory) { [IO.Directory]::Delete($probe, $false) } else { [IO.File]::Delete($probe) }
        } catch { $null = $_ }
        $linkStatus = if ((Get-PathState -Path $Path) -eq 'absent') { 'link removed' } else { 'LEFT' }
        return New-DeleteResult -Path $Path -Status $linkStatus
    }
    Remove-Item -LiteralPath $Path -Recurse -Force -ErrorAction SilentlyContinue
    if ((Get-PathState -Path $Path) -ne 'absent') { try { [FsSafe]::DeleteTree($Path) } catch { $null = $_ } }
    $after = Get-PathState -Path $Path
    $status = if ($after -eq 'absent') { 'removed' } elseif ($after -eq 'present') { 'LEFT' } else { 'unknown' }
    New-DeleteResult -Path $Path -Status $status
}

function ConvertTo-DeleteLogStatus {
    param([string]$Status, [string]$Reason)
    switch -CaseSensitive ($Status) {
        'removed' { return [pscustomobject]@{ Status = 'ok'; Reason = $Reason } }
        'link removed' { return [pscustomobject]@{ Status = 'ok'; Reason = $Reason } }
        'absent' { return [pscustomobject]@{ Status = 'skipped'; Reason = 'absent' } }
        'LEFT' { return [pscustomobject]@{ Status = 'failed'; Reason = 'left-in-place' } }
        'unknown' { return [pscustomobject]@{ Status = 'unknown'; Reason = $Reason } }
        'PROTECTED' { return [pscustomobject]@{ Status = 'refused'; Reason = $Reason } }
        'REFUSED' { return [pscustomobject]@{ Status = 'refused'; Reason = $Reason } }
        'NO-PLAN' { return [pscustomobject]@{ Status = 'refused'; Reason = 'no-plan' } }
        default { return [pscustomobject]@{ Status = 'unknown'; Reason = ('unmapped-status:' + $Status) } }
    }
}

function Invoke-SafeDelete {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)][string]$Path,
        $Plan = $null,
        [string]$ItemId = '',
        [switch]$Exempt,
        $ExecutionLog = $null,
        [string]$Lot = 'unassigned'
    )
    if ($null -eq $ExecutionLog) {
        return Invoke-SafeDeleteCore -Path $Path -Plan $Plan -ItemId $ItemId -Exempt:$Exempt
    }
    if ($Lot -notmatch $script:ExecutionLogNamePattern -or $Lot.EndsWith('.')) {
        return New-DeleteResult -Path $Path -Status 'REFUSED' -Reason 'invalid-lot'
    }
    $planItem = Get-ExecutionLogPlanItem -Plan $Plan -ItemId $ItemId
    $bytes = $null
    $backup = ''
    if ($null -ne $planItem) {
        $bytes = Get-PlanField -Source $planItem -Name 'bytes'
        $backup = [string](Get-PlanField -Source $planItem -Name 'backup')
    }
    $stopped = $true
    try { $stopped = Test-BatchShouldStop -Log $ExecutionLog -Lot $Lot } catch { $stopped = $true }
    if ($stopped) {
        $result = New-DeleteResult -Path $Path -Status 'REFUSED' -Reason 'batch-stopped'
        return Register-ExecutionOutcome -Result $result -Log $ExecutionLog -Lot $Lot -Action 'delete' -Status 'refused' -Path $Path -Bytes $bytes -Backup $backup -Reason 'batch-stopped' -PlanItemId $ItemId
    }
    $result = Invoke-SafeDeleteCore -Path $Path -Plan $Plan -ItemId $ItemId -Exempt:$Exempt
    $mapped = ConvertTo-DeleteLogStatus -Status ([string]$result.Status) -Reason ([string]$result.Reason)
    Register-ExecutionOutcome -Result $result -Log $ExecutionLog -Lot $Lot -Action 'delete' -Status $mapped.Status -Path $Path -Bytes $bytes -Backup $backup -Reason $mapped.Reason -PlanItemId $ItemId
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
    $rootState = Get-PathState -Path $Root
    if ($rootState -eq 'absent') { return }
    if ($rootState -ne 'present') { return "empty folders under ${Root}: not checked ($rootState)" }
    $removed = 0
    $skipped = 0
    $enumerationErrors = @()
    $directories = @(Get-ChildItem -LiteralPath $Root -Recurse -Directory -Force -ErrorAction SilentlyContinue -ErrorVariable enumerationErrors)
    if ($enumerationErrors.Count -gt 0) { $skipped += $enumerationErrors.Count }
    $candidates = $directories |
        Where-Object { -not ($_.Attributes -match 'ReparsePoint') -and -not (Test-ProtectedPath $_.FullName) } |
        Sort-Object { $_.FullName.Length } -Descending
    foreach ($directory in $candidates) {
        $emptyState = Get-DirectoryEmptyState -Path $directory.FullName
        if ($emptyState -eq 'absent' -or $emptyState -eq 'nonempty') { continue }
        if ($emptyState -ne 'empty') { $skipped++; continue }
        try { [System.IO.Directory]::Delete((ConvertTo-ProbePath -Path $directory.FullName), $false) } catch { $skipped++; continue }
        if ((Get-PathState -Path $directory.FullName) -eq 'absent') { $removed++ }
    }
    $message = "empty folders removed under ${Root}: $removed"
    if ($skipped -gt 0) { $message += "; skipped as unreadable or unverifiable: $skipped" }
    $message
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
