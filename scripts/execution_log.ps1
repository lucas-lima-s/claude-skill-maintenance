if (-not (Get-Command -Name Test-DenyPath -ErrorAction SilentlyContinue)) {
    . (Join-Path $PSScriptRoot 'denycore.ps1')
}
if (-not (Get-Command -Name ConvertTo-CanonicalJson -ErrorAction SilentlyContinue)) {
    . (Join-Path $PSScriptRoot 'plan.ps1')
}

$script:ExecutionLogSchema = 1
$script:ExecutionLogKind = 'execution-log'
$script:ExecutionLogFileName = 'execution-log.jsonl'
$script:ExecutionLogNamePattern = '^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$'
$script:ExecutionLogFinalStatuses = @('ok', 'skipped', 'failed', 'refused')
$script:ExecutionLogStopStatuses = @('failed', 'unknown')
$script:ExecutionLogReasonLimit = 240
$script:ExecutionLogClock = { [datetime]::UtcNow }

function Get-ExecutionLogTime {
    param([scriptblock]$Clock)
    if ($null -eq $Clock) { $Clock = $script:ExecutionLogClock }
    [datetime](& $Clock)
}

function Assert-ExecutionLogObject {
    param($Log)
    $valid = $null -ne $Log -and $Log -isnot [string] -and
        $null -ne $Log.PSObject.Properties['Kind'] -and [string]$Log.Kind -eq $script:ExecutionLogKind -and
        -not [string]::IsNullOrWhiteSpace([string]$Log.Path)
    if (-not $valid) { throw 'invalid execution log object' }
}

function Resolve-ExecutionLogProbe {
    param($Log)
    if ($Log -is [string]) { $plain = $Log }
    else {
        Assert-ExecutionLogObject -Log $Log
        $plain = [string]$Log.Path
    }
    $probe = ConvertTo-ProbePath -Path $plain
    if ($null -eq $probe) { throw 'invalid execution log path' }
    $probe
}

function New-ExecutionLog {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)][string]$Root,
        [Parameter(Mandatory)][string]$RunId
    )
    if ($RunId -notmatch $script:ExecutionLogNamePattern -or $RunId.EndsWith('.')) { throw 'execution log refused: invalid-run-id' }
    $rootVerdict = Test-DenyPath -Path $Root
    if ($rootVerdict.Denied) { throw "execution log refused: root-denied:$($rootVerdict.Reason)" }
    $rootPlain = $rootVerdict.Path
    $rootProbe = ConvertTo-ProbePath -Path $rootPlain
    if ($null -eq $rootProbe -or -not [System.IO.Directory]::Exists($rootProbe)) { throw 'execution log refused: root-missing' }
    $directoryPlain = $rootPlain.TrimEnd([char]'\') + '\maintenance\' + $RunId
    $directoryVerdict = Test-DenyPath -Path $directoryPlain
    if ($directoryVerdict.Denied) { throw "execution log refused: directory-denied:$($directoryVerdict.Reason)" }
    $logPlain = $directoryVerdict.Path + '\' + $script:ExecutionLogFileName
    $logVerdict = Test-DenyPath -Path $logPlain
    if ($logVerdict.Denied) { throw "execution log refused: log-denied:$($logVerdict.Reason)" }
    $directoryProbe = ConvertTo-ProbePath -Path $directoryVerdict.Path
    $logProbe = ConvertTo-ProbePath -Path $logVerdict.Path
    if ($null -eq $directoryProbe -or $null -eq $logProbe) { throw 'execution log refused: invalid-path' }
    [void][System.IO.Directory]::CreateDirectory($directoryProbe)
    $stream = New-Object System.IO.FileStream -ArgumentList $logProbe, ([System.IO.FileMode]::OpenOrCreate), ([System.IO.FileAccess]::Write), ([System.IO.FileShare]::Read)
    $stream.Dispose()
    [pscustomobject]@{
        Kind      = $script:ExecutionLogKind
        Schema    = $script:ExecutionLogSchema
        RunId     = $RunId
        Root      = $rootPlain
        Directory = $directoryVerdict.Path
        Path      = $logVerdict.Path
    }
}

function Test-ExecutionLogSecretShape {
    param([string]$Value)
    if ([string]::IsNullOrEmpty($Value)) { return $false }
    $core = Get-DenyCore
    if (-not $core.Valid) { return $true }
    foreach ($segment in ($Value -split '[\\/]')) {
        if ($segment.Length -eq 0) { continue }
        foreach ($pattern in $core.SecretNames) {
            if ($segment -like $pattern) { return $true }
        }
    }
    return $false
}

function Get-ExecutionLogPathFields {
    param([string]$Value, [string]$Name)
    $fields = [ordered]@{}
    if ([string]::IsNullOrEmpty($Value)) {
        $fields[$Name] = $null
        $fields[$Name + '_redacted'] = $false
        return $fields
    }
    if (Test-ExecutionLogSecretShape -Value $Value) {
        $segments = @($Value -split '[\\/]' | Where-Object { $_.Length -gt 0 })
        $fields[$Name] = $null
        $fields[$Name + '_redacted'] = $true
        $fields[$Name + '_segments'] = $segments.Count
        $fields[$Name + '_sha256_12'] = (Get-StringSha256 -Text $Value.ToLowerInvariant()).Substring(0, 12)
        return $fields
    }
    $fields[$Name] = $Value
    $fields[$Name + '_redacted'] = $false
    return $fields
}

function ConvertTo-ExecutionLogReason {
    param([string]$Reason, [string[]]$Literals = @())
    if ([string]::IsNullOrEmpty($Reason)) { return $null }
    $text = $Reason
    foreach ($literal in @($Literals)) {
        if ([string]::IsNullOrEmpty($literal)) { continue }
        $text = [regex]::Replace($text, [regex]::Escape($literal), '<path>', [System.Text.RegularExpressions.RegexOptions]::IgnoreCase)
    }
    $text = ($text -replace '[\x00-\x1f]+', ' ').Trim()
    if ($text.Length -gt $script:ExecutionLogReasonLimit) { $text = $text.Substring(0, $script:ExecutionLogReasonLimit) }
    if ($text.Length -eq 0) { return $null }
    $text
}

function New-ExecutionLogRecord {
    param(
        $Log, [string]$Lot, [string]$Action, [string]$Status, [string]$Path, $Bytes,
        [string]$Backup, [string]$Reason, [string]$PlanItemId, [datetime]$Now
    )
    $amount = $null
    if ($null -ne $Bytes -and -not ([string]::IsNullOrWhiteSpace([string]$Bytes))) {
        $amount = [long]$Bytes
        if ($amount -lt 0) { throw 'invalid bytes' }
    }
    $record = [ordered]@{
        schema       = $script:ExecutionLogSchema
        utc          = Format-PlanTimestamp -Value $Now
        run_id       = [string]$Log.RunId
        lot          = $Lot
        action       = $Action
        status       = $Status
        plan_item_id = $(if ([string]::IsNullOrEmpty($PlanItemId)) { $null } else { $PlanItemId })
        bytes        = $amount
    }
    $pathFields = Get-ExecutionLogPathFields -Value $Path -Name 'path'
    $backupFields = Get-ExecutionLogPathFields -Value $Backup -Name 'backup'
    foreach ($key in $pathFields.Keys) { $record[$key] = $pathFields[$key] }
    foreach ($key in $backupFields.Keys) { $record[$key] = $backupFields[$key] }
    $literals = @()
    if ($pathFields['path_redacted']) { $literals += $Path }
    if ($backupFields['backup_redacted']) { $literals += $Backup }
    $record['reason'] = ConvertTo-ExecutionLogReason -Reason $Reason -Literals $literals
    $record
}

function Test-ExecutionLogRecordShape {
    param($Parsed)
    $null -ne $Parsed -and $Parsed -isnot [string] -and
        $null -ne $Parsed.PSObject.Properties['lot'] -and $null -ne $Parsed.PSObject.Properties['status']
}

function Repair-ExecutionLogTail {
    param([Parameter(Mandatory)][string]$LogProbe)
    $stream = New-Object System.IO.FileStream -ArgumentList $LogProbe, ([System.IO.FileMode]::Open), ([System.IO.FileAccess]::ReadWrite), ([System.IO.FileShare]::Read)
    try {
        $length = $stream.Length
        if ($length -eq 0) { return 'clean' }
        $stream.Seek($length - 1, [System.IO.SeekOrigin]::Begin) | Out-Null
        if ($stream.ReadByte() -eq 10) { return 'clean' }
        $keep = [long]0
        $position = $length - 1
        while ($position -ge 0) {
            $stream.Seek($position, [System.IO.SeekOrigin]::Begin) | Out-Null
            if ($stream.ReadByte() -eq 10) { $keep = $position + 1; break }
            $position--
        }
        $tail = New-Object byte[] ($length - $keep)
        $stream.Seek($keep, [System.IO.SeekOrigin]::Begin) | Out-Null
        $read = 0
        while ($read -lt $tail.Length) {
            $count = $stream.Read($tail, $read, $tail.Length - $read)
            if ($count -le 0) { break }
            $read += $count
        }
        $complete = $false
        try {
            $parsed = (New-Object System.Text.UTF8Encoding($false)).GetString($tail) | ConvertFrom-Json
            $complete = Test-ExecutionLogRecordShape -Parsed $parsed
        }
        catch { $complete = $false }
        if ($complete) {
            $stream.Seek(0, [System.IO.SeekOrigin]::End) | Out-Null
            $stream.WriteByte(10)
            $stream.Flush($true)
            return 'completed'
        }
        $stream.SetLength($keep)
        $stream.Flush($true)
        return 'discarded'
    }
    finally { $stream.Dispose() }
}

function Add-ExecutionLogEntry {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)]$Log,
        [Parameter(Mandatory)][string]$Lot,
        [Parameter(Mandatory)][ValidateSet('delete', 'move', 'quarantine', 'branch-delete', 'docker-rm', 'registry-remove', 'task-remove', 'skip')][string]$Action,
        [string]$Path = '',
        $Bytes = $null,
        [string]$Backup = '',
        [Parameter(Mandatory)][ValidateSet('ok', 'skipped', 'failed', 'refused', 'unknown')][string]$Status,
        [string]$Reason = '',
        [string]$PlanItemId = '',
        [scriptblock]$Clock
    )
    Assert-ExecutionLogObject -Log $Log
    if ($Lot -notmatch $script:ExecutionLogNamePattern -or $Lot.EndsWith('.')) { throw 'invalid lot' }
    $probe = ConvertTo-ProbePath -Path ([string]$Log.Path)
    if ($null -eq $probe -or -not [System.IO.File]::Exists($probe)) { throw 'execution log missing' }
    $now = Get-ExecutionLogTime -Clock $Clock
    $record = New-ExecutionLogRecord -Log $Log -Lot $Lot -Action $Action.ToLowerInvariant() -Status $Status.ToLowerInvariant() -Path $Path -Bytes $Bytes -Backup $Backup -Reason $Reason -PlanItemId $PlanItemId -Now $now
    $text = (ConvertTo-CanonicalJson -Value $record) + "`n"
    if ((Repair-ExecutionLogTail -LogProbe $probe) -eq 'discarded') {
        $marker = New-ExecutionLogRecord -Log $Log -Lot $Lot -Action 'skip' -Status 'unknown' -Path '' -Bytes $null -Backup '' -Reason 'truncated-tail-discarded' -PlanItemId '' -Now $now
        $text = (ConvertTo-CanonicalJson -Value $marker) + "`n" + $text
    }
    $bytes = (New-Object System.Text.UTF8Encoding($false)).GetBytes($text)
    $stream = New-Object System.IO.FileStream -ArgumentList $probe, ([System.IO.FileMode]::Append), ([System.IO.FileAccess]::Write), ([System.IO.FileShare]::Read)
    try {
        $stream.Write($bytes, 0, $bytes.Length)
        $stream.Flush($true)
    }
    finally { $stream.Dispose() }
    [pscustomobject]$record
}

function Read-ExecutionLog {
    [CmdletBinding()]
    param([Parameter(Mandatory)]$Log)
    $probe = Resolve-ExecutionLogProbe -Log $Log
    if (-not [System.IO.File]::Exists($probe)) { throw 'execution log missing' }
    $stream = New-Object System.IO.FileStream -ArgumentList $probe, ([System.IO.FileMode]::Open), ([System.IO.FileAccess]::Read), ([System.IO.FileShare]::ReadWrite)
    try {
        $buffer = New-Object byte[] ([int]$stream.Length)
        $read = 0
        while ($read -lt $buffer.Length) {
            $count = $stream.Read($buffer, $read, $buffer.Length - $read)
            if ($count -le 0) { break }
            $read += $count
        }
    }
    finally { $stream.Dispose() }
    $text = (New-Object System.Text.UTF8Encoding($false)).GetString($buffer, 0, $read)
    $parts = $text.Split([char]10)
    $entries = New-Object 'System.Collections.Generic.List[object]'
    $corrupt = 0
    $truncatedTail = $false
    for ($index = 0; $index -lt $parts.Count; $index++) {
        $line = $parts[$index].TrimEnd([char]13)
        $isTail = ($index -eq $parts.Count - 1)
        if ($line.Trim().Length -eq 0) { continue }
        $parsed = $null
        try { $parsed = $line | ConvertFrom-Json } catch { $parsed = $null }
        if (Test-ExecutionLogRecordShape -Parsed $parsed) { $entries.Add($parsed); continue }
        if ($isTail) { $truncatedTail = $true } else { $corrupt++ }
    }
    [pscustomobject]@{ Entries = $entries.ToArray(); Corrupt = $corrupt; TruncatedTail = $truncatedTail }
}

function Test-BatchShouldStop {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)]$Log,
        [Parameter(Mandatory)][string]$Lot
    )
    $content = Read-ExecutionLog -Log $Log
    if ($content.Corrupt -gt 0 -or $content.TruncatedTail) { return $true }
    foreach ($entry in $content.Entries) {
        if ([string]$entry.lot -ne $Lot) { continue }
        if ([string]$entry.status -in $script:ExecutionLogStopStatuses) { return $true }
    }
    return $false
}

function Get-ExecutionLogSummary {
    [CmdletBinding()]
    param([Parameter(Mandatory)]$Log)
    $content = Read-ExecutionLog -Log $Log
    $totals = [pscustomobject]@{ ok = 0; skipped = 0; failed = 0; refused = 0; unknown = 0 }
    $lots = [ordered]@{}
    [long]$bytes = 0
    foreach ($entry in $content.Entries) {
        $name = [string]$entry.lot
        if (-not $lots.Contains($name)) {
            $lots[$name] = [pscustomobject]@{ Lot = $name; Total = 0; Bytes = [long]0; ok = 0; skipped = 0; failed = 0; refused = 0; unknown = 0; Stopped = $false }
        }
        $lot = $lots[$name]
        $status = [string]$entry.status
        $lot.Total++
        if ($null -ne $lot.PSObject.Properties[$status]) { $lot.$status++ }
        if ($null -ne $totals.PSObject.Properties[$status]) { $totals.$status++ }
        if ($status -in $script:ExecutionLogStopStatuses) { $lot.Stopped = $true }
        if ($status -eq 'ok' -and $null -ne $entry.bytes) {
            $lot.Bytes += [long]$entry.bytes
            $bytes += [long]$entry.bytes
        }
    }
    [pscustomobject]@{
        Total         = $content.Entries.Count
        Bytes         = $bytes
        ByStatus      = $totals
        Lots          = @($lots.Values)
        Corrupt       = $content.Corrupt
        TruncatedTail = $content.TruncatedTail
    }
}

function Test-ExecutionLogComplete {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)]$Log,
        [Parameter(Mandatory)]$Plan
    )
    if ($Plan -is [string]) {
        try { $Plan = Import-CleanupPlan -Path $Plan }
        catch { return [pscustomobject]@{ Complete = $false; Reason = 'plan-unreadable'; Missing = @(); NotFinal = @(); Failed = @(); Refused = @(); Unplanned = @(); Corrupt = 0; TruncatedTail = $false } }
    }
    $check = Test-CleanupPlan -Plan $Plan
    if (-not $check.Valid) {
        return [pscustomobject]@{ Complete = $false; Reason = ('plan-invalid:' + $check.Reason); Missing = @(); NotFinal = @(); Failed = @(); Refused = @(); Unplanned = @(); Corrupt = 0; TruncatedTail = $false }
    }
    $content = Read-ExecutionLog -Log $Log
    $last = @{}
    foreach ($entry in $content.Entries) {
        $id = [string]$entry.plan_item_id
        if ($id.Length -gt 0) { $last[$id] = $entry }
    }
    $planned = @{}
    $missing = New-Object 'System.Collections.Generic.List[string]'
    $notFinal = New-Object 'System.Collections.Generic.List[string]'
    $failed = New-Object 'System.Collections.Generic.List[string]'
    $refused = New-Object 'System.Collections.Generic.List[string]'
    foreach ($item in @(Get-PlanField -Source $Plan -Name 'items')) {
        $id = [string](Get-PlanField -Source $item -Name 'id')
        $planned[$id] = $true
        if (-not $last.ContainsKey($id)) { $missing.Add($id); continue }
        $status = [string]$last[$id].status
        if ($status -notin $script:ExecutionLogFinalStatuses) { $notFinal.Add($id); continue }
        if ($status -eq 'failed') { $failed.Add($id) }
        if ($status -eq 'refused') { $refused.Add($id) }
    }
    $unplanned = @($last.Keys | Where-Object { -not $planned.ContainsKey([string]$_) } | Sort-Object)
    $reason = $null
    if ($content.Corrupt -gt 0) { $reason = 'log-corrupt' }
    elseif ($missing.Count -gt 0 -or $notFinal.Count -gt 0) { $reason = 'incomplete' }
    [pscustomobject]@{
        Complete      = ($null -eq $reason)
        Reason        = $reason
        Missing       = $missing.ToArray()
        NotFinal      = $notFinal.ToArray()
        Failed        = $failed.ToArray()
        Refused       = $refused.ToArray()
        Unplanned     = $unplanned
        Corrupt       = $content.Corrupt
        TruncatedTail = $content.TruncatedTail
    }
}

function Get-ExecutionLogPlanItem {
    param($Plan, [string]$ItemId)
    if ($null -eq $Plan -or [string]::IsNullOrWhiteSpace($ItemId)) { return $null }
    try {
        if ($Plan -is [string]) { $Plan = Import-CleanupPlan -Path $Plan }
        return @(Get-PlanField -Source $Plan -Name 'items') | Where-Object { $_.id -eq $ItemId } | Select-Object -First 1
    }
    catch { return $null }
}

function Register-ExecutionOutcome {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)]$Result,
        [Parameter(Mandatory)]$Log,
        [Parameter(Mandatory)][string]$Lot,
        [Parameter(Mandatory)][string]$Action,
        [Parameter(Mandatory)][string]$Status,
        [string]$Path = '',
        $Bytes = $null,
        [string]$Backup = '',
        [string]$Reason = '',
        [string]$PlanItemId = ''
    )
    $logged = $false
    $logError = $null
    $stopped = $true
    try {
        Add-ExecutionLogEntry -Log $Log -Lot $Lot -Action $Action -Path $Path -Bytes $Bytes -Backup $Backup -Status $Status -Reason $Reason -PlanItemId $PlanItemId | Out-Null
        $logged = $true
        $stopped = Test-BatchShouldStop -Log $Log -Lot $Lot
    }
    catch { $logError = [string]$_.Exception.Message }
    $Result | Add-Member -NotePropertyName Logged -NotePropertyValue $logged -Force
    $Result | Add-Member -NotePropertyName LogError -NotePropertyValue $logError -Force
    $Result | Add-Member -NotePropertyName BatchStopped -NotePropertyValue $stopped -Force
    $Result
}
