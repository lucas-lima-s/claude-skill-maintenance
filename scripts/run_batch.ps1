if (-not (Get-Command -Name Invoke-PlannedAction -ErrorAction SilentlyContinue)) {
    . (Join-Path $PSScriptRoot 'executors.ps1')
}

$script:BatchScriptPath = Join-Path $PSScriptRoot 'run_batch.ps1'
$script:BatchSkillRoot = Split-Path -Parent $PSScriptRoot
$script:BatchMaxWorkers = 64
$script:BatchMaxChunk = 500
$script:BatchActions = @('delete', 'empty-dir-delete')
$script:BatchRecoveries = @('regenerable', 'recoverable', 'irrecoverable')
$script:BatchRemovedStatuses = @('removed', 'link removed')
$script:BatchRefusedStatuses = @('REFUSED', 'PROTECTED', 'NO-PLAN', 'refused', 'plan-refused', 'plan-build-failed')
$script:BatchSkippedStatuses = @('absent', 'already-done')
$script:BatchFinalStates = @('done', 'stopped', 'failed')
$script:BatchIdPattern = '^[^\x00-\x1f\x7f]{1,200}$'

function Get-BatchShardRunId {
    param([Parameter(Mandatory)][string]$RunId, [Parameter(Mandatory)][int]$ShardIndex)
    if ($RunId -notmatch $script:ExecutionLogNamePattern -or $RunId.EndsWith('.')) { throw 'batch refused: invalid-run-id' }
    if ($ShardIndex -lt 0 -or $ShardIndex -ge $script:BatchMaxWorkers) { throw 'batch refused: invalid-shard-index' }
    $shardRun = $RunId + '-w' + $ShardIndex
    if ($shardRun -notmatch $script:ExecutionLogNamePattern) { throw 'batch refused: run-id-too-long' }
    $shardRun
}

function Get-BatchLot {
    param([Parameter(Mandatory)][int]$ShardIndex, [Parameter(Mandatory)][int]$Chunk)
    'w{0}-c{1:d3}' -f $ShardIndex, $Chunk
}

function Assert-BatchLocation {
    param([Parameter(Mandatory)][string]$Path, [Parameter(Mandatory)][string]$Name)
    if ([string]::IsNullOrWhiteSpace($Path)) { throw "batch refused: ${Name}-missing" }
    $full = [System.IO.Path]::GetFullPath($Path).TrimEnd([char]'\', [char]'/')
    $skill = [System.IO.Path]::GetFullPath($script:BatchSkillRoot).TrimEnd([char]'\', [char]'/')
    $comparison = [System.StringComparison]::OrdinalIgnoreCase
    if ($full.Equals($skill, $comparison) -or $full.StartsWith($skill + '\', $comparison) -or $full.StartsWith($skill + '/', $comparison)) {
        throw "batch refused: ${Name}-inside-skill"
    }
    $full
}

function Get-BatchField {
    param($Row, [string]$Name)
    if ($null -eq $Row) { return $null }
    if ($Row -is [System.Collections.IDictionary]) {
        if ($Row.Contains($Name)) { return $Row[$Name] }
        return $null
    }
    $property = $Row.PSObject.Properties[$Name]
    if ($null -eq $property) { return $null }
    $property.Value
}

function Get-BatchItemBytes {
    param($Row)
    $raw = Get-BatchField -Row $Row -Name 'bytes'
    if ($null -eq $raw) { return [long]0 }
    $parsed = [long]0
    if (-not [long]::TryParse([string]$raw, [System.Globalization.NumberStyles]::Integer, [System.Globalization.CultureInfo]::InvariantCulture, [ref]$parsed)) { return [long]0 }
    if ($parsed -lt 0) { return [long]0 }
    $parsed
}

function Get-BatchRuleText {
    param($Row)
    $raw = Get-BatchField -Row $Row -Name 'rule'
    if ($null -eq $raw) { return '' }
    if ($raw -is [string]) { return $raw.Trim() }
    ((@($raw) | ForEach-Object { [string]$_ } | Where-Object { -not [string]::IsNullOrWhiteSpace($_) }) -join ' ').Trim()
}

function Get-BatchItemRefusal {
    [CmdletBinding()]
    param([Parameter(Mandatory)]$Row, [string]$IrrecoverableConfirmedBy = '')
    $id = Get-BatchField -Row $Row -Name 'id'
    if ($id -isnot [string] -or $id -notmatch $script:BatchIdPattern -or $id.Trim() -cne $id) { return 'id-invalid' }
    $path = Get-BatchField -Row $Row -Name 'path'
    if ($path -isnot [string] -or [string]::IsNullOrWhiteSpace($path)) { return 'path-missing' }
    $decision = [string](Get-BatchField -Row $Row -Name 'decision')
    if ($decision -cne 'approved') {
        if ([string]::IsNullOrWhiteSpace($decision)) { return 'not-approved:none' }
        return 'not-approved:' + $decision
    }
    if ([string]::IsNullOrWhiteSpace([string](Get-BatchField -Row $Row -Name 'decided_by'))) { return 'decided-by-missing' }
    $decided = Get-BatchField -Row $Row -Name 'decided_utc'
    if ($null -eq $decided -or [string]::IsNullOrWhiteSpace([string]$decided) -or $null -eq (ConvertTo-CanonicalUtc -Value $decided)) { return 'decided-utc-invalid' }
    $action = Get-BatchField -Row $Row -Name 'action'
    if ($null -ne $action -and [string]$action -cnotin $script:BatchActions) { return 'action-not-supported' }
    $evidence = Get-BatchField -Row $Row -Name 'evidence_state'
    if ($null -ne $evidence -and [string]$evidence -cne 'ok') { return 'evidence-not-ok' }
    $recovery = [string](Get-BatchField -Row $Row -Name 'recovery')
    if ($recovery -cnotin $script:BatchRecoveries) { return 'recovery-not-supported' }
    if ($recovery -ceq 'irrecoverable') {
        if (-not (Test-RuleToken -Rule (Get-BatchRuleText -Row $Row) -Token 'irrecoverable-accepted')) { return 'irrecoverable-not-accepted' }
        if ([string]::IsNullOrEmpty($IrrecoverableConfirmedBy)) { return 'irrecoverable-not-confirmed' }
        if ($null -ne (Get-ConfirmerProblem -Text $IrrecoverableConfirmedBy)) { return 'irrecoverable-confirmer-invalid' }
    }
    return $null
}

function Read-BatchItems {
    [CmdletBinding()]
    param([Parameter(Mandatory)][string]$Path)
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { throw 'batch refused: items-file-missing' }
    try { $document = Get-Content -LiteralPath $Path -Raw -Encoding UTF8 | ConvertFrom-Json }
    catch { throw 'batch refused: items-file-invalid' }
    $rows = $null
    if ($document -is [System.Array]) { $rows = @($document) }
    elseif ($null -ne $document -and $null -ne $document.PSObject.Properties['items']) { $rows = @($document.items) }
    if ($null -eq $rows) { throw 'batch refused: items-file-invalid' }
    $seen = New-Object 'System.Collections.Generic.HashSet[string]' -ArgumentList ([System.StringComparer]::OrdinalIgnoreCase)
    foreach ($row in $rows) {
        if ($null -eq $row -or $row -is [string] -or $row -is [System.ValueType]) { throw 'batch refused: items-file-invalid' }
        $id = Get-BatchField -Row $row -Name 'id'
        if ($id -is [string] -and $id.Length -gt 0 -and -not $seen.Add($id)) { throw "batch refused: duplicate-id:$id" }
    }
    , $rows
}

function Get-BatchFrozenProblem {
    param([Parameter(Mandatory)][string]$ItemsPath, [string]$Frozen)
    if ([string]$Frozen -notmatch '^[0-9A-Fa-f]{64}$') { return 'frozen-invalid' }
    $actual = Get-FileSha256 -Path $ItemsPath
    if (-not $actual.Equals($Frozen, [System.StringComparison]::OrdinalIgnoreCase)) { return 'frozen-mismatch' }
    return $null
}

function Get-BatchShards {
    [CmdletBinding()]
    param([AllowEmptyCollection()][object[]]$Items = @(), [Parameter(Mandatory)][int]$Workers)
    if ($Workers -lt 1 -or $Workers -gt $script:BatchMaxWorkers) { throw 'batch refused: invalid-workers' }
    $entries = New-Object 'System.Collections.Generic.List[object]'
    foreach ($item in @($Items)) {
        if ($null -eq $item) { continue }
        $entries.Add([pscustomobject]@{ Id = [string](Get-BatchField -Row $item -Name 'id'); Bytes = (Get-BatchItemBytes -Row $item); Row = $item })
    }
    $comparison = [System.Comparison[object]] {
        param($left, $right)
        if ($left.Bytes -ne $right.Bytes) { return $right.Bytes.CompareTo($left.Bytes) }
        [string]::CompareOrdinal($left.Id, $right.Id)
    }
    $entries.Sort($comparison)
    $buckets = @()
    for ($index = 0; $index -lt $Workers; $index++) {
        $buckets += , (New-Object 'System.Collections.Generic.List[object]')
    }
    $totals = New-Object 'long[]' $Workers
    for ($position = 0; $position -lt $entries.Count; $position++) {
        $target = $position % $Workers
        $buckets[$target].Add($entries[$position].Row)
        $totals[$target] += $entries[$position].Bytes
    }
    $shards = New-Object 'System.Collections.Generic.List[object]'
    for ($index = 0; $index -lt $Workers; $index++) {
        $shards.Add([pscustomobject]@{ Index = $index; Items = $buckets[$index].ToArray(); Bytes = $totals[$index] })
    }
    , $shards.ToArray()
}

function Get-BatchDoneIds {
    param([Parameter(Mandatory)][string]$WorkDir)
    $done = New-Object 'System.Collections.Generic.HashSet[string]' -ArgumentList ([System.StringComparer]::OrdinalIgnoreCase)
    if (-not [System.IO.Directory]::Exists($WorkDir)) { return , $done }
    foreach ($file in [System.IO.Directory]::GetFiles($WorkDir, 'done-w*.txt')) {
        foreach ($line in [System.IO.File]::ReadAllLines($file)) {
            $value = $line.Trim()
            if ($value.Length -gt 0) { [void]$done.Add($value) }
        }
    }
    , $done
}

function Write-BatchJson {
    param([Parameter(Mandatory)][string]$Path, [Parameter(Mandatory)]$Value)
    $json = ConvertTo-Json -InputObject $Value -Depth 6
    [System.IO.File]::WriteAllText($Path, $json, (New-Object System.Text.UTF8Encoding($false)))
}

function Add-BatchLine {
    param([Parameter(Mandatory)][string]$Path, [Parameter(Mandatory)][string]$Line)
    [System.IO.File]::AppendAllText($Path, $Line + "`n", (New-Object System.Text.UTF8Encoding($false)))
}

function Add-BatchResult {
    param([Parameter(Mandatory)][string]$Path, [Parameter(Mandatory)][string]$Id, [Parameter(Mandatory)][string]$Status, [string]$Reason = '', $Bytes = $null, [string]$Lot = '')
    $record = [ordered]@{ utc = (Format-PlanTimestamp -Value ([datetime]::UtcNow)); id = $Id; status = $Status; reason = $Reason; bytes = $Bytes; lot = $Lot }
    Add-BatchLine -Path $Path -Line (ConvertTo-Json -InputObject $record -Compress)
}

function Get-BatchStatusClass {
    param([string]$Status)
    if ($Status -cin $script:BatchRemovedStatuses) { return 'done' }
    if ($Status -cin $script:BatchRefusedStatuses) { return 'refused' }
    if ($Status -cin $script:BatchSkippedStatuses) { return 'skipped' }
    if ($Status -ceq 'not-attempted') { return 'not-attempted' }
    'failed'
}

function Find-BatchPlanErrorItem {
    param([string]$Message, [string[]]$Ids)
    if ([string]::IsNullOrWhiteSpace($Message)) { return $null }
    $cut = $Message.LastIndexOf(': ')
    if ($cut -lt 0) { return $null }
    $tail = $Message.Substring($cut + 2).Trim()
    if ($tail.StartsWith('item ', [System.StringComparison]::Ordinal)) { $tail = $tail.Substring(5) }
    foreach ($id in @($Ids)) {
        if ($id -ceq $tail) { return $id }
    }
    return $null
}

function ConvertTo-BatchPlanItem {
    param([Parameter(Mandatory)]$Row)
    $action = [string](Get-BatchField -Row $Row -Name 'action')
    if ([string]::IsNullOrEmpty($action)) { $action = 'delete' }
    $item = [ordered]@{
        id             = [string](Get-BatchField -Row $Row -Name 'id')
        path           = [string](Get-BatchField -Row $Row -Name 'path')
        action         = $action
        recovery       = [string](Get-BatchField -Row $Row -Name 'recovery')
        decision       = [string](Get-BatchField -Row $Row -Name 'decision')
        decided_by     = [string](Get-BatchField -Row $Row -Name 'decided_by')
        decided_utc    = (ConvertTo-CanonicalUtc -Value (Get-BatchField -Row $Row -Name 'decided_utc'))
        evidence_state = 'ok'
    }
    $backup = Get-BatchField -Row $Row -Name 'backup'
    if ($null -ne $backup -and -not [string]::IsNullOrEmpty([string]$backup)) { $item['backup'] = [string]$backup }
    $rule = Get-BatchRuleText -Row $Row
    if ($rule.Length -gt 0) { $item['rule'] = $rule }
    $catalogId = Get-BatchField -Row $Row -Name 'catalog_id'
    if ($null -ne $catalogId -and -not [string]::IsNullOrEmpty([string]$catalogId)) { $item['catalog_id'] = [string]$catalogId }
    $item
}

function New-BatchCounters {
    [ordered]@{ planned = 0; done = 0; refused = 0; skipped = 0; failed = 0; not_attempted = 0; already_done = 0 }
}

function Invoke-BatchWorker {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)][string]$ItemsPath,
        [Parameter(Mandatory)][string]$ShardPath,
        [Parameter(Mandatory)][string]$WorkDir,
        [Parameter(Mandatory)][string]$ColdRoot,
        [Parameter(Mandatory)][string]$Frozen,
        [Parameter(Mandatory)][string]$RunId,
        [Parameter(Mandatory)][int]$ShardIndex,
        [int]$ChunkSize = 500,
        [string]$IrrecoverableConfirmedBy = '',
        [string]$ConfigPath = '',
        [scriptblock]$Executor
    )
    if ($null -eq $Executor) { $Executor = { param($Call) Invoke-SafeDelete @Call } }
    $shardRun = Get-BatchShardRunId -RunId $RunId -ShardIndex $ShardIndex
    $work = Assert-BatchLocation -Path $WorkDir -Name 'work-dir'
    if (-not [System.IO.Directory]::Exists($work)) { throw 'batch refused: work-dir-missing' }
    $resultsPath = Join-Path $work ('results-w' + $ShardIndex + '.jsonl')
    $donePath = Join-Path $work ('done-w' + $ShardIndex + '.txt')
    $markerPath = Join-Path $work ('worker-w' + $ShardIndex + '.json')
    $plansDir = Join-Path $work 'plans'
    $counters = New-BatchCounters
    $state = 'failed'
    $errorText = ''
    $startedUtc = Format-PlanTimestamp -Value ([datetime]::UtcNow)
    Write-BatchJson -Path $markerPath -Value ([ordered]@{ shard_index = $ShardIndex; run_id = $shardRun; state = 'running'; pid = $PID; started_utc = $startedUtc })
    try {
        if ($ChunkSize -lt 1 -or $ChunkSize -gt $script:BatchMaxChunk) { throw 'batch refused: invalid-chunk-size' }
        $cold = Assert-BatchLocation -Path $ColdRoot -Name 'cold-root'
        if (-not [string]::IsNullOrWhiteSpace($ConfigPath)) {
            $script:MaintenanceConfigPath = $ConfigPath
            $null = Import-MaintenanceConfig -Path $ConfigPath
        }
        $frozenProblem = Get-BatchFrozenProblem -ItemsPath $ItemsPath -Frozen $Frozen
        if ($null -ne $frozenProblem) { throw "batch refused: $frozenProblem" }
        $frozenHash = $Frozen.ToLowerInvariant()
        $rows = Read-BatchItems -Path $ItemsPath
        $byId = New-Object 'System.Collections.Generic.Dictionary[string,object]' -ArgumentList ([System.StringComparer]::Ordinal)
        foreach ($row in $rows) {
            $id = Get-BatchField -Row $row -Name 'id'
            if ($id -is [string] -and $id.Length -gt 0) { $byId[$id] = $row }
        }
        $shard = Get-Content -LiteralPath $ShardPath -Raw -Encoding UTF8 | ConvertFrom-Json
        if ([string]$shard.run_id -cne $RunId -or [int]$shard.shard_index -ne $ShardIndex) { throw 'batch refused: shard-mismatch' }
        $ids = @($shard.ids | ForEach-Object { [string]$_ })
        $counters.planned = $ids.Count
        $done = Get-BatchDoneIds -WorkDir $work
        $hashes = Get-CurrentProvenanceHashes -ConfigPath (Get-ResolvedConfigPath) -CatalogPath (Get-ResolvedCatalogPath)
        $log = New-ExecutionLog -Root $cold -RunId $shardRun
        if (Test-BatchShouldStop -Log $log -Lot (Get-BatchLot -ShardIndex $ShardIndex -Chunk 0) -RunWide) { throw 'batch refused: shard-log-stopped' }
        [void][System.IO.Directory]::CreateDirectory($plansDir)
        $ready = New-Object 'System.Collections.Generic.List[object]'
        foreach ($id in $ids) {
            if ($done.Contains($id)) { $counters.already_done++; continue }
            if (-not $byId.ContainsKey($id)) {
                Add-BatchResult -Path $resultsPath -Id $id -Status 'refused' -Reason 'not-in-items'
                $counters.refused++
                continue
            }
            $row = $byId[$id]
            $refusal = Get-BatchItemRefusal -Row $row -IrrecoverableConfirmedBy $IrrecoverableConfirmedBy
            if ($null -ne $refusal) {
                Add-BatchResult -Path $resultsPath -Id $id -Status 'refused' -Reason $refusal
                $counters.refused++
                continue
            }
            if ((Get-PathState -Path ([string](Get-BatchField -Row $row -Name 'path'))) -eq 'absent') {
                Add-BatchResult -Path $resultsPath -Id $id -Status 'absent'
                $counters.skipped++
                continue
            }
            $ready.Add($row)
        }
        $stopped = $false
        $chunkNumber = 0
        for ($offset = 0; $offset -lt $ready.Count; $offset += $ChunkSize) {
            $chunkNumber++
            $chunk = @($ready.GetRange($offset, [Math]::Min($ChunkSize, $ready.Count - $offset)).ToArray())
            $lot = Get-BatchLot -ShardIndex $ShardIndex -Chunk $chunkNumber
            if ($stopped) {
                foreach ($row in $chunk) {
                    Add-BatchResult -Path $resultsPath -Id ([string](Get-BatchField -Row $row -Name 'id')) -Status 'not-attempted' -Reason 'batch-stopped' -Lot $lot
                    $counters.not_attempted++
                }
                continue
            }
            $planFile = Join-Path $plansDir ($shardRun + '-c' + ('{0:d3}' -f $chunkNumber) + '.json')
            $pending = New-Object 'System.Collections.Generic.List[object]'
            foreach ($row in $chunk) { $pending.Add($row) }
            $plan = $null
            while ($pending.Count -gt 0) {
                $items = New-Object 'System.Collections.Generic.List[object]'
                foreach ($row in $pending) { $items.Add((ConvertTo-BatchPlanItem -Row $row)) }
                try {
                    $plan = New-CleanupPlan -Path $planFile -Items $items.ToArray() -CodeSha256 $hashes.code -ConfigSha256 $hashes.config -CatalogSha256 $hashes.catalog -FrozenListSha256 $frozenHash -RequireFrozenList -Force
                    break
                }
                catch {
                    $message = [string]$_.Exception.Message
                    $pendingIds = [string[]]@($pending | ForEach-Object { [string](Get-BatchField -Row $_ -Name 'id') })
                    $bad = Find-BatchPlanErrorItem -Message $message -Ids $pendingIds
                    if ($null -eq $bad) {
                        foreach ($id in $pendingIds) {
                            Add-BatchResult -Path $resultsPath -Id $id -Status 'plan-build-failed' -Reason $message -Lot $lot
                            $counters.refused++
                        }
                        $pending.Clear()
                        $plan = $null
                        break
                    }
                    Add-BatchResult -Path $resultsPath -Id $bad -Status 'plan-refused' -Reason $message -Lot $lot
                    $counters.refused++
                    $kept = New-Object 'System.Collections.Generic.List[object]'
                    foreach ($row in $pending) { if ([string](Get-BatchField -Row $row -Name 'id') -cne $bad) { $kept.Add($row) } }
                    $pending = $kept
                    $plan = $null
                }
            }
            if ($null -eq $plan) { continue }
            $check = Test-CleanupPlan -Plan $planFile
            $token = [string]$check.ComputedSha256
            if (-not $check.Valid -or $token -cne [string]$plan.plan_sha256) {
                foreach ($planItem in @($plan.items)) {
                    Add-BatchResult -Path $resultsPath -Id ([string]$planItem.id) -Status 'plan-build-failed' -Reason 'plan-check-failed' -Lot $lot
                    $counters.refused++
                }
                continue
            }
            foreach ($planItem in @($plan.items)) {
                $itemId = [string]$planItem.id
                if ($stopped) {
                    Add-BatchResult -Path $resultsPath -Id $itemId -Status 'not-attempted' -Reason 'batch-stopped' -Bytes $planItem.bytes -Lot $lot
                    $counters.not_attempted++
                    continue
                }
                $call = @{
                    Path                    = [string]$planItem.path
                    Plan                    = $planFile
                    ItemId                  = $itemId
                    ExecutionLog            = $log
                    Lot                     = $lot
                    ExpectedPlanSha256      = $token
                    Stage5                  = $true
                    CurrentFrozenListSha256 = $frozenHash
                    RequireFrozenList       = $true
                }
                if ([string]$planItem.recovery -ceq 'irrecoverable') { $call['IrrecoverableConfirmedBy'] = $IrrecoverableConfirmedBy }
                $result = $null
                $failure = ''
                try {
                    $output = @(& $Executor $call)
                    if ($output.Count -gt 0) { $result = $output[$output.Count - 1] }
                }
                catch { $failure = [string]$_.Exception.Message }
                if ($null -eq $result) {
                    if ($failure.Length -eq 0) { $failure = 'no-result' }
                    Add-BatchResult -Path $resultsPath -Id $itemId -Status 'error' -Reason $failure -Bytes $planItem.bytes -Lot $lot
                    $counters.failed++
                    $stopped = $true
                    continue
                }
                $status = [string]$result.Status
                Add-BatchResult -Path $resultsPath -Id $itemId -Status $status -Reason ([string]$result.Reason) -Bytes $planItem.bytes -Lot $lot
                $class = Get-BatchStatusClass -Status $status
                if ($class -eq 'done') {
                    Add-BatchLine -Path $donePath -Line $itemId
                    $counters.done++
                }
                elseif ($class -eq 'refused') { $counters.refused++ }
                elseif ($class -eq 'skipped') { $counters.skipped++ }
                else { $counters.failed++ }
                $batchStopped = $null -ne $result.PSObject.Properties['BatchStopped'] -and $result.BatchStopped -eq $true
                if ($batchStopped -or $class -eq 'failed') { $stopped = $true }
            }
        }
        if ($stopped) { $state = 'stopped' } else { $state = 'done' }
    }
    catch {
        $state = 'failed'
        $errorText = [string]$_.Exception.Message
    }
    finally {
        $marker = [ordered]@{
            shard_index  = $ShardIndex
            run_id       = $shardRun
            state        = $state
            pid          = $PID
            started_utc  = $startedUtc
            finished_utc = (Format-PlanTimestamp -Value ([datetime]::UtcNow))
            error        = $errorText
            counters     = $counters
        }
        Write-BatchJson -Path $markerPath -Value $marker
    }
    [pscustomobject]@{ ShardIndex = $ShardIndex; RunId = $shardRun; State = $state; Error = $errorText; Counters = [pscustomobject]$counters }
}

function ConvertTo-BatchQuoted {
    param([string]$Value)
    "'" + $Value.Replace("'", "''") + "'"
}

function New-BatchWorkerCommand {
    param([Parameter(Mandatory)][hashtable]$Arguments)
    $parts = New-Object 'System.Collections.Generic.List[string]'
    $parts.Add('$ErrorActionPreference = ''Stop''')
    $parts.Add('. ' + (ConvertTo-BatchQuoted -Value $script:BatchScriptPath))
    $call = 'Invoke-BatchWorker'
    foreach ($key in @($Arguments.Keys | Sort-Object)) {
        $value = $Arguments[$key]
        if ($value -is [int]) { $call += ' -' + $key + ' ' + $value }
        else { $call += ' -' + $key + ' ' + (ConvertTo-BatchQuoted -Value ([string]$value)) }
    }
    $parts.Add('$outcome = ' + $call)
    $parts.Add('$outcome | ConvertTo-Json -Depth 4 -Compress')
    $parts.Add('if ($outcome.State -ne ''done'') { exit 1 }')
    $parts.Add('exit 0')
    $parts -join "`n"
}

function Invoke-ShardedBatch {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)][string]$ItemsPath,
        [Parameter(Mandatory)][string]$WorkDir,
        [Parameter(Mandatory)][string]$ColdRoot,
        [Parameter(Mandatory)][string]$Frozen,
        [Parameter(Mandatory)][string]$RunId,
        [int]$Workers = 4,
        [int]$ChunkSize = 500,
        [string]$IrrecoverableConfirmedBy = '',
        [string]$ConfigPath = '',
        [string]$Shell = 'pwsh',
        [scriptblock]$Launcher,
        [switch]$Wait
    )
    if ($Workers -lt 1 -or $Workers -gt $script:BatchMaxWorkers) { throw 'batch refused: invalid-workers' }
    if ($ChunkSize -lt 1 -or $ChunkSize -gt $script:BatchMaxChunk) { throw 'batch refused: invalid-chunk-size' }
    for ($index = 0; $index -lt $Workers; $index++) { $null = Get-BatchShardRunId -RunId $RunId -ShardIndex $index }
    $work = Assert-BatchLocation -Path $WorkDir -Name 'work-dir'
    $cold = Assert-BatchLocation -Path $ColdRoot -Name 'cold-root'
    if (-not [System.IO.Directory]::Exists($cold)) { throw 'batch refused: cold-root-missing' }
    $items = [System.IO.Path]::GetFullPath($ItemsPath)
    $frozenProblem = Get-BatchFrozenProblem -ItemsPath $items -Frozen $Frozen
    if ($null -ne $frozenProblem) { throw "batch refused: $frozenProblem" }
    if (-not [string]::IsNullOrWhiteSpace($IrrecoverableConfirmedBy) -and $null -ne (Get-ConfirmerProblem -Text $IrrecoverableConfirmedBy)) {
        throw 'batch refused: irrecoverable-confirmer-invalid'
    }
    $rows = Read-BatchItems -Path $items
    [void][System.IO.Directory]::CreateDirectory($work)
    $done = Get-BatchDoneIds -WorkDir $work
    $refused = New-Object 'System.Collections.Generic.List[object]'
    $eligible = New-Object 'System.Collections.Generic.List[object]'
    $alreadyDone = 0
    foreach ($row in $rows) {
        $refusal = Get-BatchItemRefusal -Row $row -IrrecoverableConfirmedBy $IrrecoverableConfirmedBy
        if ($null -ne $refusal) {
            $refused.Add([pscustomobject]@{ id = [string](Get-BatchField -Row $row -Name 'id'); reason = $refusal })
            continue
        }
        if ($done.Contains([string](Get-BatchField -Row $row -Name 'id'))) { $alreadyDone++; continue }
        $eligible.Add($row)
    }
    Write-BatchJson -Path (Join-Path $work 'refused.json') -Value @($refused.ToArray())
    $shards = Get-BatchShards -Items $eligible.ToArray() -Workers $Workers
    if ($null -eq $Launcher) {
        $Launcher = {
            param($Spec)
            $encoded = [System.Convert]::ToBase64String([System.Text.Encoding]::Unicode.GetBytes($Spec.Command))
            $arguments = @('-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-EncodedCommand', $encoded)
            Start-Process -FilePath $Spec.Shell -ArgumentList $arguments -RedirectStandardOutput $Spec.StdOut -RedirectStandardError $Spec.StdErr -WindowStyle Hidden -PassThru
        }
    }
    $launched = New-Object 'System.Collections.Generic.List[object]'
    foreach ($shard in $shards) {
        if (@($shard.Items).Count -eq 0) { continue }
        $index = [int]$shard.Index
        $shardRun = Get-BatchShardRunId -RunId $RunId -ShardIndex $index
        $shardPath = Join-Path $work ('shard-w' + $index + '.json')
        $ids = @($shard.Items | ForEach-Object { [string](Get-BatchField -Row $_ -Name 'id') })
        Write-BatchJson -Path $shardPath -Value ([ordered]@{ run_id = $RunId; shard_index = $index; shard_run_id = $shardRun; bytes = $shard.Bytes; ids = $ids })
        $arguments = @{
            ItemsPath  = $items
            ShardPath  = $shardPath
            WorkDir    = $work
            ColdRoot   = $cold
            Frozen     = $Frozen.ToLowerInvariant()
            RunId      = $RunId
            ShardIndex = $index
            ChunkSize  = $ChunkSize
        }
        if (-not [string]::IsNullOrEmpty($IrrecoverableConfirmedBy)) { $arguments['IrrecoverableConfirmedBy'] = $IrrecoverableConfirmedBy }
        if (-not [string]::IsNullOrWhiteSpace($ConfigPath)) { $arguments['ConfigPath'] = [System.IO.Path]::GetFullPath($ConfigPath) }
        $spec = [pscustomobject]@{
            Index      = $index
            ShardRunId = $shardRun
            ShardPath  = $shardPath
            Arguments  = $arguments
            Command    = (New-BatchWorkerCommand -Arguments $arguments)
            Shell      = $Shell
            StdOut     = (Join-Path $work ('worker-w' + $index + '.out'))
            StdErr     = (Join-Path $work ('worker-w' + $index + '.err'))
        }
        $process = & $Launcher $spec
        $processId = $null
        if ($null -ne $process -and $null -ne $process.PSObject.Properties['Id']) { $processId = $process.Id }
        $launched.Add([pscustomobject]@{ Index = $index; RunId = $shardRun; Planned = $ids.Count; Bytes = $shard.Bytes; Pid = $processId; ShardPath = $shardPath; Process = $process })
    }
    $workerRows = @($launched | ForEach-Object { [ordered]@{ index = $_.Index; run_id = $_.RunId; planned = $_.Planned; bytes = $_.Bytes; pid = $_.Pid } })
    Write-BatchJson -Path (Join-Path $work 'workers.json') -Value ([ordered]@{ run_id = $RunId; created_utc = (Format-PlanTimestamp -Value ([datetime]::UtcNow)); items_path = $items; workers = $workerRows })
    $outcomes = @()
    if ($Wait) {
        foreach ($entry in $launched) {
            if ($null -ne $entry.Process -and $entry.Process -is [System.Diagnostics.Process]) { $entry.Process.WaitForExit() }
        }
        foreach ($entry in $launched) {
            $markerPath = Join-Path $work ('worker-w' + $entry.Index + '.json')
            $marker = $null
            if (Test-Path -LiteralPath $markerPath -PathType Leaf) { $marker = Get-Content -LiteralPath $markerPath -Raw -Encoding UTF8 | ConvertFrom-Json }
            $outcomes += [pscustomobject]@{ Index = $entry.Index; RunId = $entry.RunId; Marker = $marker }
        }
    }
    [pscustomobject]@{
        RunId       = $RunId
        WorkDir     = $work
        ItemsPath   = $items
        Eligible    = $eligible.Count
        AlreadyDone = $alreadyDone
        Refused     = $refused.ToArray()
        Shards      = @($launched | ForEach-Object { [pscustomobject]@{ Index = $_.Index; RunId = $_.RunId; Planned = $_.Planned; Bytes = $_.Bytes; Pid = $_.Pid; ShardPath = $_.ShardPath } })
        Outcomes    = $outcomes
    }
}
