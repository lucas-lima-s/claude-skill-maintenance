if (-not (Get-Command -Name Test-DenyPath -ErrorAction SilentlyContinue)) {
    . (Join-Path $PSScriptRoot 'denycore.ps1')
}

$script:PlanVersion = 1
$script:PlanActions = @(
    'delete', 'move', 'git-branch-delete', 'git-worktree-remove',
    'docker-rmi', 'docker-volume-rm', 'docker-builder-prune', 'registry-delete'
)
$script:PlanPathActions = @('delete', 'move', 'git-worktree-remove')
$script:PlanRecoveries = @('regenerable', 'recoverable', 'quarantine', 'irrecoverable')
$script:PlanItemFields = @(
    'id', 'path', 'kind', 'action', 'bytes', 'mtime_utc', 'recovery',
    'catalog_id', 'rule', 'backup', 'destination', 'approved_identity'
)
$script:PlanTopFields = @('version', 'created_utc', 'hashes', 'items', 'plan_sha256')
$script:PlanHashFields = @('code_sha256', 'config_sha256', 'catalog_sha256')

function Format-PlanTimestamp {
    param([datetime]$Value)
    $Value.ToUniversalTime().ToString("yyyy-MM-dd'T'HH:mm:ss.fffffff'Z'", [System.Globalization.CultureInfo]::InvariantCulture)
}

function ConvertTo-PlanTimestampString {
    param($Value)
    if ($null -eq $Value) { return $null }
    if ($Value -is [datetime]) { return Format-PlanTimestamp -Value $Value }
    return [string]$Value
}

function ConvertTo-JsonStringLiteral {
    param([string]$Text)
    $builder = New-Object System.Text.StringBuilder
    [void]$builder.Append('"')
    foreach ($char in $Text.ToCharArray()) {
        $code = [int]$char
        switch ($code) {
            34 { [void]$builder.Append('\"') }
            92 { [void]$builder.Append('\\') }
            8 { [void]$builder.Append('\b') }
            12 { [void]$builder.Append('\f') }
            10 { [void]$builder.Append('\n') }
            13 { [void]$builder.Append('\r') }
            9 { [void]$builder.Append('\t') }
            default {
                if ($code -lt 32 -or $code -gt 126) { [void]$builder.Append(('\u{0:x4}' -f $code)) }
                else { [void]$builder.Append($char) }
            }
        }
    }
    [void]$builder.Append('"')
    $builder.ToString()
}

function ConvertTo-CanonicalJson {
    param($Value)
    if ($null -eq $Value) { return 'null' }
    if ($Value -is [bool]) { if ($Value) { return 'true' } else { return 'false' } }
    if ($Value -is [string]) { return ConvertTo-JsonStringLiteral -Text $Value }
    if ($Value -is [datetime]) { return ConvertTo-JsonStringLiteral -Text (Format-PlanTimestamp -Value $Value) }
    if ($Value -is [System.Collections.IDictionary] -or $Value -is [System.Management.Automation.PSCustomObject]) {
        $pairs = @{}
        if ($Value -is [System.Collections.IDictionary]) {
            foreach ($key in $Value.Keys) { $pairs[[string]$key] = $Value[$key] }
        }
        else {
            foreach ($property in $Value.PSObject.Properties) { $pairs[$property.Name] = $property.Value }
        }
        $names = [string[]]@($pairs.Keys)
        [System.Array]::Sort($names, [System.StringComparer]::Ordinal)
        $members = foreach ($name in $names) {
            (ConvertTo-JsonStringLiteral -Text $name) + ':' + (ConvertTo-CanonicalJson -Value $pairs[$name])
        }
        return '{' + (@($members) -join ',') + '}'
    }
    if ($Value -is [System.Collections.IEnumerable]) {
        $elements = foreach ($element in $Value) { ConvertTo-CanonicalJson -Value $element }
        return '[' + (@($elements) -join ',') + ']'
    }
    return [string]::Format([System.Globalization.CultureInfo]::InvariantCulture, '{0}', $Value)
}

function Get-StringSha256 {
    param([string]$Text)
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        $hash = $sha.ComputeHash([System.Text.Encoding]::UTF8.GetBytes($Text))
        return (($hash | ForEach-Object { $_.ToString('x2') }) -join '')
    }
    finally { $sha.Dispose() }
}

function Get-FileSha256 {
    param([Parameter(Mandatory)][string]$Path)
    (Get-FileHash -Algorithm SHA256 -LiteralPath $Path).Hash.ToLowerInvariant()
}

function Get-PlanHash {
    param([Parameter(Mandatory)]$Plan)
    $copy = [ordered]@{}
    if ($Plan -is [System.Collections.IDictionary]) {
        foreach ($key in $Plan.Keys) { if ($key -ne 'plan_sha256') { $copy[[string]$key] = $Plan[$key] } }
    }
    else {
        foreach ($property in $Plan.PSObject.Properties) {
            if ($property.Name -ne 'plan_sha256') { $copy[$property.Name] = $property.Value }
        }
    }
    Get-StringSha256 -Text (ConvertTo-CanonicalJson -Value $copy)
}

function Get-PlanField {
    param($Source, [string]$Name)
    if ($Source -is [System.Collections.IDictionary]) {
        if ($Source.Contains($Name)) { return $Source[$Name] }
        return $null
    }
    $property = $Source.PSObject.Properties[$Name]
    if ($null -ne $property) { return $property.Value }
    return $null
}

function Get-PlanFieldNames {
    param($Source)
    if ($Source -is [System.Collections.IDictionary]) { return @($Source.Keys | ForEach-Object { [string]$_ }) }
    return @($Source.PSObject.Properties | ForEach-Object { $_.Name })
}

function Get-PathSnapshot {
    [CmdletBinding()]
    param([Parameter(Mandatory)][string]$Path)
    $snapshot = [pscustomobject]@{ State = 'unknown'; Kind = $null; Bytes = $null; MtimeUtc = $null; Complete = $false }
    $state = Get-PathState -Path $Path
    if ($state -ne 'present') {
        $snapshot.State = $state
        return $snapshot
    }
    $probePath = ConvertTo-ProbePath -Path $Path
    try {
        $attributes = [System.IO.File]::GetAttributes($probePath)
        if ($attributes -band [System.IO.FileAttributes]::ReparsePoint) {
            $info = New-Object System.IO.DirectoryInfo $probePath
            $snapshot.Kind = 'link'
            $snapshot.Bytes = [long]0
            $snapshot.MtimeUtc = Format-PlanTimestamp -Value $info.LastWriteTimeUtc
            $snapshot.State = 'present'
            $snapshot.Complete = $true
            return $snapshot
        }
        if (-not ($attributes -band [System.IO.FileAttributes]::Directory)) {
            $file = New-Object System.IO.FileInfo $probePath
            $snapshot.Kind = 'file'
            $snapshot.Bytes = [long]$file.Length
            $snapshot.MtimeUtc = Format-PlanTimestamp -Value $file.LastWriteTimeUtc
            $snapshot.State = 'present'
            $snapshot.Complete = $true
            return $snapshot
        }
        $root = New-Object System.IO.DirectoryInfo $probePath
        $bytes = [long]0
        $newest = $root.LastWriteTimeUtc
        $complete = $true
        $pending = New-Object 'System.Collections.Generic.Stack[string]'
        $pending.Push($probePath)
        while ($pending.Count -gt 0) {
            $current = $pending.Pop()
            try {
                $directory = New-Object System.IO.DirectoryInfo $current
                foreach ($entry in $directory.EnumerateFileSystemInfos()) {
                    if ($entry.LastWriteTimeUtc -gt $newest) { $newest = $entry.LastWriteTimeUtc }
                    if ($entry.Attributes -band [System.IO.FileAttributes]::ReparsePoint) { continue }
                    if ($entry.Attributes -band [System.IO.FileAttributes]::Directory) { $pending.Push($entry.FullName) }
                    else { $bytes += [long]$entry.Length }
                }
            }
            catch { $complete = $false }
        }
        $snapshot.Kind = 'directory'
        $snapshot.Bytes = $bytes
        $snapshot.MtimeUtc = Format-PlanTimestamp -Value $newest
        $snapshot.Complete = $complete
        $snapshot.State = if ($complete) { 'present' } else { 'unknown' }
        return $snapshot
    }
    catch [System.UnauthorizedAccessException] {
        $snapshot.State = 'denied'
        return $snapshot
    }
    catch {
        $snapshot.State = 'unknown'
        return $snapshot
    }
}

function Resolve-CollectorResult {
    [CmdletBinding()]
    param([Parameter(Mandatory)][AllowNull()]$Result)
    $fields = [ordered]@{ Status = 'unknown'; Reason = $null; OriginalStatus = $null }
    if ($null -eq $Result) {
        $fields.Reason = 'collector-failed'
        return [pscustomobject]$fields
    }
    $names = @(Get-PlanFieldNames -Source $Result)
    foreach ($name in $names) { $fields[$name] = Get-PlanField -Source $Result -Name $name }
    $original = Get-PlanField -Source $Result -Name 'Status'
    $fields.OriginalStatus = $original
    $failed = (Get-PlanField -Source $Result -Name 'Failed') -eq $true -or $null -ne (Get-PlanField -Source $Result -Name 'Error')
    $partial = (Get-PlanField -Source $Result -Name 'Complete') -eq $false -or (Get-PlanField -Source $Result -Name 'Partial') -eq $true
    if ($failed) {
        $fields.Status = 'unknown'
        $fields.Reason = 'collector-failed'
    }
    elseif ($partial) {
        $fields.Status = 'unknown'
        $fields.Reason = 'collector-partial'
    }
    elseif ([string]::IsNullOrWhiteSpace([string]$original)) {
        $fields.Status = 'unknown'
        $fields.Reason = 'status-missing'
    }
    else {
        $fields.Status = [string]$original
        $fields.Reason = $null
    }
    [pscustomobject]$fields
}

function Invoke-Collector {
    [CmdletBinding()]
    param([Parameter(Mandatory)][scriptblock]$Collector)
    $raw = @()
    $thrown = $null
    try { $raw = @(& $Collector 2>&1) }
    catch { $thrown = $_ }
    $errors = @($raw | Where-Object { $_ -is [System.Management.Automation.ErrorRecord] })
    $data = @($raw | Where-Object { $_ -isnot [System.Management.Automation.ErrorRecord] })
    $thrownMessage = $null
    if ($null -ne $thrown) { $thrownMessage = [string]$thrown.Exception.Message }
    $result = [pscustomobject]@{
        Status   = 'ok'
        Complete = ($errors.Count -eq 0 -and $null -eq $thrown)
        Failed   = ($null -ne $thrown)
        Error    = $thrownMessage
        Errors   = @($errors | ForEach-Object { [string]$_.Exception.Message })
        Data     = $data
    }
    Resolve-CollectorResult -Result $result
}

function Assert-OptionalSha256 {
    param([string]$Value, [string]$Name)
    if ([string]::IsNullOrEmpty($Value)) { return $null }
    if ($Value -notmatch '^[0-9A-Fa-f]{64}$') { throw "invalid sha256 for ${Name}" }
    return $Value.ToLowerInvariant()
}

function Import-CleanupPlan {
    [CmdletBinding()]
    param([Parameter(Mandatory)][string]$Path)
    Get-Content -LiteralPath $Path -Raw -Encoding UTF8 | ConvertFrom-Json
}

function New-CleanupPlan {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)][string]$Path,
        [Parameter(Mandatory)][object[]]$Items,
        [string]$CodeSha256,
        [string]$ConfigSha256,
        [string]$CatalogSha256,
        [datetime]$CreatedUtc = [datetime]::UtcNow,
        [string[]]$ExtraDeny = @(),
        [switch]$Force
    )
    $codeHash = Assert-OptionalSha256 -Value $CodeSha256 -Name 'code'
    $configHash = Assert-OptionalSha256 -Value $ConfigSha256 -Name 'config'
    $catalogHash = Assert-OptionalSha256 -Value $CatalogSha256 -Name 'catalog'
    $parent = Split-Path -Parent ([System.IO.Path]::GetFullPath($Path))
    if (-not (Test-Path -LiteralPath $parent -PathType Container)) { throw 'plan directory does not exist' }
    if ((Test-Path -LiteralPath $Path) -and -not $Force) { throw 'plan file already exists' }

    $built = New-Object 'System.Collections.Generic.List[object]'
    $ids = @{}
    $index = 0
    foreach ($raw in $Items) {
        $index++
        $unknown = @(Get-PlanFieldNames -Source $raw | Where-Object { $_ -notin $script:PlanItemFields })
        if ($unknown.Count -gt 0) { throw ('unknown item field: ' + ($unknown -join ',')) }
        $id = [string](Get-PlanField -Source $raw -Name 'id')
        if ([string]::IsNullOrWhiteSpace($id)) { $id = 'item-{0:d4}' -f $index }
        if ($ids.ContainsKey($id)) { throw "duplicate item id: $id" }
        $ids[$id] = $true
        $action = [string](Get-PlanField -Source $raw -Name 'action')
        if ($action -notin $script:PlanActions) { throw "action not allowed: $action" }
        $recovery = [string](Get-PlanField -Source $raw -Name 'recovery')
        if ($recovery -notin $script:PlanRecoveries) { throw "invalid recovery class: $recovery" }
        $itemPath = [string](Get-PlanField -Source $raw -Name 'path')
        if ([string]::IsNullOrWhiteSpace($itemPath)) { throw "item without path: $id" }
        $kind = Get-PlanField -Source $raw -Name 'kind'
        $bytes = Get-PlanField -Source $raw -Name 'bytes'
        $mtime = ConvertTo-PlanTimestampString -Value (Get-PlanField -Source $raw -Name 'mtime_utc')
        $destination = Get-PlanField -Source $raw -Name 'destination'
        if ($action -in $script:PlanPathActions) {
            $verdict = Test-DenyPath -Path $itemPath -ExtraDeny $ExtraDeny
            if ($verdict.Denied) { throw "denied path ($($verdict.Reason)): item $id" }
            $itemPath = $verdict.Path
            $snapshot = Get-PathSnapshot -Path $itemPath
            if ($snapshot.State -ne 'present') { throw "item not present or not verifiable ($($snapshot.State)): $id" }
            $kind = $snapshot.Kind
            $bytes = $snapshot.Bytes
            $mtime = $snapshot.MtimeUtc
        }
        elseif ($null -ne $bytes) { $bytes = [long]$bytes }
        if ($action -eq 'move' -and [string]::IsNullOrWhiteSpace([string]$destination)) {
            throw "move item without destination: $id"
        }
        $built.Add([ordered]@{
                id                = $id
                path              = $itemPath
                kind              = $kind
                action            = $action
                bytes             = $bytes
                mtime_utc         = $mtime
                recovery          = $recovery
                catalog_id        = Get-PlanField -Source $raw -Name 'catalog_id'
                rule              = Get-PlanField -Source $raw -Name 'rule'
                backup            = Get-PlanField -Source $raw -Name 'backup'
                destination       = $destination
                approved_identity = Get-PlanField -Source $raw -Name 'approved_identity'
            })
    }
    $plan = [ordered]@{
        version     = $script:PlanVersion
        created_utc = Format-PlanTimestamp -Value $CreatedUtc
        hashes      = [ordered]@{ code_sha256 = $codeHash; config_sha256 = $configHash; catalog_sha256 = $catalogHash }
        items       = $built.ToArray()
    }
    $plan['plan_sha256'] = Get-PlanHash -Plan $plan
    $json = $plan | ConvertTo-Json -Depth 8
    [System.IO.File]::WriteAllText([System.IO.Path]::GetFullPath($Path), $json, (New-Object System.Text.UTF8Encoding($false)))
    $loaded = Import-CleanupPlan -Path $Path
    $check = Test-CleanupPlan -Plan $loaded
    if (-not $check.Valid) { throw "plan failed its own round trip: $($check.Reason)" }
    $loaded
}

function New-PlanCheck {
    param([bool]$Valid, [string]$Reason, [string]$Computed)
    [pscustomobject]@{ Valid = $Valid; Reason = $Reason; ComputedSha256 = $Computed }
}

function Test-CleanupPlan {
    [CmdletBinding()]
    param([Parameter(Mandatory)]$Plan)
    if ($Plan -is [string]) {
        try { $Plan = Import-CleanupPlan -Path $Plan }
        catch { return New-PlanCheck -Valid $false -Reason 'unreadable' -Computed $null }
    }
    if ($null -eq $Plan) { return New-PlanCheck -Valid $false -Reason 'unreadable' -Computed $null }
    $topNames = @(Get-PlanFieldNames -Source $Plan)
    foreach ($field in $script:PlanTopFields) {
        if ($field -notin $topNames) { return New-PlanCheck -Valid $false -Reason "missing-field:$field" -Computed $null }
    }
    foreach ($name in $topNames) {
        if ($name -notin $script:PlanTopFields) { return New-PlanCheck -Valid $false -Reason "unknown-field:$name" -Computed $null }
    }
    if ([int](Get-PlanField -Source $Plan -Name 'version') -ne $script:PlanVersion) {
        return New-PlanCheck -Valid $false -Reason 'version-unsupported' -Computed $null
    }
    $hashes = Get-PlanField -Source $Plan -Name 'hashes'
    if ($null -eq $hashes) { return New-PlanCheck -Valid $false -Reason 'missing-field:hashes' -Computed $null }
    $hashNames = @(Get-PlanFieldNames -Source $hashes)
    foreach ($field in $script:PlanHashFields) {
        if ($field -notin $hashNames) { return New-PlanCheck -Valid $false -Reason "missing-field:hashes.$field" -Computed $null }
    }
    $seen = @{}
    foreach ($item in @(Get-PlanField -Source $Plan -Name 'items')) {
        if ($null -eq $item) { return New-PlanCheck -Valid $false -Reason 'item-invalid:null' -Computed $null }
        $itemNames = @(Get-PlanFieldNames -Source $item)
        $id = [string](Get-PlanField -Source $item -Name 'id')
        foreach ($field in $script:PlanItemFields) {
            if ($field -notin $itemNames) { return New-PlanCheck -Valid $false -Reason "item-invalid:${id}:missing-$field" -Computed $null }
        }
        foreach ($name in $itemNames) {
            if ($name -notin $script:PlanItemFields) { return New-PlanCheck -Valid $false -Reason "item-invalid:${id}:unknown-$name" -Computed $null }
        }
        if ([string]::IsNullOrWhiteSpace($id) -or $seen.ContainsKey($id)) {
            return New-PlanCheck -Valid $false -Reason "item-invalid:${id}:id" -Computed $null
        }
        $seen[$id] = $true
        if ([string](Get-PlanField -Source $item -Name 'action') -notin $script:PlanActions) {
            return New-PlanCheck -Valid $false -Reason "item-invalid:${id}:action" -Computed $null
        }
        if ([string](Get-PlanField -Source $item -Name 'recovery') -notin $script:PlanRecoveries) {
            return New-PlanCheck -Valid $false -Reason "item-invalid:${id}:recovery" -Computed $null
        }
    }
    $computed = Get-PlanHash -Plan $Plan
    $declared = [string](Get-PlanField -Source $Plan -Name 'plan_sha256')
    if (-not $computed.Equals($declared, [System.StringComparison]::OrdinalIgnoreCase)) {
        return New-PlanCheck -Valid $false -Reason 'plan-hash-mismatch' -Computed $computed
    }
    New-PlanCheck -Valid $true -Reason $null -Computed $computed
}

function New-PlanVerdict {
    param([bool]$Ok, [string]$Reason, [string]$ItemId)
    [pscustomobject]@{ Ok = $Ok; Reason = $Reason; ItemId = $ItemId }
}

function Test-PlanItemExecutable {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)]$Plan,
        [Parameter(Mandatory)][string]$ItemId,
        [string[]]$ExtraDeny = @()
    )
    if ($Plan -is [string]) {
        try { $Plan = Import-CleanupPlan -Path $Plan }
        catch { return New-PlanVerdict -Ok $false -Reason 'unreadable' -ItemId $ItemId }
    }
    $check = Test-CleanupPlan -Plan $Plan
    if (-not $check.Valid) { return New-PlanVerdict -Ok $false -Reason $check.Reason -ItemId $ItemId }
    $item = @(Get-PlanField -Source $Plan -Name 'items') | Where-Object { $_.id -eq $ItemId } | Select-Object -First 1
    if ($null -eq $item) { return New-PlanVerdict -Ok $false -Reason 'item-not-in-plan' -ItemId $ItemId }
    if ($item.recovery -eq 'irrecoverable') {
        return New-PlanVerdict -Ok $false -Reason 'irrecoverable-not-supported' -ItemId $ItemId
    }
    if ($item.action -notin $script:PlanPathActions) { return New-PlanVerdict -Ok $true -Reason $null -ItemId $ItemId }
    $verdict = Test-DenyPath -Path ([string]$item.path) -ExtraDeny $ExtraDeny
    if ($verdict.Denied) { return New-PlanVerdict -Ok $false -Reason ('denied:' + $verdict.Reason) -ItemId $ItemId }
    $snapshot = Get-PathSnapshot -Path $verdict.Path
    if ($snapshot.State -eq 'absent') { return New-PlanVerdict -Ok $false -Reason 'item-missing' -ItemId $ItemId }
    if ($snapshot.State -ne 'present') { return New-PlanVerdict -Ok $false -Reason 'state-unknown' -ItemId $ItemId }
    if ([string]$snapshot.Kind -ne [string]$item.kind) { return New-PlanVerdict -Ok $false -Reason 'kind-changed' -ItemId $ItemId }
    if ([long]$snapshot.Bytes -ne [long]$item.bytes) { return New-PlanVerdict -Ok $false -Reason 'size-changed' -ItemId $ItemId }
    if ($snapshot.MtimeUtc -ne (ConvertTo-PlanTimestampString -Value $item.mtime_utc)) {
        return New-PlanVerdict -Ok $false -Reason 'mtime-changed' -ItemId $ItemId
    }
    New-PlanVerdict -Ok $true -Reason $null -ItemId $ItemId
}

function Assert-PlanItemUnchanged {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)]$Plan,
        [Parameter(Mandatory)][string]$ItemId,
        [string[]]$ExtraDeny = @()
    )
    $verdict = Test-PlanItemExecutable -Plan $Plan -ItemId $ItemId -ExtraDeny $ExtraDeny
    if (-not $verdict.Ok) {
        throw (New-Object System.InvalidOperationException("plan item refused: $($verdict.Reason): $ItemId"))
    }
    if ($Plan -is [string]) { $Plan = Import-CleanupPlan -Path $Plan }
    @(Get-PlanField -Source $Plan -Name 'items') | Where-Object { $_.id -eq $ItemId } | Select-Object -First 1
}
