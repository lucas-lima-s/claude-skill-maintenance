if (-not (Get-Command -Name Get-BatchStatusClass -ErrorAction SilentlyContinue)) {
    . (Join-Path $PSScriptRoot 'run_batch.ps1')
}

$script:MonitorFinalStates = @('done', 'stopped', 'failed')
$script:MonitorDefaultProbe = {
    param($ProcessId)
    if ($null -eq $ProcessId -or [string]::IsNullOrWhiteSpace([string]$ProcessId)) { return $null }
    $process = Get-Process -Id ([int]$ProcessId) -ErrorAction SilentlyContinue
    if ($null -eq $process) { return $null }
    [double]$process.TotalProcessorTime.TotalSeconds
}

function Read-BatchMonitorJson {
    param([Parameter(Mandatory)][string]$Path)
    if (-not [System.IO.File]::Exists($Path)) { return $null }
    try { Get-Content -LiteralPath $Path -Raw -Encoding UTF8 | ConvertFrom-Json }
    catch { $null }
}

function Read-BatchMonitorLines {
    param([Parameter(Mandatory)][string]$Path)
    $lines = New-Object 'System.Collections.Generic.List[string]'
    if (-not [System.IO.File]::Exists($Path)) { return , $lines }
    $stream = New-Object System.IO.FileStream -ArgumentList $Path, ([System.IO.FileMode]::Open), ([System.IO.FileAccess]::Read), ([System.IO.FileShare]::ReadWrite)
    try {
        $reader = New-Object System.IO.StreamReader -ArgumentList $stream, (New-Object System.Text.UTF8Encoding($false))
        try {
            while ($true) {
                $line = $reader.ReadLine()
                if ($null -eq $line) { break }
                if ($line.Trim().Length -gt 0) { $lines.Add($line) }
            }
        }
        finally { $reader.Dispose() }
    }
    finally { $stream.Dispose() }
    , $lines
}

function Get-BatchResultCounts {
    param([Parameter(Mandatory)][string]$Path)
    $counts = [ordered]@{ done = 0; refused = 0; skipped = 0; failed = 0; not_attempted = 0; unreadable = 0 }
    foreach ($line in (Read-BatchMonitorLines -Path $Path)) {
        $record = $null
        try { $record = $line | ConvertFrom-Json } catch { $record = $null }
        if ($null -eq $record -or $null -eq $record.PSObject.Properties['status']) { $counts.unreadable++; continue }
        $class = Get-BatchStatusClass -Status ([string]$record.status)
        if ($class -eq 'not-attempted') { $counts.not_attempted++ }
        else { $counts[$class]++ }
    }
    [pscustomobject]$counts
}

function Get-BatchShardStatus {
    [CmdletBinding()]
    param([Parameter(Mandatory)][string]$WorkDir, [scriptblock]$ProcessProbe)
    if ($null -eq $ProcessProbe) { $ProcessProbe = $script:MonitorDefaultProbe }
    $workers = Read-BatchMonitorJson -Path (Join-Path $WorkDir 'workers.json')
    $statuses = New-Object 'System.Collections.Generic.List[object]'
    if ($null -eq $workers) { return , $statuses.ToArray() }
    foreach ($worker in @($workers.workers)) {
        if ($null -eq $worker) { continue }
        $index = [int]$worker.index
        $counts = Get-BatchResultCounts -Path (Join-Path $WorkDir ('results-w' + $index + '.jsonl'))
        $marker = Read-BatchMonitorJson -Path (Join-Path $WorkDir ('worker-w' + $index + '.json'))
        $markerState = ''
        if ($null -ne $marker) { $markerState = [string]$marker.state }
        $processId = $worker.pid
        if ($null -ne $marker -and $null -ne $marker.PSObject.Properties['pid'] -and $null -ne $marker.pid) { $processId = $marker.pid }
        $cpu = $null
        if ($markerState -notin $script:MonitorFinalStates) {
            try { $cpu = & $ProcessProbe $processId } catch { $cpu = $null }
        }
        $state = 'running'
        if ($markerState -in $script:MonitorFinalStates) { $state = $markerState }
        elseif ($null -eq $cpu) { $state = 'dead' }
        $statuses.Add([pscustomobject]@{
                Index        = $index
                Planned      = [int]$worker.planned
                Done         = [int]$counts.done
                Refused      = [int]$counts.refused
                Skipped      = [int]$counts.skipped
                Failed       = [int]$counts.failed
                NotAttempted = [int]$counts.not_attempted
                State        = $state
                Cpu          = $cpu
            })
    }
    , $statuses.ToArray()
}

function Get-BatchFreeSpaceText {
    param([string[]]$Drives = @())
    $parts = New-Object 'System.Collections.Generic.List[string]'
    foreach ($drive in @($Drives)) {
        if ([string]::IsNullOrWhiteSpace($drive)) { continue }
        $letter = ([string]$drive).Trim().TrimEnd([char]'\', [char]'/', [char]':')
        try {
            $info = New-Object System.IO.DriveInfo -ArgumentList ($letter + ':\')
            $parts.Add(('{0}={1}GB' -f $letter, [Math]::Round($info.AvailableFreeSpace / 1GB, 1).ToString([System.Globalization.CultureInfo]::InvariantCulture)))
        }
        catch { $parts.Add($letter + '=?') }
    }
    $parts -join ' '
}

function Format-BatchMonitorLine {
    [CmdletBinding()]
    param(
        [AllowEmptyCollection()][object[]]$Statuses = @(),
        [Parameter(Mandatory)][hashtable]$Previous,
        [string]$FreeSpace = '',
        [datetime]$Now = [datetime]::Now
    )
    $tokens = New-Object 'System.Collections.Generic.List[string]'
    $stalled = New-Object 'System.Collections.Generic.List[int]'
    $alive = 0
    $ended = 0
    foreach ($status in @($Statuses)) {
        $label = [string]$status.State
        $cpuText = '-'
        if ($null -ne $status.Cpu) { $cpuText = [Math]::Round([double]$status.Cpu, 1).ToString([System.Globalization.CultureInfo]::InvariantCulture) }
        $signature = '{0}|{1}|{2}|{3}|{4}' -f $status.Done, $status.Refused, $status.Failed, $status.Skipped, $cpuText
        $key = [string]$status.Index
        if ($status.State -eq 'running') {
            $alive++
            if ($Previous.ContainsKey($key) -and [string]$Previous[$key] -ceq $signature) {
                $label = 'stalled'
                $stalled.Add([int]$status.Index)
            }
        }
        else { $ended++ }
        $Previous[$key] = $signature
        $tokens.Add(('w{0}[{1} {2}/{3} refused={4} failed={5} cpu={6}s]' -f $status.Index, $label.ToUpperInvariant(), $status.Done, $status.Planned, $status.Refused, $status.Failed, $cpuText))
    }
    $head = $Now.ToString('HH:mm:ss', [System.Globalization.CultureInfo]::InvariantCulture) + ' alive=' + $alive
    if ($FreeSpace.Length -gt 0) { $head += ' ' + $FreeSpace }
    [pscustomobject]@{
        Line     = $head + ' | ' + ($tokens -join ' ')
        AllEnded = (@($Statuses).Count -gt 0 -and $ended -eq @($Statuses).Count)
        Stalled  = $stalled.ToArray()
    }
}

function Invoke-BatchMonitor {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)][string]$WorkDir,
        [int]$IntervalSeconds = 120,
        [string[]]$Drives,
        [int]$MaxIterations = 0,
        [scriptblock]$ProcessProbe,
        [scriptblock]$Sleep
    )
    if ($IntervalSeconds -lt 1) { throw 'monitor refused: invalid-interval' }
    if (-not $PSBoundParameters.ContainsKey('Drives')) {
        $Drives = @()
        $config = Get-MaintenanceConfig
        if ($null -ne $config -and $null -ne $config.PSObject.Properties['drives']) { $Drives = @($config.drives | ForEach-Object { [string]$_ }) }
    }
    if ($null -eq $Sleep) { $Sleep = { param($Seconds) Start-Sleep -Seconds $Seconds } }
    $previous = @{}
    $iteration = 0
    while ($true) {
        $iteration++
        $statuses = Get-BatchShardStatus -WorkDir $WorkDir -ProcessProbe $ProcessProbe
        $view = Format-BatchMonitorLine -Statuses $statuses -Previous $previous -FreeSpace (Get-BatchFreeSpaceText -Drives $Drives)
        $view.Line
        if ($view.AllEnded) {
            'ALL WORKERS ENDED'
            break
        }
        if ($MaxIterations -gt 0 -and $iteration -ge $MaxIterations) { break }
        & $Sleep $IntervalSeconds
    }
}
