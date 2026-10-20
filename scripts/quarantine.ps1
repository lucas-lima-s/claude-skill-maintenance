if (-not (Get-Command -Name Get-MaintVolume -ErrorAction SilentlyContinue)) {
    . (Join-Path $PSScriptRoot 'measure.ps1')
}
if (-not (Get-Command -Name Test-CleanupPlan -ErrorAction SilentlyContinue)) {
    . (Join-Path $PSScriptRoot 'plan.ps1')
}
if (-not (Get-Command -Name Register-ExecutionOutcome -ErrorAction SilentlyContinue)) {
    . (Join-Path $PSScriptRoot 'execution_log.ps1')
}

$script:QuarantineClock = { [datetime]::UtcNow }
$script:QuarantineFaultHook = $null
$script:QuarantineAttributeProvider = { param($ProbePath) [int][System.IO.File]::GetAttributes($ProbePath) }
$script:QuarantineHashProvider = { param($ProbePath) [MaintNative]::Sha256($ProbePath) }
$script:QuarantineFreeSpaceProvider = {
    param($Path)
    $raw = [MaintNative]::FreeBytes($Path)
    if ($null -eq $raw) { return $null }
    [long]($raw.Split('|')[0])
}
$script:QuarantineIdPattern = '^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$'
$script:QuarantineCloudMask = 0x00400000 -bor 0x00040000 -bor 0x00001000 -bor 0x00080000 -bor 0x00100000
$script:QuarantineReparseFlag = 0x400
$script:QuarantineDirectoryFlag = 0x10
$script:QuarantineReadOnlyFlag = 0x1
$script:QuarantineRetentionClasses = @('one-time-work', 'operational')
$script:QuarantineViolationOrder = @(
    'cloud-placeholder', 'secret-shape-inside', 'reparse-inside', 'unsafe-name-inside',
    'hardlink-inside', 'unverifiable-inside'
)

function New-QuarantineResult {
    param(
        [string]$Status,
        [string]$Reason,
        [string]$Id,
        [string]$ReceiptPath,
        [string]$Destination,
        $Bytes = $null,
        [string]$InventorySha256,
        [bool]$OriginDeleted = $false,
        [bool]$Resumed = $false,
        [int]$LeftBehind = 0
    )
    [pscustomobject]@{
        Status          = $Status
        Reason          = $Reason
        Id              = $Id
        ReceiptPath     = $ReceiptPath
        Destination     = $Destination
        Bytes           = $Bytes
        InventorySha256 = $InventorySha256
        OriginDeleted   = $OriginDeleted
        Resumed         = $Resumed
        LeftBehind      = $LeftBehind
    }
}

function Invoke-QuarantineFault {
    param([string]$Point, [string]$ItemId)
    if ($null -ne $script:QuarantineFaultHook) { & $script:QuarantineFaultHook $Point $ItemId | Out-Null }
}

function Get-QuarantineClockValue {
    param([scriptblock]$Clock)
    if ($null -eq $Clock) { $Clock = $script:QuarantineClock }
    [datetime](& $Clock)
}

function Test-ProbeExists {
    param([string]$ProbePath)
    [System.IO.File]::Exists($ProbePath) -or [System.IO.Directory]::Exists($ProbePath)
}

function Get-EntryAttributes {
    param([string]$ProbePath)
    [int](& $script:QuarantineAttributeProvider $ProbePath)
}

function Join-ProbePath {
    param([string]$Parent, [string]$Child)
    $Parent.TrimEnd([char]'\') + '\' + $Child
}

function Get-LeafName {
    param([string]$Path)
    $trimmed = $Path.TrimEnd([char]'\')
    $trimmed.Substring($trimmed.LastIndexOf([char]'\') + 1)
}

function Test-UnsafeEntryName {
    param([string]$Name)
    if ($Name.EndsWith('.') -or $Name.EndsWith(' ')) { return $true }
    $stem = $Name.Split([char]'.')[0].Trim()
    return ($stem -match $script:ReservedDeviceNamePattern)
}

function Test-SecretEntryName {
    param([string]$Name, [string[]]$SecretNames)
    foreach ($pattern in $SecretNames) {
        if ($Name -like $pattern) { return $true }
    }
    return $false
}

function Get-QuarantineTree {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)][string]$ProbeRoot,
        [switch]$HashFiles,
        [switch]$CheckLinks
    )
    $core = Get-DenyCore
    $found = New-Object 'System.Collections.Generic.List[string]'
    $entries = New-Object 'System.Collections.Generic.List[object]'
    $result = [pscustomobject]@{
        Entries = @()
        Reason  = $null
        IsFile  = $false
        Bytes   = [long]0
        RootMtimeTicks = [long]0
    }
    if (-not $core.Valid) {
        $result.Reason = 'denycore-invalid'
        return $result
    }
    $rootAttributes = Get-EntryAttributes -ProbePath $ProbeRoot
    if ($rootAttributes -band $script:QuarantineCloudMask) {
        $result.Reason = 'cloud-placeholder'
        return $result
    }
    if ($rootAttributes -band $script:QuarantineReparseFlag) {
        $result.Reason = 'reparse-inside'
        return $result
    }
    if (-not ($rootAttributes -band $script:QuarantineDirectoryFlag)) {
        $file = New-Object System.IO.FileInfo $ProbeRoot
        $result.IsFile = $true
        $result.Bytes = [long]$file.Length
        $result.RootMtimeTicks = $file.LastWriteTimeUtc.Ticks
        $entries.Add([pscustomobject]@{
                Rel = ''; Full = $ProbeRoot; IsDir = $false; Size = [long]$file.Length
                MtimeTicks = $file.LastWriteTimeUtc.Ticks; Sha = $null
            })
    }
    else {
        $result.RootMtimeTicks = (New-Object System.IO.DirectoryInfo $ProbeRoot).LastWriteTimeUtc.Ticks
        $pending = New-Object 'System.Collections.Generic.Stack[object]'
        $pending.Push([pscustomobject]@{ Full = $ProbeRoot; Rel = '' })
        while ($pending.Count -gt 0) {
            $current = $pending.Pop()
            $directory = New-Object System.IO.DirectoryInfo $current.Full
            foreach ($info in $directory.EnumerateFileSystemInfos()) {
                $name = $info.Name
                $full = Join-ProbePath -Parent $current.Full -Child $name
                $rel = if ($current.Rel.Length -eq 0) { $name } else { $current.Rel + '\' + $name }
                if (Test-UnsafeEntryName -Name $name) { $found.Add('unsafe-name-inside'); continue }
                if (Test-SecretEntryName -Name $name -SecretNames $core.SecretNames) { $found.Add('secret-shape-inside'); continue }
                $attributes = Get-EntryAttributes -ProbePath $full
                if ($attributes -band $script:QuarantineCloudMask) { $found.Add('cloud-placeholder'); continue }
                if ($attributes -band $script:QuarantineReparseFlag) {
                    $tag = [MaintNative]::ReparseTag($full)
                    if ($tag -ge 0 -and (($tag -band 0xFFFF0FFF) -eq 0x9000001A)) { $found.Add('cloud-placeholder') }
                    else { $found.Add('reparse-inside') }
                    continue
                }
                if ($attributes -band $script:QuarantineDirectoryFlag) {
                    $entries.Add([pscustomobject]@{
                            Rel = $rel; Full = $full; IsDir = $true; Size = [long]0
                            MtimeTicks = $info.LastWriteTimeUtc.Ticks; Sha = $null
                        })
                    $pending.Push([pscustomobject]@{ Full = $full; Rel = $rel })
                }
                else {
                    $size = [long]$info.Length
                    $result.Bytes += $size
                    $entries.Add([pscustomobject]@{
                            Rel = $rel; Full = $full; IsDir = $false; Size = $size
                            MtimeTicks = $info.LastWriteTimeUtc.Ticks; Sha = $null
                        })
                }
            }
        }
    }
    if ($found.Count -eq 0 -and $CheckLinks) {
        foreach ($entry in $entries) {
            if ($entry.IsDir) { continue }
            $identity = [MaintNative]::Identity($entry.Full, $true)
            if ($null -eq $identity) { $found.Add('unverifiable-inside'); continue }
            if ([long]($identity.Split('|')[1]) -gt 1) { $found.Add('hardlink-inside') }
        }
    }
    foreach ($candidate in $script:QuarantineViolationOrder) {
        if ($candidate -in $found) { $result.Reason = $candidate; break }
    }
    if ($null -eq $result.Reason -and $HashFiles) {
        foreach ($entry in $entries) {
            if (-not $entry.IsDir) { $entry.Sha = [string](& $script:QuarantineHashProvider $entry.Full) }
        }
    }
    $result.Entries = $entries.ToArray()
    $result
}

function Get-InventoryDigest {
    param([Parameter(Mandatory)][object[]]$Entries)
    $lines = New-Object 'System.Collections.Generic.List[string]'
    foreach ($entry in $Entries) {
        if ($entry.IsDir) { $lines.Add('D|' + $entry.Rel) }
        else { $lines.Add('F|' + $entry.Rel + '|' + $entry.Size + '|' + $entry.Sha) }
    }
    $sorted = [string[]]$lines.ToArray()
    [System.Array]::Sort($sorted, [System.StringComparer]::Ordinal)
    Get-StringSha256 -Text ((@($sorted) -join "`n") + "`n")
}

function Get-InventorySignature {
    param([object[]]$Entries)
    $parts = foreach ($entry in @($Entries)) { '{0}|{1}|{2}|{3}' -f $entry.Rel, [int]$entry.IsDir, $entry.Size, $entry.MtimeTicks }
    $sorted = [string[]]@($parts)
    [System.Array]::Sort($sorted, [System.StringComparer]::Ordinal)
    $sorted -join "`n"
}

function Copy-QuarantineTree {
    param(
        [Parameter(Mandatory)]$Tree,
        [Parameter(Mandatory)][string]$SourceProbe,
        [Parameter(Mandatory)][string]$DestProbe,
        [string]$ItemId
    )
    if ($Tree.IsFile) {
        [System.IO.File]::Copy($SourceProbe, $DestProbe, $false)
        Invoke-QuarantineFault -Point 'after-copy-file' -ItemId $ItemId
        return
    }
    [void][System.IO.Directory]::CreateDirectory($DestProbe)
    $directories = @($Tree.Entries | Where-Object { $_.IsDir } | Sort-Object { $_.Rel.Length })
    foreach ($directory in $directories) {
        [void][System.IO.Directory]::CreateDirectory((Join-ProbePath -Parent $DestProbe -Child $directory.Rel))
    }
    foreach ($entry in @($Tree.Entries | Where-Object { -not $_.IsDir })) {
        [System.IO.File]::Copy($entry.Full, (Join-ProbePath -Parent $DestProbe -Child $entry.Rel), $false)
        Invoke-QuarantineFault -Point 'after-copy-file' -ItemId $ItemId
    }
    foreach ($directory in @($directories | Sort-Object { $_.Rel.Length } -Descending)) {
        [System.IO.Directory]::SetLastWriteTimeUtc((Join-ProbePath -Parent $DestProbe -Child $directory.Rel), (New-Object datetime -ArgumentList $directory.MtimeTicks, ([System.DateTimeKind]::Utc)))
    }
    [System.IO.Directory]::SetLastWriteTimeUtc($DestProbe, (New-Object datetime -ArgumentList $Tree.RootMtimeTicks, ([System.DateTimeKind]::Utc)))
}

function Remove-OwnedTree {
    param([Parameter(Mandatory)][string]$ContainerProbe)
    if (-not (Test-ProbeExists -ProbePath $ContainerProbe)) { return $true }
    $tree = Get-QuarantineTree -ProbeRoot $ContainerProbe
    if ($null -ne $tree.Reason) { return $false }
    foreach ($entry in @($tree.Entries | Where-Object { -not $_.IsDir })) {
        $attributes = [System.IO.File]::GetAttributes($entry.Full)
        if ($attributes -band [System.IO.FileAttributes]::ReadOnly) {
            [System.IO.File]::SetAttributes($entry.Full, ($attributes -band (-bnot [System.IO.FileAttributes]::ReadOnly)))
        }
        [System.IO.File]::Delete($entry.Full)
    }
    foreach ($entry in @($tree.Entries | Where-Object { $_.IsDir } | Sort-Object { $_.Rel.Length } -Descending)) {
        [System.IO.Directory]::Delete($entry.Full, $false)
    }
    if ($tree.IsFile) { return $true }
    [System.IO.Directory]::Delete($ContainerProbe, $false)
    return $true
}

function Get-OriginExpectedPath {
    param([string]$OriginPlain, [string]$Rel)
    if ([string]::IsNullOrEmpty($Rel)) { return $OriginPlain }
    $OriginPlain.TrimEnd([char]'\') + '\' + $Rel
}

function Remove-VerifiedOrigin {
    param(
        [Parameter(Mandatory)]$OriginTree,
        [Parameter(Mandatory)]$CopyTree,
        [Parameter(Mandatory)][string]$OriginProbe,
        [Parameter(Mandatory)][string]$OriginPlain,
        $Known = $null,
        [string]$ItemId
    )
    $copyMap = @{}
    foreach ($entry in $CopyTree.Entries) { $copyMap[$entry.Rel] = $entry }
    $verified = New-Object 'System.Collections.Generic.List[object]'
    foreach ($entry in $OriginTree.Entries) {
        $counterpart = $copyMap[$entry.Rel]
        if ($null -eq $counterpart -or $counterpart.IsDir -ne $entry.IsDir) { return [pscustomobject]@{ Ok = $false; Left = 0; Reason = 'origin-changed-after-copy' } }
        if ($entry.IsDir) { continue }
        if ($counterpart.Size -ne $entry.Size) { return [pscustomobject]@{ Ok = $false; Left = 0; Reason = 'origin-changed-after-copy' } }
        $known = $null
        if ($null -ne $Known) { $known = $Known[$entry.Rel] }
        if ($null -ne $known -and $known.Size -eq $entry.Size -and $known.MtimeTicks -eq $entry.MtimeTicks) {
            if ($known.Sha -ne $counterpart.Sha) { return [pscustomobject]@{ Ok = $false; Left = 0; Reason = 'origin-changed-after-copy' } }
        }
        else {
            $current = [string](& $script:QuarantineHashProvider $entry.Full)
            if ($current -ne $counterpart.Sha) { return [pscustomobject]@{ Ok = $false; Left = 0; Reason = 'origin-changed-after-copy' } }
        }
        $verified.Add($entry)
    }
    $left = 0
    foreach ($entry in $verified) {
        $file = New-Object System.IO.FileInfo $entry.Full
        if (-not $file.Exists -or $file.Length -ne $entry.Size -or $file.LastWriteTimeUtc.Ticks -ne $entry.MtimeTicks) {
            $left++
            continue
        }
        $removedFile = [FsSafe]::Delete($entry.Full, (Get-OriginExpectedPath -OriginPlain $OriginPlain -Rel $entry.Rel), $false)
        if (-not $removedFile.Deleted) { throw ('origin-delete-failed:' + [string]$removedFile.Abort) }
        Invoke-QuarantineFault -Point 'during-delete' -ItemId $ItemId
    }
    if (-not $OriginTree.IsFile) {
        $directories = @($OriginTree.Entries | Where-Object { $_.IsDir } | Sort-Object { $_.Rel.Length } -Descending)
        foreach ($directory in $directories) {
            $removedDirectory = [FsSafe]::Delete($directory.Full, (Get-OriginExpectedPath -OriginPlain $OriginPlain -Rel $directory.Rel), $true)
            if (-not $removedDirectory.Deleted) { $left++ }
        }
        $removedRoot = [FsSafe]::Delete($OriginProbe, $OriginPlain, $true)
        if (-not $removedRoot.Deleted) { $left++ }
    }
    [pscustomobject]@{ Ok = ($left -eq 0); Left = $left; Reason = $(if ($left -eq 0) { $null } else { 'origin-not-empty' }) }
}

function Write-QuarantineReceiptLine {
    param([Parameter(Mandatory)][string]$ReceiptProbe, [Parameter(Mandatory)]$Record)
    $bytes = (New-Object System.Text.UTF8Encoding($false)).GetBytes((ConvertTo-CanonicalJson -Value $Record) + "`n")
    $stream = New-Object System.IO.FileStream -ArgumentList $ReceiptProbe, ([System.IO.FileMode]::OpenOrCreate), ([System.IO.FileAccess]::ReadWrite), ([System.IO.FileShare]::Read)
    try {
        $length = $stream.Length
        if ($length -gt 0) {
            $stream.Seek($length - 1, [System.IO.SeekOrigin]::Begin) | Out-Null
            if ($stream.ReadByte() -ne 10) {
                $keep = [long]0
                $position = $length - 1
                while ($position -ge 0) {
                    $stream.Seek($position, [System.IO.SeekOrigin]::Begin) | Out-Null
                    if ($stream.ReadByte() -eq 10) { $keep = $position + 1; break }
                    $position--
                }
                $stream.SetLength($keep)
            }
        }
        $stream.Seek(0, [System.IO.SeekOrigin]::End) | Out-Null
        $stream.Write($bytes, 0, $bytes.Length)
        $stream.Flush($true)
    }
    finally { $stream.Dispose() }
}

function Read-QuarantineReceipt {
    param([Parameter(Mandatory)][string]$ReceiptProbe)
    $outcome = [pscustomobject]@{ Valid = $false; Reason = $null; Records = @(); First = $null; Last = $null }
    if (-not [System.IO.File]::Exists($ReceiptProbe)) {
        $outcome.Reason = 'receipt-missing'
        return $outcome
    }
    $lines = @([System.IO.File]::ReadAllLines($ReceiptProbe, (New-Object System.Text.UTF8Encoding($false))) | Where-Object { $_.Trim().Length -gt 0 })
    $records = New-Object 'System.Collections.Generic.List[object]'
    for ($index = 0; $index -lt $lines.Count; $index++) {
        try { $parsed = $lines[$index] | ConvertFrom-Json }
        catch {
            if ($index -eq $lines.Count - 1 -and $index -gt 0) { continue }
            $outcome.Reason = 'receipt-corrupt'
            return $outcome
        }
        if ($null -eq $parsed -or [string]::IsNullOrEmpty([string]$parsed.event)) {
            $outcome.Reason = 'receipt-corrupt'
            return $outcome
        }
        $records.Add($parsed)
    }
    if ($records.Count -eq 0 -or $records[0].event -ne 'quarantined') {
        $outcome.Reason = 'receipt-corrupt'
        return $outcome
    }
    $outcome.Valid = $true
    $outcome.Records = $records.ToArray()
    $outcome.First = $records[0]
    $outcome.Last = $records[$records.Count - 1]
    $outcome
}

function Test-QuarantineRoot {
    param([Parameter(Mandatory)][string]$Root)
    $normalized = ConvertTo-DenyPath -Path $Root
    if (-not $normalized.Ok) { return [pscustomobject]@{ Reason = 'quarantine-root-invalid'; Path = $null } }
    if ($normalized.IsRoot) { return [pscustomobject]@{ Reason = 'quarantine-root-is-drive-root'; Path = $normalized.Path } }
    $resolvedPath = Resolve-DenyLongPath -Path $normalized.Path
    $current = $normalized.Base
    foreach ($segment in $normalized.Segments) {
        $current = $current + '\' + $segment
        $probe = ConvertTo-ProbePath -Path $current
        if ($null -eq $probe) { return [pscustomobject]@{ Reason = 'quarantine-root-invalid'; Path = $normalized.Path } }
        try { $attributes = Get-EntryAttributes -ProbePath $probe }
        catch [System.IO.FileNotFoundException] { return [pscustomobject]@{ Reason = 'quarantine-root-missing'; Path = $normalized.Path } }
        catch [System.IO.DirectoryNotFoundException] { return [pscustomobject]@{ Reason = 'quarantine-root-missing'; Path = $normalized.Path } }
        catch { return [pscustomobject]@{ Reason = 'quarantine-root-unverifiable'; Path = $normalized.Path } }
        if ($attributes -band $script:QuarantineReparseFlag) { return [pscustomobject]@{ Reason = 'quarantine-root-reparse'; Path = $normalized.Path } }
        if (-not ($attributes -band $script:QuarantineDirectoryFlag)) { return [pscustomobject]@{ Reason = 'quarantine-root-not-directory'; Path = $normalized.Path } }
    }
    foreach ($child in @('items', 'receipts')) {
        $probe = ConvertTo-ProbePath -Path ($resolvedPath.TrimEnd([char]'\') + '\' + $child)
        $attributes = $null
        try { $attributes = Get-EntryAttributes -ProbePath $probe }
        catch [System.IO.FileNotFoundException] { continue }
        catch [System.IO.DirectoryNotFoundException] { continue }
        catch { return [pscustomobject]@{ Reason = 'quarantine-root-unverifiable'; Path = $normalized.Path } }
        if ($attributes -band $script:QuarantineReparseFlag) { return [pscustomobject]@{ Reason = 'quarantine-root-reparse'; Path = $normalized.Path } }
        if (-not ($attributes -band $script:QuarantineDirectoryFlag)) { return [pscustomobject]@{ Reason = 'quarantine-root-not-directory'; Path = $normalized.Path } }
    }
    [pscustomobject]@{ Reason = $null; Path = $resolvedPath }
}

function Test-SameVolumeDefault {
    param([string]$First, [string]$Second)
    $firstProbe = ConvertTo-ProbePath -Path $First
    $secondProbe = ConvertTo-ProbePath -Path $Second
    if ($null -eq $firstProbe -or $null -eq $secondProbe) { return $null }
    $a = Get-MaintVolume -ProbePath $firstProbe
    $b = Get-MaintVolume -ProbePath $secondProbe
    if ($null -eq $a -or $null -eq $b) { return $null }
    return ($a.Id -eq $b.Id)
}

function Get-QuarantineLayout {
    param([string]$RootPath, [string]$PlanSha256, [string]$Id, [string]$Leaf)
    $prefix = $PlanSha256.Substring(0, 12)
    $name = $prefix + '_' + $Id
    $base = $RootPath.TrimEnd([char]'\')
    [pscustomobject]@{
        Name          = $name
        ReceiptPlain  = $base + '\receipts\' + $name + '.jsonl'
        ContainerPlain = $base + '\items\' + $name
        PartialPlain  = $base + '\items\' + $name + '.partial'
        PayloadPlain  = $base + '\items\' + $name + '\' + $Leaf
        PartialPayloadPlain = $base + '\items\' + $name + '.partial\' + $Leaf
    }
}

function Move-ToQuarantineCore {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)][string]$Path,
        [Parameter(Mandatory)][string]$QuarantineRoot,
        [Parameter(Mandatory)]$PlanItem,
        [Parameter(Mandatory)]$Plan,
        [scriptblock]$IsSameVolume,
        [scriptblock]$Clock,
        [string]$RetentionClass = 'one-time-work',
        [ValidateRange(0, 36500)][int]$RetentionDays = 0,
        [string[]]$ExtraDeny = @(),
        $CurrentHashes = $null,
        [string[]]$SyncRoots,
        [string]$CurrentFrozenListSha256,
        [switch]$RequireFrozenList,
        [string]$ExpectedPlanSha256,
        [switch]$Stage5,
        [string]$CatalogPath = '',
        [string]$ConfigPath = '',
        $Intent = $null
    )
    $id = [string](Get-PlanField -Source $PlanItem -Name 'id')
    $refuse = { param($Reason, $Extra) New-QuarantineResult -Status 'refused' -Reason $Reason -Id $id }
    if ($id -notmatch $script:QuarantineIdPattern -or $id.EndsWith('.')) { return & $refuse 'invalid-id' }
    if ($RetentionClass -notin $script:QuarantineRetentionClasses) { return & $refuse 'invalid-retention-class' }
    if ($RetentionClass -eq 'operational' -and $RetentionDays -lt 1) { return & $refuse 'retention-days-required' }

    if ($Plan -is [string]) {
        try { $Plan = Import-CleanupPlan -Path $Plan } catch { return & $refuse 'plan-unreadable' }
    }
    $validatedPlan = Get-ValidatedPlan -Plan $Plan
    if (-not $validatedPlan.Check.Valid) { return & $refuse ('plan-invalid:' + $validatedPlan.Check.Reason) }
    $gate = Get-PlanGateRefusal -Validated $validatedPlan -ExpectedPlanSha256 $ExpectedPlanSha256 -Stage5 ([bool]$Stage5)
    if ($null -ne $gate) { return & $refuse $gate }
    $planSha = ([string](Get-PlanField -Source $Plan -Name 'plan_sha256')).ToLowerInvariant()
    if (-not (Get-Command -Name Get-QuarantineGuardRefusal -ErrorAction SilentlyContinue)) { return & $refuse 'guards-unavailable' }
    if ($null -eq $CurrentHashes) {
        if (-not (Get-Command -Name Get-ProvenanceHashesForExecution -ErrorAction SilentlyContinue)) { return & $refuse 'provenance-unavailable' }
        $CurrentHashes = Get-ProvenanceHashesForExecution -ConfigPath $ConfigPath -CatalogPath $CatalogPath
        if ($null -eq $CurrentHashes) { return & $refuse 'provenance-unavailable' }
    }
    $planned = @(Get-PlanField -Source $Plan -Name 'items') | Where-Object { $_.id -eq $id } | Select-Object -First 1
    if ($null -eq $planned) { return & $refuse 'item-not-in-plan' }
    foreach ($field in @('path', 'action', 'recovery')) {
        if ([string](Get-PlanField -Source $PlanItem -Name $field) -ne [string](Get-PlanField -Source $planned -Name $field)) {
            return & $refuse 'plan-item-mismatch'
        }
    }
    if ($planned.action -ne 'move' -or $planned.recovery -ne 'quarantine') { return & $refuse 'plan-item-not-quarantine-move' }

    $rootState = Test-QuarantineRoot -Root $QuarantineRoot
    if ($null -ne $rootState.Reason) { return & $refuse $rootState.Reason }
    $rootPath = $rootState.Path
    $approved = ConvertTo-DenyPath -Path ([string]$planned.destination)
    if (-not $approved.Ok -or -not $approved.Path.TrimEnd([char]'\').Equals($rootPath.TrimEnd([char]'\'), [System.StringComparison]::OrdinalIgnoreCase)) {
        return & $refuse 'destination-not-approved'
    }

    $originCanonical = Get-CanonicalPath -Path $Path
    $originSubject = $Path
    if ($originCanonical.Ok) { $originSubject = $originCanonical.Path }
    $originNormalized = ConvertTo-DenyPath -Path $originSubject
    if ($originNormalized.Ok) {
        $originResolved = Resolve-DenyLongPath -Path $originNormalized.Path
        if (Test-PathBoundaryPrefix -Path $originResolved -Prefix $rootPath) { return & $refuse 'origin-inside-quarantine' }
        if (Test-PathBoundaryPrefix -Path $rootPath -Prefix $originResolved) { return & $refuse 'destination-inside-origin' }
    }
    $originVerdict = Test-DenyPath -Path $originSubject -ExtraDeny (@($ExtraDeny) + @($rootPath))
    if ($originVerdict.Denied) { return & $refuse ('denied:' + $originVerdict.Reason) }
    $originPath = $originVerdict.Path
    $pathComparison = [System.StringComparison]::OrdinalIgnoreCase
    if ($originCanonical.Ok) { $originPath = $originCanonical.Path; $pathComparison = [System.StringComparison]::Ordinal }
    if (-not $originPath.Equals(([string]$planned.path), $pathComparison)) { return & $refuse 'path-differs-from-plan' }
    $leaf = Get-LeafName -Path $originPath
    $layout = Get-QuarantineLayout -RootPath $rootPath -PlanSha256 $planSha -Id $id -Leaf $leaf
    $destVerdict = Test-DenyPath -Path $layout.PayloadPlain
    if ($destVerdict.Denied) { return & $refuse ('destination-denied:' + $destVerdict.Reason) }

    $same = $null
    if ($null -ne $IsSameVolume) { $same = & $IsSameVolume $originPath $rootPath }
    else { $same = Test-SameVolumeDefault -First $originPath -Second $rootPath }
    if ($null -eq $same) { return & $refuse 'volume-unknown' }
    if ($same) { return & $refuse 'same-volume' }

    $originProbe = ConvertTo-ProbePath -Path $originPath
    if ($null -ne $originProbe -and (Test-ProbeExists -ProbePath $originProbe)) {
        $guard = Get-QuarantineGuardRefusal -Resolved $originPath -Planned $planned -CatalogPath $CatalogPath
        if ($null -ne $guard) { return & $refuse $guard }
    }
    $receiptProbe = ConvertTo-ProbePath -Path $layout.ReceiptPlain
    $containerProbe = ConvertTo-ProbePath -Path $layout.ContainerPlain
    $partialProbe = ConvertTo-ProbePath -Path $layout.PartialPlain
    $payloadProbe = ConvertTo-ProbePath -Path $layout.PayloadPlain
    $partialPayloadProbe = ConvertTo-ProbePath -Path $layout.PartialPayloadPlain
    if ($null -eq $originProbe -or $null -eq $receiptProbe -or $null -eq $containerProbe -or $null -eq $payloadProbe) {
        return & $refuse 'invalid-path'
    }
    $partialCreated = $false
    $phase = 'start'
    try {
        if ([System.IO.File]::Exists($receiptProbe)) {
            $phase = 'resume'
            $receipt = Read-QuarantineReceipt -ReceiptProbe $receiptProbe
            if (-not $receipt.Valid) { return & $refuse $receipt.Reason }
            $first = $receipt.First
            if ([string]$first.origin -ne $originPath -or [string]$first.plan_sha256 -ne $planSha -or [string]$first.id -ne $id) {
                return & $refuse 'receipt-conflict'
            }
            if ($receipt.Last.event -ne 'quarantined') { return & $refuse ('receipt-already-closed:' + $receipt.Last.event) }
            $originState = Get-PathState -Path $originPath
            if ($originState -eq 'absent') {
                return New-QuarantineResult -Status 'already-quarantined' -Id $id -ReceiptPath $layout.ReceiptPlain -Destination $layout.PayloadPlain -Bytes ([long]$first.bytes) -InventorySha256 ([string]$first.inventory_sha256) -OriginDeleted $true
            }
            if ($originState -ne 'present') { return & $refuse ('origin-state-' + $originState) }
            if (-not (Test-ProbeExists -ProbePath $payloadProbe)) { return & $refuse 'receipt-without-copy' }
            $copyTree = Get-QuarantineTree -ProbeRoot $payloadProbe -HashFiles
            if ($null -ne $copyTree.Reason) { return & $refuse ('receipt-copy-invalid:' + $copyTree.Reason) }
            if ((Get-InventoryDigest -Entries $copyTree.Entries) -ne [string]$first.inventory_sha256) { return & $refuse 'receipt-copy-mismatch' }
            $originTree = Get-QuarantineTree -ProbeRoot $originProbe
            if ($null -ne $originTree.Reason) { return & $refuse ('origin-changed-after-copy:' + $originTree.Reason) }
            if ($null -ne $Intent) {
                try { Write-ExecutionIntent -Intent $Intent }
                catch { return & $refuse 'intent-not-logged' }
            }
            $phase = 'delete'
            $removal = Remove-VerifiedOrigin -OriginTree $originTree -CopyTree $copyTree -OriginProbe $originProbe -OriginPlain $originPath -ItemId $id
            if ($null -ne $removal.Reason -and $removal.Reason -eq 'origin-changed-after-copy') { return & $refuse $removal.Reason }
            $status = if ($removal.Ok) { 'quarantined' } else { 'partial' }
            return New-QuarantineResult -Status $status -Reason $removal.Reason -Id $id -ReceiptPath $layout.ReceiptPlain -Destination $layout.PayloadPlain -Bytes ([long]$first.bytes) -InventorySha256 ([string]$first.inventory_sha256) -OriginDeleted $removal.Ok -Resumed $true -LeftBehind $removal.Left
        }

        $phase = 'freshness'
        $verify = @{
            Plan              = $Plan
            ItemId            = $id
            ExtraDeny         = @($ExtraDeny)
            CurrentHashes     = $CurrentHashes
            RequireFrozenList = ([bool]$RequireFrozenList -or [bool]$Stage5)
            Stage5            = $Stage5
        }
        if ($PSBoundParameters.ContainsKey('ExpectedPlanSha256')) { $verify.ExpectedPlanSha256 = $ExpectedPlanSha256 }
        if ($PSBoundParameters.ContainsKey('SyncRoots')) { $verify.SyncRoots = $SyncRoots }
        if ($PSBoundParameters.ContainsKey('CurrentFrozenListSha256')) { $verify.CurrentFrozenListSha256 = $CurrentFrozenListSha256 }
        $verdict = Test-PlanItemExecutable @verify
        if (-not $verdict.Ok) { return & $refuse ('plan-item-refused:' + $verdict.Reason) }

        $phase = 'scan'
        $originTree = Get-QuarantineTree -ProbeRoot $originProbe -CheckLinks
        if ($null -ne $originTree.Reason) { return & $refuse $originTree.Reason }
        $free = & $script:QuarantineFreeSpaceProvider $rootPath
        if ($null -eq $free) { return & $refuse 'free-space-unknown' }
        if ([long]$free -lt $originTree.Bytes) { return & $refuse 'insufficient-space' }

        if ($null -ne $Intent) {
            try { Write-ExecutionIntent -Intent $Intent }
            catch { return & $refuse 'intent-not-logged' }
        }
        $phase = 'prepare'
        foreach ($child in @('items', 'receipts')) {
            [void][System.IO.Directory]::CreateDirectory((ConvertTo-ProbePath -Path ($rootPath.TrimEnd([char]'\') + '\' + $child)))
        }
        if (Test-ProbeExists -ProbePath $partialProbe) {
            if (-not (Remove-OwnedTree -ContainerProbe $partialProbe)) { return & $refuse 'stale-partial-not-removable' }
        }
        if (Test-ProbeExists -ProbePath $containerProbe) {
            if (-not (Remove-OwnedTree -ContainerProbe $containerProbe)) { return & $refuse 'stale-copy-not-removable' }
        }

        $phase = 'hash-origin'
        foreach ($entry in $originTree.Entries) {
            if (-not $entry.IsDir) { $entry.Sha = [string](& $script:QuarantineHashProvider $entry.Full) }
        }
        $originDigest = Get-InventoryDigest -Entries $originTree.Entries
        $known = @{}
        foreach ($entry in $originTree.Entries) { $known[$entry.Rel] = $entry }

        $phase = 'copy'
        [void][System.IO.Directory]::CreateDirectory($partialProbe)
        $partialCreated = $true
        Copy-QuarantineTree -Tree $originTree -SourceProbe $originProbe -DestProbe $partialPayloadProbe -ItemId $id
        Invoke-QuarantineFault -Point 'after-copy' -ItemId $id

        $phase = 'verify'
        $copyTree = Get-QuarantineTree -ProbeRoot $partialPayloadProbe -HashFiles
        if ($null -ne $copyTree.Reason) { throw "copy-invalid:$($copyTree.Reason)" }
        if ((Get-InventoryDigest -Entries $copyTree.Entries) -ne $originDigest) { throw 'copy-inventory-mismatch' }
        $recheck = Get-QuarantineTree -ProbeRoot $originProbe
        if ($null -ne $recheck.Reason -or (Get-InventorySignature -Entries $recheck.Entries) -ne (Get-InventorySignature -Entries $originTree.Entries)) {
            throw 'origin-changed-during-copy'
        }
        Invoke-QuarantineFault -Point 'after-verify' -ItemId $id
        [System.IO.Directory]::Move($partialProbe, $containerProbe)
        $partialCreated = $false
        $copyTree = Get-QuarantineTree -ProbeRoot $payloadProbe -HashFiles
        if ($null -ne $copyTree.Reason -or (Get-InventoryDigest -Entries $copyTree.Entries) -ne $originDigest) { throw 'copy-changed-after-rename' }

        $phase = 'receipt'
        $now = Get-QuarantineClockValue -Clock $Clock
        $record = [ordered]@{
            schema           = 1
            event            = 'quarantined'
            id               = $id
            origin           = $originPath
            destination      = $layout.PayloadPlain
            kind             = $(if ($originTree.IsFile) { 'file' } else { 'directory' })
            bytes            = [long]$originTree.Bytes
            file_count       = @($originTree.Entries | Where-Object { -not $_.IsDir }).Count
            inventory_sha256 = $originDigest
            utc              = Format-PlanTimestamp -Value $now
            plan_sha256      = $planSha
            retention_class  = $RetentionClass
            retention_days   = $RetentionDays
        }
        Write-QuarantineReceiptLine -ReceiptProbe $receiptProbe -Record $record
        Invoke-QuarantineFault -Point 'after-receipt' -ItemId $id

        $phase = 'delete'
        Invoke-QuarantineFault -Point 'before-delete' -ItemId $id
        $fresh = Get-QuarantineTree -ProbeRoot $originProbe
        if ($null -ne $fresh.Reason) {
            return New-QuarantineResult -Status 'partial' -Reason ('origin-changed-after-copy:' + $fresh.Reason) -Id $id -ReceiptPath $layout.ReceiptPlain -Destination $layout.PayloadPlain -Bytes ([long]$originTree.Bytes) -InventorySha256 $originDigest
        }
        $removal = Remove-VerifiedOrigin -OriginTree $fresh -CopyTree $copyTree -OriginProbe $originProbe -OriginPlain $originPath -Known $known -ItemId $id
        $status = if ($removal.Ok) { 'quarantined' } else { 'partial' }
        New-QuarantineResult -Status $status -Reason $removal.Reason -Id $id -ReceiptPath $layout.ReceiptPlain -Destination $layout.PayloadPlain -Bytes ([long]$originTree.Bytes) -InventorySha256 $originDigest -OriginDeleted $removal.Ok -LeftBehind $removal.Left
    }
    catch {
        $message = [string]$_.Exception.Message
        if ($partialCreated) {
            try { [void](Remove-OwnedTree -ContainerProbe $partialProbe) } catch { $null = $_ }
        }
        New-QuarantineResult -Status 'failed' -Reason ("${phase}: " + $message) -Id $id
    }
}

function ConvertTo-QuarantineLogStatus {
    param($Result)
    $reason = [string]$Result.Reason
    switch -CaseSensitive ([string]$Result.Status) {
        'quarantined' { return [pscustomobject]@{ Status = 'ok'; Reason = $reason } }
        'already-quarantined' { return [pscustomobject]@{ Status = 'skipped'; Reason = 'already-quarantined' } }
        'partial' { return [pscustomobject]@{ Status = 'failed'; Reason = ('partial:' + $reason) } }
        'failed' { return [pscustomobject]@{ Status = 'failed'; Reason = $reason } }
        'refused' { return [pscustomobject]@{ Status = 'refused'; Reason = $reason } }
        default { return [pscustomobject]@{ Status = 'unknown'; Reason = ('unmapped-status:' + [string]$Result.Status) } }
    }
}

function Move-ToQuarantine {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)][string]$Path,
        [Parameter(Mandatory)][string]$QuarantineRoot,
        [Parameter(Mandatory)]$PlanItem,
        [Parameter(Mandatory)]$Plan,
        [scriptblock]$IsSameVolume,
        [scriptblock]$Clock,
        [string]$RetentionClass = 'one-time-work',
        [ValidateRange(0, 36500)][int]$RetentionDays = 0,
        [string[]]$ExtraDeny = @(),
        $CurrentHashes = $null,
        [string[]]$SyncRoots,
        [string]$CurrentFrozenListSha256,
        [switch]$RequireFrozenList,
        [string]$ExpectedPlanSha256,
        [switch]$Stage5,
        [string]$CatalogPath = '',
        [string]$ConfigPath = '',
        $ExecutionLog = $null,
        [string]$Lot = 'unassigned'
    )
    $forward = @{}
    foreach ($key in $PSBoundParameters.Keys) {
        if ($key -notin @('ExecutionLog', 'Lot')) { $forward[$key] = $PSBoundParameters[$key] }
    }
    $id = [string](Get-PlanField -Source $PlanItem -Name 'id')
    if ($null -eq $ExecutionLog) {
        if (Test-ExecutionLogRequired) { return New-QuarantineResult -Status 'refused' -Reason 'log-required' -Id $id }
        return Move-ToQuarantineCore @forward
    }
    if ($Lot -notmatch $script:ExecutionLogNamePattern -or $Lot.EndsWith('.')) {
        return New-QuarantineResult -Status 'refused' -Reason 'invalid-lot' -Id $id
    }
    $planSha = ''
    try {
        $planForLog = $Plan
        if ($planForLog -is [string]) { $planForLog = Import-CleanupPlan -Path $planForLog }
        $validatedForLog = Get-ValidatedPlan -Plan $planForLog
        if ($validatedForLog.Check.Valid) { $planSha = [string]$validatedForLog.Check.ComputedSha256 }
    }
    catch { $planSha = '' }
    if ($planSha.Length -eq 0 -and $ExpectedPlanSha256 -match '^[0-9A-Fa-f]{64}$') { $planSha = $ExpectedPlanSha256.ToLowerInvariant() }
    $stopped = $true
    $runWide = $planSha.Length -eq 0
    try { $stopped = Test-BatchShouldStop -Log $ExecutionLog -Lot $Lot -PlanSha256 $planSha -RunWide:$runWide } catch { $stopped = $true }
    if ($stopped) {
        $refused = New-QuarantineResult -Status 'refused' -Reason 'batch-stopped' -Id $id
        return Register-ExecutionOutcome -Result $refused -Log $ExecutionLog -Lot $Lot -Action 'quarantine' -Status 'refused' -Path $Path -Bytes (Get-PlanField -Source $PlanItem -Name 'bytes') -Reason 'batch-stopped' -PlanItemId $id -PlanSha256 $planSha -RunWide:$runWide
    }
    $intent = New-ExecutionIntent -Log $ExecutionLog -Lot $Lot -Action 'quarantine' -Path $Path -Bytes (Get-PlanField -Source $PlanItem -Name 'bytes') -PlanItemId $id -PlanSha256 $planSha
    $forward['Intent'] = $intent
    $result = Move-ToQuarantineCore @forward
    $mapped = ConvertTo-QuarantineLogStatus -Result $result
    $amount = $result.Bytes
    if ($null -eq $amount) { $amount = Get-PlanField -Source $PlanItem -Name 'bytes' }
    $attemptId = ''
    if ($intent.Written) { $attemptId = $intent.AttemptId }
    Register-ExecutionOutcome -Result $result -Log $ExecutionLog -Lot $Lot -Action 'quarantine' -Status $mapped.Status -Path $Path -Bytes $amount -Backup ([string]$result.Destination) -Reason $mapped.Reason -PlanItemId $id -AttemptId $attemptId -PlanSha256 $planSha -RunWide:$runWide
}

function Invoke-QuarantineBatch {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)]$Plan,
        [Parameter(Mandatory)][string]$QuarantineRoot,
        [string[]]$ItemIds,
        [scriptblock]$IsSameVolume,
        [scriptblock]$Clock,
        [string]$RetentionClass = 'one-time-work',
        [int]$RetentionDays = 0,
        [string[]]$ExtraDeny = @(),
        $CurrentHashes = $null,
        [string[]]$SyncRoots,
        [string]$CurrentFrozenListSha256,
        [switch]$RequireFrozenList,
        [string]$ExpectedPlanSha256,
        [switch]$Stage5,
        [string]$CatalogPath = '',
        [string]$ConfigPath = '',
        $ExecutionLog = $null,
        [string]$Lot = 'unassigned'
    )
    if ($Plan -is [string]) { $Plan = Import-CleanupPlan -Path $Plan }
    $selected = @(Get-PlanField -Source $Plan -Name 'items') | Where-Object {
        $_.action -eq 'move' -and $_.recovery -eq 'quarantine' -and ($null -eq $ItemIds -or $_.id -in $ItemIds)
    }
    $results = New-Object 'System.Collections.Generic.List[object]'
    $stopped = $false
    foreach ($item in @($selected)) {
        if ($stopped) {
            $skipped = New-QuarantineResult -Status 'not-attempted' -Reason 'batch-stopped' -Id ([string]$item.id)
            if ($null -ne $ExecutionLog) {
                $skipped = Register-ExecutionOutcome -Result $skipped -Log $ExecutionLog -Lot $Lot -Action 'quarantine' -Status 'skipped' -Path ([string]$item.path) -Bytes $item.bytes -Reason 'batch-stopped' -PlanItemId ([string]$item.id)
            }
            $results.Add($skipped)
            continue
        }
        $arguments = @{
            Path           = [string]$item.path
            QuarantineRoot = $QuarantineRoot
            PlanItem       = $item
            Plan           = $Plan
            RetentionClass = $RetentionClass
            RetentionDays  = $RetentionDays
            ExtraDeny      = $ExtraDeny
        }
        if ($null -ne $CurrentHashes) { $arguments['CurrentHashes'] = $CurrentHashes }
        if ($PSBoundParameters.ContainsKey('SyncRoots')) { $arguments['SyncRoots'] = $SyncRoots }
        if ($PSBoundParameters.ContainsKey('CurrentFrozenListSha256')) { $arguments['CurrentFrozenListSha256'] = $CurrentFrozenListSha256 }
        if ($RequireFrozenList) { $arguments['RequireFrozenList'] = $true }
        if ($Stage5) { $arguments['Stage5'] = $true }
        if ($PSBoundParameters.ContainsKey('ExpectedPlanSha256')) { $arguments['ExpectedPlanSha256'] = $ExpectedPlanSha256 }
        if (-not [string]::IsNullOrEmpty($CatalogPath)) { $arguments['CatalogPath'] = $CatalogPath }
        if (-not [string]::IsNullOrEmpty($ConfigPath)) { $arguments['ConfigPath'] = $ConfigPath }
        if ($null -ne $IsSameVolume) { $arguments['IsSameVolume'] = $IsSameVolume }
        if ($null -ne $Clock) { $arguments['Clock'] = $Clock }
        if ($null -ne $ExecutionLog) {
            $arguments['ExecutionLog'] = $ExecutionLog
            $arguments['Lot'] = $Lot
        }
        $outcome = Move-ToQuarantine @arguments
        $results.Add($outcome)
        if ($outcome.Status -notin @('quarantined', 'already-quarantined')) { $stopped = $true }
    }
    $results.ToArray()
}

function Resolve-ReceiptContext {
    param([Parameter(Mandatory)][string]$ReceiptPath, [string[]]$ExtraDeny = @())
    $fail = { param($Reason) [pscustomobject]@{ Ok = $false; Reason = $Reason } }
    $normalized = ConvertTo-DenyPath -Path $ReceiptPath
    if (-not $normalized.Ok) { return & $fail 'receipt-path-invalid' }
    $receiptPlain = $normalized.Path
    $folder = Split-Path -Parent $receiptPlain
    if ((Split-Path -Leaf $folder) -ne 'receipts') { return & $fail 'receipt-location-invalid' }
    $rootPlain = Split-Path -Parent $folder
    $rootState = Test-QuarantineRoot -Root $rootPlain
    if ($null -ne $rootState.Reason) { return & $fail $rootState.Reason }
    $receipt = Read-QuarantineReceipt -ReceiptProbe (ConvertTo-ProbePath -Path $receiptPlain)
    if (-not $receipt.Valid) { return & $fail $receipt.Reason }
    $first = $receipt.First
    $id = [string]$first.id
    $planSha = [string]$first.plan_sha256
    if ($id -notmatch $script:QuarantineIdPattern -or $planSha -notmatch '^[0-9a-f]{64}$') { return & $fail 'receipt-corrupt' }
    $originVerdict = Test-DenyPath -Path ([string]$first.origin) -ExtraDeny (@($ExtraDeny) + @($rootState.Path))
    if ($originVerdict.Denied) { return & $fail ('denied:' + $originVerdict.Reason) }
    $layout = Get-QuarantineLayout -RootPath $rootState.Path -PlanSha256 $planSha -Id $id -Leaf (Get-LeafName -Path $originVerdict.Path)
    if (-not [System.IO.Path]::GetFileName($receiptPlain).Equals($layout.Name + '.jsonl', [System.StringComparison]::OrdinalIgnoreCase)) {
        return & $fail 'receipt-name-mismatch'
    }
    $declared = ConvertTo-DenyPath -Path ([string]$first.destination)
    if (-not $declared.Ok -or -not $declared.Path.Equals($layout.PayloadPlain, [System.StringComparison]::OrdinalIgnoreCase)) {
        return & $fail 'receipt-destination-mismatch'
    }
    [pscustomobject]@{
        Ok          = $true
        Reason      = $null
        RootPath    = $rootState.Path
        Receipt     = $receipt
        First       = $first
        Id          = $id
        PlanSha     = $planSha
        OriginPlain = $originVerdict.Path
        Layout      = $layout
        ReceiptProbe = ConvertTo-ProbePath -Path $receiptPlain
    }
}

function Restore-Quarantine {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)][string]$ReceiptPath,
        [scriptblock]$Clock,
        [string[]]$ExtraDeny = @()
    )
    $context = Resolve-ReceiptContext -ReceiptPath $ReceiptPath -ExtraDeny $ExtraDeny
    if (-not $context.Ok) { return New-QuarantineResult -Status 'refused' -Reason $context.Reason }
    $id = $context.Id
    $first = $context.First
    $refuse = { param($Reason) New-QuarantineResult -Status 'refused' -Reason $Reason -Id $id -ReceiptPath $ReceiptPath }
    if ($context.Receipt.Last.event -ne 'quarantined') { return & $refuse ('receipt-not-restorable:' + $context.Receipt.Last.event) }
    $originState = Get-PathState -Path $context.OriginPlain
    if ($originState -ne 'absent') { return & $refuse $(if ($originState -eq 'present') { 'restore-target-exists' } else { 'restore-target-' + $originState }) }
    $parentPlain = Split-Path -Parent $context.OriginPlain
    $parentProbe = ConvertTo-ProbePath -Path $parentPlain
    if ($null -eq $parentProbe -or (Get-PathState -Path $parentPlain) -ne 'present') { return & $refuse 'restore-parent-missing' }
    $leaf = Get-LeafName -Path $context.OriginPlain
    $payloadProbe = ConvertTo-ProbePath -Path $context.Layout.PayloadPlain
    if (-not (Test-ProbeExists -ProbePath $payloadProbe)) { return & $refuse 'quarantine-copy-missing' }
    $stagePlain = $parentPlain.TrimEnd([char]'\') + '\' + $leaf + '.restore-' + $context.Layout.Name + '.partial'
    $stageProbe = ConvertTo-ProbePath -Path $stagePlain
    $originProbe = ConvertTo-ProbePath -Path $context.OriginPlain
    if (Test-ProbeExists -ProbePath $stageProbe) { return & $refuse 'restore-stage-exists' }
    $stageCreated = $false
    $phase = 'verify-copy'
    try {
        $copyTree = Get-QuarantineTree -ProbeRoot $payloadProbe -HashFiles
        if ($null -ne $copyTree.Reason) { return & $refuse ('quarantine-copy-invalid:' + $copyTree.Reason) }
        if ((Get-InventoryDigest -Entries $copyTree.Entries) -ne [string]$first.inventory_sha256) { return & $refuse 'quarantine-copy-corrupt' }
        $free = & $script:QuarantineFreeSpaceProvider $parentPlain
        if ($null -eq $free) { return & $refuse 'free-space-unknown' }
        if ([long]$free -lt $copyTree.Bytes) { return & $refuse 'insufficient-space' }
        $phase = 'copy-back'
        $stageCreated = $true
        Copy-QuarantineTree -Tree $copyTree -SourceProbe $payloadProbe -DestProbe $stageProbe -ItemId $id
        Invoke-QuarantineFault -Point 'after-restore-copy' -ItemId $id
        $phase = 'verify-stage'
        $stageTree = Get-QuarantineTree -ProbeRoot $stageProbe -HashFiles
        if ($null -ne $stageTree.Reason -or (Get-InventoryDigest -Entries $stageTree.Entries) -ne [string]$first.inventory_sha256) {
            throw 'restored-inventory-mismatch'
        }
        $phase = 'rename'
        if ($copyTree.IsFile) { [System.IO.File]::Move($stageProbe, $originProbe) }
        else { [System.IO.Directory]::Move($stageProbe, $originProbe) }
        $stageCreated = $false
        $phase = 'receipt'
        $now = Get-QuarantineClockValue -Clock $Clock
        Write-QuarantineReceiptLine -ReceiptProbe $context.ReceiptProbe -Record ([ordered]@{ event = 'restored'; id = $id; utc = Format-PlanTimestamp -Value $now })
        $phase = 'cleanup'
        $removed = Remove-OwnedTree -ContainerProbe (ConvertTo-ProbePath -Path $context.Layout.ContainerPlain)
        New-QuarantineResult -Status 'restored' -Reason $(if ($removed) { $null } else { 'quarantine-copy-left' }) -Id $id -ReceiptPath $ReceiptPath -Destination $context.OriginPlain -Bytes ([long]$first.bytes) -InventorySha256 ([string]$first.inventory_sha256)
    }
    catch {
        $message = [string]$_.Exception.Message
        if ($stageCreated) {
            try { [void](Remove-OwnedTree -ContainerProbe $stageProbe) } catch { $null = $_ }
        }
        New-QuarantineResult -Status 'failed' -Reason ("${phase}: " + $message) -Id $id -ReceiptPath $ReceiptPath
    }
}

function Remove-QuarantineCore {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)][string]$ReceiptPath,
        [switch]$ValidationDone,
        [scriptblock]$Clock,
        [string[]]$ExtraDeny = @(),
        $Intent = $null
    )
    $context = Resolve-ReceiptContext -ReceiptPath $ReceiptPath -ExtraDeny $ExtraDeny
    if (-not $context.Ok) { return New-QuarantineResult -Status 'refused' -Reason $context.Reason }
    $id = $context.Id
    $first = $context.First
    $refuse = { param($Reason) New-QuarantineResult -Status 'refused' -Reason $Reason -Id $id -ReceiptPath $ReceiptPath }
    if ($context.Receipt.Last.event -ne 'quarantined') { return & $refuse ('receipt-not-removable:' + $context.Receipt.Last.event) }
    $class = [string]$first.retention_class
    if ($class -ne 'operational') { return & $refuse 'retention-class-never-expires' }
    $days = [int]$first.retention_days
    if ($days -lt 1) { return & $refuse 'retention-days-missing' }
    if ($first.utc -is [datetime]) { $created = $first.utc }
    else { $created = [datetime]::Parse([string]$first.utc, [System.Globalization.CultureInfo]::InvariantCulture, [System.Globalization.DateTimeStyles]::RoundtripKind) }
    $due = $created.AddDays($days)
    $now = Get-QuarantineClockValue -Clock $Clock
    if ($now.ToUniversalTime() -lt $due.ToUniversalTime()) { return & $refuse 'retention-not-elapsed' }
    if (-not $ValidationDone) { return & $refuse 'validation-pending' }
    if ($null -ne $Intent) {
        try { Write-ExecutionIntent -Intent $Intent }
        catch { return & $refuse 'intent-not-logged' }
    }
    try {
        $containerProbe = ConvertTo-ProbePath -Path $context.Layout.ContainerPlain
        $removed = Remove-OwnedTree -ContainerProbe $containerProbe
        if (-not $removed) { return & $refuse 'quarantine-copy-not-removable' }
        Write-QuarantineReceiptLine -ReceiptProbe $context.ReceiptProbe -Record ([ordered]@{ event = 'removed'; id = $id; utc = Format-PlanTimestamp -Value $now })
        New-QuarantineResult -Status 'removed' -Id $id -ReceiptPath $ReceiptPath -Bytes ([long]$first.bytes) -InventorySha256 ([string]$first.inventory_sha256)
    }
    catch {
        New-QuarantineResult -Status 'failed' -Reason ('remove: ' + [string]$_.Exception.Message) -Id $id -ReceiptPath $ReceiptPath
    }
}

function ConvertTo-RemovalLogStatus {
    param($Result)
    $reason = [string]$Result.Reason
    switch -CaseSensitive ([string]$Result.Status) {
        'removed' { return [pscustomobject]@{ Status = 'ok'; Reason = $reason } }
        'failed' { return [pscustomobject]@{ Status = 'failed'; Reason = $reason } }
        'refused' { return [pscustomobject]@{ Status = 'refused'; Reason = $reason } }
        default { return [pscustomobject]@{ Status = 'unknown'; Reason = ('unmapped-status:' + [string]$Result.Status) } }
    }
}

function Get-QuarantineRemovalGate {
    param($Plan, [string]$ExpectedPlanSha256, [bool]$Stage5, $Context)
    $outcome = [pscustomobject]@{ Reason = $null; PlanSha = '' }
    if ($ExpectedPlanSha256 -match '^[0-9A-Fa-f]{64}$') { $outcome.PlanSha = $ExpectedPlanSha256.ToLowerInvariant() }
    if ($null -eq $Plan) { $outcome.Reason = 'plan-required'; return $outcome }
    if ([string]::IsNullOrWhiteSpace($ExpectedPlanSha256)) { $outcome.Reason = 'plan-sha-required'; return $outcome }
    $validated = Get-ValidatedPlan -Plan $Plan
    if (-not $validated.Check.Valid) { $outcome.Reason = 'plan-invalid:' + [string]$validated.Check.Reason; return $outcome }
    $computed = [string]$validated.Check.ComputedSha256
    $outcome.PlanSha = $computed.ToLowerInvariant()
    $gate = Get-PlanGateRefusal -Validated $validated -ExpectedPlanSha256 $ExpectedPlanSha256 -Stage5 $Stage5
    if ($null -ne $gate) { $outcome.Reason = $gate; return $outcome }
    if (-not $computed.Equals([string]$Context.PlanSha, [System.StringComparison]::OrdinalIgnoreCase)) { $outcome.Reason = 'plan-not-receipt-plan'; return $outcome }
    $planned = $validated.Index[[string]$Context.Id]
    if ($null -eq $planned) { $outcome.Reason = 'item-not-in-plan'; return $outcome }
    if ([string](Get-PlanField -Source $planned -Name 'decision') -cne 'approved') { $outcome.Reason = 'item-undecided'; return $outcome }
    if ([string](Get-PlanField -Source $planned -Name 'action') -ne 'move' -or [string](Get-PlanField -Source $planned -Name 'recovery') -ne 'quarantine') {
        $outcome.Reason = 'plan-item-not-quarantine-move'
    }
    $outcome
}

function Remove-Quarantine {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)][string]$ReceiptPath,
        [switch]$ValidationDone,
        [scriptblock]$Clock,
        [string[]]$ExtraDeny = @(),
        $Plan = $null,
        [string]$ExpectedPlanSha256,
        [switch]$Stage5,
        $ExecutionLog = $null,
        [string]$Lot = 'unassigned'
    )
    $context = Resolve-ReceiptContext -ReceiptPath $ReceiptPath -ExtraDeny $ExtraDeny
    if (-not $context.Ok) { return New-QuarantineResult -Status 'refused' -Reason $context.Reason }
    $id = $context.Id
    $first = $context.First
    $refuse = { param($Reason) New-QuarantineResult -Status 'refused' -Reason $Reason -Id $id -ReceiptPath $ReceiptPath }
    $logging = $null -ne $ExecutionLog
    if (-not $logging -and (Test-ExecutionLogRequired)) { return & $refuse 'log-required' }
    if ($logging -and ($Lot -notmatch $script:ExecutionLogNamePattern -or $Lot.EndsWith('.'))) { return & $refuse 'invalid-lot' }
    $gate = Get-QuarantineRemovalGate -Plan $Plan -ExpectedPlanSha256 $ExpectedPlanSha256 -Stage5 ([bool]$Stage5) -Context $context
    $planSha = [string]$gate.PlanSha
    $runWide = $planSha.Length -eq 0
    $payload = [string]$context.Layout.PayloadPlain
    $amount = $first.bytes
    $core = @{ ReceiptPath = $ReceiptPath; ExtraDeny = $ExtraDeny }
    if ($ValidationDone) { $core['ValidationDone'] = $true }
    if ($null -ne $Clock) { $core['Clock'] = $Clock }
    if (-not $logging) {
        if ($null -ne $gate.Reason) { return & $refuse $gate.Reason }
        return Remove-QuarantineCore @core
    }
    if ($null -ne $gate.Reason) {
        return Register-ExecutionOutcome -Result (& $refuse $gate.Reason) -Log $ExecutionLog -Lot $Lot -Action 'delete' -Status 'refused' -Path $payload -Bytes $amount -Reason $gate.Reason -PlanItemId $id -PlanSha256 $planSha -RunWide:$runWide
    }
    $stopped = $true
    try { $stopped = Test-BatchShouldStop -Log $ExecutionLog -Lot $Lot -PlanSha256 $planSha -RunWide:$runWide } catch { $stopped = $true }
    if ($stopped) {
        return Register-ExecutionOutcome -Result (& $refuse 'batch-stopped') -Log $ExecutionLog -Lot $Lot -Action 'delete' -Status 'refused' -Path $payload -Bytes $amount -Reason 'batch-stopped' -PlanItemId $id -PlanSha256 $planSha -RunWide:$runWide
    }
    $intent = New-ExecutionIntent -Log $ExecutionLog -Lot $Lot -Action 'delete' -Path $payload -Bytes $amount -PlanItemId $id -PlanSha256 $planSha
    $core['Intent'] = $intent
    $result = Remove-QuarantineCore @core
    $mapped = ConvertTo-RemovalLogStatus -Result $result
    $attemptId = ''
    if ($intent.Written) { $attemptId = $intent.AttemptId }
    Register-ExecutionOutcome -Result $result -Log $ExecutionLog -Lot $Lot -Action 'delete' -Status $mapped.Status -Path $payload -Bytes $amount -Reason $mapped.Reason -PlanItemId $id -AttemptId $attemptId -PlanSha256 $planSha -RunWide:$runWide
}
