if (-not (Get-Command -Name Test-DenyPath -ErrorAction SilentlyContinue)) {
    . (Join-Path $PSScriptRoot 'denycore.ps1')
}

$script:PlanVersion = 2
$script:PlanActions = @(
    'delete', 'move', 'empty-dir-delete', 'git-branch-delete', 'git-update-ref-delete', 'git-push-delete',
    'docker-rmi', 'docker-volume-rm', 'docker-builder-prune', 'registry-delete', 'task-delete'
)
$script:PlanPathActions = @('delete', 'move', 'empty-dir-delete')
$script:PlanRecoveries = @('regenerable', 'recoverable', 'quarantine', 'irrecoverable')
$script:PlanDecisions = @('approved', 'rejected', 'pending')
$script:PlanEvidenceStates = @('ok', 'unknown')
$script:PlanItemFields = @(
    'id', 'path', 'kind', 'action', 'bytes', 'mtime_utc', 'recovery',
    'catalog_id', 'rule', 'backup', 'destination', 'approved_identity',
    'decision', 'decided_by', 'decided_utc', 'evidence_state',
    'links_inside', 'secret_shaped', 'protected_count', 'unverifiable'
)
$script:PlanTopFields = @('version', 'created_utc', 'hashes', 'frozen_list_sha256', 'items', 'plan_sha256')
$script:PlanHashFields = @('code_sha256', 'config_sha256', 'catalog_sha256')
$script:MaxPlanItems = 50000
$script:PlanScriptsRoot = $PSScriptRoot
$script:ProvenanceCodeFiles = @(
    'denycore.ps1', 'denycore.json', 'plan.ps1', 'cleanup_helpers.ps1',
    'quarantine.ps1', 'measure.ps1', 'execution_log.ps1', 'executors.ps1',
    'run_batch.ps1', 'batch_monitor.ps1', 'host_health.ps1', 'hh_tasks.ps1',
    'hh_aimemory.ps1', 'hh_profile.ps1', 'hh_startup.ps1', 'hh_storebg.ps1',
    'hh_onedrive.ps1', 'hh_driveletters.ps1', 'hh_tempgrowth.ps1', 'hh_extracaches.ps1'
)
$script:ProvenanceCodeExtensions = @('.ps1', '.py', '.json')
$script:SyncRootVariables = @('OneDrive', 'OneDriveConsumer', 'OneDriveCommercial')
$script:PlanHashHook = $null
$script:PlanValidationCache = @{}
$script:PlanValidationCacheLimit = 8
$script:SnapshotMaxEntriesDefault = 200000
$script:SnapshotMaxEntriesFloor = 1000
$script:SnapshotMaxEntriesCeiling = 1000000
$script:SnapshotBudgetDefault = 600
$script:SnapshotBudgetFloor = 10
$script:SnapshotBudgetCeiling = 7200
$script:BackupMaxLength = 200
$script:BackupMinVisible = 3
$script:BackupDenyWords = @('none', 'null', 'n/a', '-', 'no', 'nil', 'false', '0')
$script:ConfirmerMaxLength = 120
$script:ConfirmerMinVisible = 3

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
        $pairs = New-Object 'System.Collections.Generic.Dictionary[string,object]' -ArgumentList ([System.StringComparer]::Ordinal)
        $nameList = New-Object 'System.Collections.Generic.List[string]'
        if ($Value -is [System.Collections.IDictionary]) {
            foreach ($entry in $Value.GetEnumerator()) {
                $entryName = [string]$entry.Key
                if (-not $pairs.ContainsKey($entryName)) { $nameList.Add($entryName) }
                $pairs[$entryName] = $entry.Value
            }
        }
        else {
            foreach ($property in $Value.PSObject.Properties) {
                if (-not $pairs.ContainsKey($property.Name)) { $nameList.Add($property.Name) }
                $pairs[$property.Name] = $property.Value
            }
        }
        $names = $nameList.ToArray()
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

function ConvertTo-CanonicalUtc {
    param($Value)
    if ($null -eq $Value) { return $null }
    if ($Value -is [datetime]) { return Format-PlanTimestamp -Value $Value }
    $text = [string]$Value
    if ($text -cnotmatch '^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,7})?Z$') { return $null }
    $parsed = [datetime]::MinValue
    $styles = [System.Globalization.DateTimeStyles]::AdjustToUniversal -bor [System.Globalization.DateTimeStyles]::AssumeUniversal
    if (-not [datetime]::TryParse($text, [System.Globalization.CultureInfo]::InvariantCulture, $styles, [ref]$parsed)) { return $null }
    Format-PlanTimestamp -Value $parsed
}

function Get-NormalizedTextSha256 {
    param([Parameter(Mandatory)][string[]]$Paths)
    $builder = New-Object System.Text.StringBuilder
    $encoding = New-Object System.Text.UTF8Encoding($false)
    foreach ($file in $Paths) {
        $text = [System.IO.File]::ReadAllText($file, $encoding)
        [void]$builder.Append($text.Replace("`r`n", "`n"))
    }
    Get-StringSha256 -Text $builder.ToString()
}

function Get-CurrentProvenanceHashes {
    [CmdletBinding()]
    param(
        [string]$ScriptsRoot = $script:PlanScriptsRoot,
        [Parameter(Mandatory)][string]$ConfigPath,
        [Parameter(Mandatory)][string]$CatalogPath
    )
    $names = New-Object 'System.Collections.Generic.HashSet[string]' -ArgumentList ([System.StringComparer]::OrdinalIgnoreCase)
    foreach ($name in $script:ProvenanceCodeFiles) { [void]$names.Add($name) }
    foreach ($file in [System.IO.Directory]::GetFiles($ScriptsRoot)) {
        $leaf = [System.IO.Path]::GetFileName($file)
        if ([System.IO.Path]::GetExtension($leaf).ToLowerInvariant() -in $script:ProvenanceCodeExtensions) { [void]$names.Add($leaf) }
    }
    $ordered = [string[]]@($names)
    [System.Array]::Sort($ordered, [System.StringComparer]::Ordinal)
    $codeFiles = foreach ($name in $ordered) { Join-Path $ScriptsRoot $name }
    [ordered]@{
        code    = Get-NormalizedTextSha256 -Paths @($codeFiles)
        config  = Get-NormalizedTextSha256 -Paths @($ConfigPath)
        catalog = Get-NormalizedTextSha256 -Paths @($CatalogPath)
    }
}

function Get-EvidenceState {
    param([AllowNull()]$CollectorResult)
    $resolved = Resolve-CollectorResult -Result $CollectorResult
    if ($resolved.Status -eq 'unknown') { return 'unknown' }
    'ok'
}

function Resolve-ApprovedIdentity {
    param([string]$Action, $Identity)
    $text = ConvertTo-PlanTimestampString -Value $Identity
    if ([string]::IsNullOrWhiteSpace($text)) {
        return [pscustomobject]@{ Problem = 'identity-missing'; Value = $null; Pinned = $false }
    }
    $valid = $false
    $pinned = $true
    $value = $text
    $volumeName = '[A-Za-z0-9][A-Za-z0-9_.-]{0,254}'
    $registryKey = '(HKCU|HKLM|HKCR|HKU|HKCC|HKEY_CURRENT_USER|HKEY_LOCAL_MACHINE|HKEY_CLASSES_ROOT|HKEY_USERS|HKEY_CURRENT_CONFIG):?\\[^\\\x00-\x1f*?"<>|][^\x00-\x1f*?"<>|]*'
    if ($Action -eq 'docker-rmi') {
        $valid = $text -cmatch '^sha256:[0-9a-f]{64}$'
    }
    elseif ($Action -eq 'docker-volume-rm') {
        if ($text -cmatch ('^' + $volumeName + '$')) { $valid = $true; $pinned = $false }
        elseif ($text -cmatch ('^(' + $volumeName + ')\|(.+)$')) {
            $created = ConvertTo-CanonicalUtc -Value $Matches[2]
            if ($null -ne $created) { $valid = $true; $value = $Matches[1] + '|' + $created }
        }
    }
    elseif ($Action -in @('git-branch-delete', 'git-update-ref-delete', 'git-push-delete')) {
        $valid = $text -cmatch '^([0-9a-f]{40}|[0-9a-f]{64})$'
    }
    elseif ($Action -eq 'registry-delete') {
        if ($text -match ('^' + $registryKey + '$')) { $valid = $true; $pinned = $false }
        elseif ($text -match ('^(' + $registryKey + ')\|([0-9a-fA-F]{64})$')) { $valid = $true; $value = $Matches[1] + '|' + $Matches[$Matches.Count - 1].ToLowerInvariant() }
    }
    elseif ($Action -eq 'docker-builder-prune') {
        $canonical = ConvertTo-CanonicalUtc -Value $text
        if ($null -ne $canonical) { $valid = $true; $value = $canonical }
    }
    elseif ($Action -eq 'task-delete') {
        if ($text -match '^[0-9a-fA-F]{64}$') { $valid = $true; $value = $text.ToLowerInvariant() }
    }
    if (-not $valid) { return [pscustomobject]@{ Problem = 'identity-invalid'; Value = $null; Pinned = $false } }
    [pscustomobject]@{ Problem = $null; Value = $value; Pinned = $pinned }
}

function Get-RegistryExportSha256 {
    param([Parameter(Mandatory)][string]$Text)
    Get-StringSha256 -Text ($Text.Replace("`r`n", "`n"))
}

function Get-TaskXmlSha256 {
    param([Parameter(Mandatory)][string]$Text)
    Get-StringSha256 -Text ($Text.Replace("`r`n", "`n"))
}

function ConvertTo-RegistryKeyToken {
    param([string]$Key)
    $token = $Key.Trim().Replace('/', '\')
    $aliases = [ordered]@{
        'HKEY_CURRENT_USER' = 'HKCU'; 'HKEY_LOCAL_MACHINE' = 'HKLM'; 'HKEY_CLASSES_ROOT' = 'HKCR'
        'HKEY_USERS' = 'HKU'; 'HKEY_CURRENT_CONFIG' = 'HKCC'
    }
    foreach ($long in $aliases.Keys) {
        if ($token.StartsWith($long, [System.StringComparison]::OrdinalIgnoreCase)) { $token = $aliases[$long] + $token.Substring($long.Length); break }
    }
    $token = $token -replace '^([A-Za-z]+):', '$1'
    $token.TrimEnd('\').ToLowerInvariant()
}

function Get-IdentityPart {
    param($Source, [string[]]$Names)
    foreach ($name in $Names) {
        $value = Get-PlanField -Source $Source -Name $name
        if ($value -is [datetime]) { return Format-PlanTimestamp -Value $value }
        if ($null -ne $value -and -not [string]::IsNullOrWhiteSpace([string]$value)) { return [string]$value }
    }
    return $null
}

function Test-PlanItemIdentity {
    [CmdletBinding()]
    param([Parameter(Mandatory)]$Item, [Parameter(Mandatory)][AllowNull()]$CurrentIdentity)
    $result = { param($Ok, $Reason, $Pinned, $Approved, $Current) [pscustomobject]@{ Ok = $Ok; Reason = $Reason; Pinned = $Pinned; ApprovedSha256 = $Approved; CurrentSha256 = $Current } }
    $action = [string](Get-PlanField -Source $Item -Name 'action')
    if ($action -notin $script:PlanActions -or $action -in $script:PlanPathActions) { return & $result $false 'identity-not-applicable' $false $null $null }
    $resolved = Resolve-ApprovedIdentity -Action $action -Identity (Get-PlanField -Source $Item -Name 'approved_identity')
    if ($null -ne $resolved.Problem) { return & $result $false $resolved.Problem $false $null $null }
    if (-not $resolved.Pinned) { return & $result $false 'identity-not-pinned' $false $null $null }
    $approvedParts = [ordered]@{}
    $currentParts = [ordered]@{}
    $isText = $null -ne $CurrentIdentity -and $CurrentIdentity -isnot [System.Collections.IDictionary] -and $CurrentIdentity -isnot [System.Management.Automation.PSCustomObject]
    if ($isText -and $CurrentIdentity -is [datetime]) { $CurrentIdentity = Format-PlanTimestamp -Value $CurrentIdentity }
    if ($null -eq $CurrentIdentity -or ($isText -and [string]::IsNullOrWhiteSpace([string]$CurrentIdentity))) { return & $result $false 'identity-unavailable' $true $null $null }
    switch ($action) {
        'docker-rmi' {
            $approvedParts.id = $resolved.Value
            $currentParts.id = if ($isText) { [string]$CurrentIdentity } else { Get-IdentityPart -Source $CurrentIdentity -Names @('id', 'Id') }
        }
        'docker-volume-rm' {
            $pair = $resolved.Value.Split([char]'|', 2)
            $approvedParts.name = $pair[0]
            $approvedParts.created = $pair[1]
            if (-not $isText) {
                $currentParts.name = Get-IdentityPart -Source $CurrentIdentity -Names @('name', 'Name')
                $created = Get-IdentityPart -Source $CurrentIdentity -Names @('created', 'Created', 'CreatedAt')
                if ($null -ne $created) { $currentParts.created = ConvertTo-CanonicalUtc -Value $created }
            }
        }
        'registry-delete' {
            $pair = $resolved.Value.Split([char]'|', 2)
            $approvedParts.key = ConvertTo-RegistryKeyToken -Key $pair[0]
            $approvedParts.export_sha256 = $pair[1]
            if (-not $isText) {
                $key = Get-IdentityPart -Source $CurrentIdentity -Names @('key', 'Key')
                if ($null -ne $key) { $currentParts.key = ConvertTo-RegistryKeyToken -Key $key }
                $export = Get-IdentityPart -Source $CurrentIdentity -Names @('export_sha256')
                if ($null -eq $export) {
                    $exportText = Get-PlanField -Source $CurrentIdentity -Name 'export'
                    if ($null -ne $exportText) { $export = Get-RegistryExportSha256 -Text ([string]$exportText) }
                }
                if ($null -ne $export) { $currentParts.export_sha256 = $export.ToLowerInvariant() }
            }
        }
        'task-delete' {
            $approvedParts.xml_sha256 = $resolved.Value
            $xmlSha = $null
            if ($isText) { $xmlSha = [string]$CurrentIdentity }
            else {
                $xmlSha = Get-IdentityPart -Source $CurrentIdentity -Names @('xml_sha256')
                if ($null -eq $xmlSha) {
                    $xmlText = Get-PlanField -Source $CurrentIdentity -Name 'xml'
                    if ($null -ne $xmlText) { $xmlSha = Get-TaskXmlSha256 -Text ([string]$xmlText) }
                }
            }
            if ($null -ne $xmlSha) { $currentParts.xml_sha256 = ([string]$xmlSha).Trim().ToLowerInvariant() }
        }
        'docker-builder-prune' {
            $approvedParts.cutoff = $resolved.Value
            $cutoff = if ($isText) { [string]$CurrentIdentity } else { Get-IdentityPart -Source $CurrentIdentity -Names @('cutoff', 'Cutoff') }
            if ($null -ne $cutoff) { $currentParts.cutoff = ConvertTo-CanonicalUtc -Value $cutoff }
        }
        default {
            $approvedParts.oid = $resolved.Value
            $oid = if ($isText) { [string]$CurrentIdentity } else { Get-IdentityPart -Source $CurrentIdentity -Names @('oid', 'Oid') }
            if ($null -ne $oid) { $currentParts.oid = $oid.ToLowerInvariant() }
        }
    }
    foreach ($name in @($approvedParts.Keys)) {
        if ($null -eq $currentParts[$name] -or [string]::IsNullOrWhiteSpace([string]$currentParts[$name])) { return & $result $false 'identity-unavailable' $true $null $null }
    }
    $approvedHash = Get-StringSha256 -Text (ConvertTo-CanonicalJson -Value ([ordered]@{ action = $action; parts = $approvedParts }))
    $currentSubset = [ordered]@{}
    foreach ($name in @($approvedParts.Keys)) { $currentSubset[$name] = $currentParts[$name] }
    $currentHash = Get-StringSha256 -Text (ConvertTo-CanonicalJson -Value ([ordered]@{ action = $action; parts = $currentSubset }))
    if (-not $approvedHash.Equals($currentHash, [System.StringComparison]::Ordinal)) { return & $result $false 'identity-changed' $true $approvedHash $currentHash }
    & $result $true $null $true $approvedHash $currentHash
}

function Get-RuleTokens {
    param([string]$Rule)
    @(([string]$Rule) -split '[,;\s]+' | Where-Object { $_ })
}

function Test-RuleToken {
    param([string]$Rule, [string]$Token)
    (Get-RuleTokens -Rule $Rule) -ccontains $Token
}

function Get-BoundAcceptance {
    param([string]$Rule, [string]$Prefix)
    $found = $null
    $problem = $false
    $lead = $Prefix + ':'
    foreach ($token in (Get-RuleTokens -Rule $Rule)) {
        if (-not $token.StartsWith($lead, [System.StringComparison]::Ordinal)) { continue }
        $value = $token.Substring($lead.Length)
        if ($value -cnotmatch '^[0-9a-f]{64}$') { $problem = $true; continue }
        if ($null -ne $found -and $found -cne $value) { $problem = $true }
        $found = $value
    }
    [pscustomobject]@{
        Present = ($problem -or $null -ne $found)
        Valid   = (-not $problem -and $null -ne $found)
        Sha256  = $found
    }
}

function Test-BoundSetMatches {
    param($Bound, [int]$Count, $Live)
    if (-not $Bound.Valid -or $Count -le 0) { return $false }
    $liveText = [string]$Live
    if ($liveText -cnotmatch '^[0-9a-f]{64}$') { return $false }
    $liveText.Equals([string]$Bound.Sha256, [System.StringComparison]::Ordinal)
}

function Get-DescendantRefusal {
    param($Snapshot, [string]$Rule)
    if ([string](Get-PlanField -Source $Snapshot -Name 'Kind') -ne 'directory') { return $null }
    if ([int](Get-PlanField -Source $Snapshot -Name 'Unverifiable') -gt 0) { return 'unverifiable-descendants' }
    $linksUnlinked = Test-RuleToken -Rule $Rule -Token 'links-unlinked'
    $secretsBound = Get-BoundAcceptance -Rule $Rule -Prefix 'secrets-accepted'
    $devBound = Get-BoundAcceptance -Rule $Rule -Prefix 'devtree-accepted'
    $gitBound = Get-BoundAcceptance -Rule $Rule -Prefix 'gitdirs-accepted'
    $gitDirs = [int](Get-PlanField -Source $Snapshot -Name 'GitDirCount')
    $secrets = [int](Get-PlanField -Source $Snapshot -Name 'SecretShaped')
    $links = [int](Get-PlanField -Source $Snapshot -Name 'LinksInside')
    $hard = [int](Get-PlanField -Source $Snapshot -Name 'ProtectedHardCount')
    $soft = [int](Get-PlanField -Source $Snapshot -Name 'DevTreeCount')
    if ($secretsBound.Present) {
        if (-not (Test-BoundSetMatches -Bound $secretsBound -Count $secrets -Live (Get-PlanField -Source $Snapshot -Name 'SecretSetSha256'))) { return 'secrets-set-changed' }
    }
    elseif ($secrets -gt 0) { return 'secret-named-descendants' }
    if ($links -gt 0 -and -not $linksUnlinked) { return 'links-not-unlinked' }
    if ($hard -gt 0) { return 'protected-descendants' }
    if ($devBound.Present) {
        if (-not (Test-BoundSetMatches -Bound $devBound -Count $soft -Live (Get-PlanField -Source $Snapshot -Name 'DevTreeSetSha256'))) { return 'devtree-set-changed' }
    }
    elseif ($soft -gt 0) { return 'protected-descendants' }
    if ($gitBound.Present) {
        if (-not (Test-BoundSetMatches -Bound $gitBound -Count $gitDirs -Live (Get-PlanField -Source $Snapshot -Name 'GitDirSetSha256'))) { return 'gitdirs-set-changed' }
    }
    elseif ($gitDirs -gt 0) { return 'protected-descendants' }
    $allowed = 0
    if ($secretsBound.Present) { $allowed += $secrets }
    if ($linksUnlinked) { $allowed += $links }
    if ($devBound.Present) { $allowed += $soft }
    if ($gitBound.Present) { $allowed += $gitDirs }
    if ([int](Get-PlanField -Source $Snapshot -Name 'ProtectedCount') -gt $allowed) { return 'protected-descendants' }
    return $null
}

function Get-RepositoryRefusal {
    param($Snapshot, $Backup)
    if ([string](Get-PlanField -Source $Snapshot -Name 'Kind') -ne 'directory') { return $null }
    if ((Get-PlanField -Source $Snapshot -Name 'RootIsRepository') -ne $true) { return $null }
    if (-not (Test-BackupValue -Backup $Backup)) { return 'repository-needs-backup' }
    return $null
}

function Test-BackupValue {
    param($Backup)
    if ($Backup -isnot [string]) { return $false }
    $clean = ([regex]::Replace($Backup, '[\p{Cc}\p{Cf}]', '')).Trim()
    if ($clean.Length -gt $script:BackupMaxLength) { return $false }
    if (([regex]::Replace($clean, '\s', '')).Length -lt $script:BackupMinVisible) { return $false }
    $word = $clean.TrimEnd([char[]]'.,;:!?').Trim().ToLowerInvariant()
    if ($word -in $script:BackupDenyWords) { return $false }
    return $true
}

function Get-IrrecoverableRefusal {
    param([string]$Action, [string]$Rule, [string]$ConfirmedBy)
    if ($Action -notin @('delete', 'empty-dir-delete')) { return 'irrecoverable-not-supported' }
    if (-not (Test-RuleToken -Rule $Rule -Token 'irrecoverable-accepted')) { return 'irrecoverable-not-confirmed' }
    Get-ConfirmerProblem -Text $ConfirmedBy
}

function Get-DefaultSyncRoots {
    $roots = New-Object 'System.Collections.Generic.List[string]'
    foreach ($name in $script:SyncRootVariables) {
        $value = [System.Environment]::GetEnvironmentVariable($name)
        if (-not [string]::IsNullOrWhiteSpace($value)) { $roots.Add($value) }
    }
    $roots.ToArray()
}

function Resolve-SyncRoots {
    param([string[]]$Roots)
    $resolved = New-Object 'System.Collections.Generic.List[string]'
    foreach ($root in @($Roots)) {
        if ([string]::IsNullOrWhiteSpace($root)) { continue }
        $normalized = ConvertTo-DenyPath -Path $root
        if (-not $normalized.Ok) { throw "sync-root-invalid: $root" }
        $resolved.Add((Resolve-DenyLongPath -Path $normalized.Path))
    }
    $resolved.ToArray()
}

function Get-DestinationRefusal {
    param([string]$Destination, [string[]]$ExtraDeny = @(), [string[]]$SyncRoots = @())
    if ([string]::IsNullOrWhiteSpace($Destination)) {
        return [pscustomobject]@{ Reason = 'destination-missing'; Path = $null }
    }
    $verdict = Test-DenyPath -Path $Destination -ExtraDeny $ExtraDeny
    if ($verdict.Denied) {
        return [pscustomobject]@{ Reason = ('destination-denied:' + $verdict.Reason); Path = $null }
    }
    foreach ($root in @($SyncRoots)) {
        if (Test-PathBoundaryPrefix -Path $verdict.Path -Prefix $root) {
            return [pscustomobject]@{ Reason = 'destination-synced'; Path = $verdict.Path }
        }
    }
    [pscustomobject]@{ Reason = $null; Path = $verdict.Path }
}

function Get-PlanHash {
    param([Parameter(Mandatory)]$Plan)
    if ($null -ne $script:PlanHashHook) { & $script:PlanHashHook }
    $copy = [ordered]@{}
    if ($Plan -is [System.Collections.IDictionary]) {
        foreach ($entry in $Plan.GetEnumerator()) {
            if ([string]$entry.Key -cne 'plan_sha256') { $copy[[string]$entry.Key] = $entry.Value }
        }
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
    if ($Source -is [System.Collections.IDictionary]) { return @($Source.GetEnumerator() | ForEach-Object { [string]$_.Key }) }
    return @($Source.PSObject.Properties | ForEach-Object { $_.Name })
}

function Get-SnapshotConfigValue {
    param([string]$Name)
    if (-not (Get-Command -Name Get-MaintenanceConfig -ErrorAction SilentlyContinue)) { return $null }
    $config = $null
    try { $config = Get-MaintenanceConfig } catch { return $null }
    if ($null -eq $config) { return $null }
    $property = $config.PSObject.Properties[$Name]
    if ($null -eq $property) { return $null }
    $property.Value
}

function Get-SnapshotMaxEntries {
    $fallback = $script:SnapshotMaxEntriesDefault
    $value = Get-SnapshotConfigValue -Name 'snapshot_max_entries'
    if (-not ($value -is [int] -or $value -is [long])) { return $fallback }
    if ($value -lt $script:SnapshotMaxEntriesFloor -or $value -gt $script:SnapshotMaxEntriesCeiling) { return $fallback }
    [int]$value
}

function Get-SnapshotBudgetSeconds {
    $fallback = $script:SnapshotBudgetDefault
    $value = Get-SnapshotConfigValue -Name 'snapshot_budget_seconds'
    if (-not ($value -is [int] -or $value -is [long] -or $value -is [double] -or $value -is [decimal])) { return $fallback }
    $number = [double]$value
    if ([double]::IsNaN($number) -or $number -lt $script:SnapshotBudgetFloor -or $number -gt $script:SnapshotBudgetCeiling) { return $fallback }
    $number
}

function ConvertTo-ConfirmerText {
    param([string]$Text)
    if ($null -eq $Text) { return '' }
    ([regex]::Replace($Text, '[\p{Cc}\p{Cf}]', '')).Trim()
}

function Get-ConfirmerProblem {
    param([string]$Text)
    $clean = ConvertTo-ConfirmerText -Text $Text
    if ($clean.Length -eq 0) { return 'irrecoverable-not-confirmed' }
    if ($clean.Length -gt $script:ConfirmerMaxLength) { return 'irrecoverable-confirmer-invalid' }
    if (([regex]::Replace($clean, '\s', '')).Length -lt $script:ConfirmerMinVisible) { return 'irrecoverable-confirmer-invalid' }
    return $null
}

function Get-PathSnapshot {
    [CmdletBinding()]
    param([Parameter(Mandatory)][string]$Path, [string[]]$ExtraDeny = @())
    $snapshot = [pscustomobject]@{
        State              = 'unknown'
        Kind               = $null
        Bytes              = $null
        MtimeUtc           = $null
        Complete           = $false
        LinksInside        = 0
        SecretShaped       = 0
        ProtectedCount     = 0
        ProtectedHardCount = 0
        DevTreeCount       = 0
        SecretSetSha256    = $null
        DevTreeSetSha256   = $null
        GitDirCount        = 0
        GitDirSetSha256    = $null
        RootIsRepository   = $false
        SecretPaths        = @()
        DevTreePaths       = @()
        LinkPaths          = @()
        GitDirPaths        = @()
        Unverifiable       = 0
    }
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
        $tree = Get-TreeProfile -Path $Path -ExtraDeny $ExtraDeny -MaxEntries (Get-SnapshotMaxEntries) -BudgetSeconds (Get-SnapshotBudgetSeconds)
        $snapshot.Kind = 'directory'
        if ($tree.Reason -or $tree.Truncated) {
            $snapshot.State = 'unknown'
            return $snapshot
        }
        $newest = $root.LastWriteTimeUtc
        if ($null -ne $tree.NewestWriteUtc -and ([datetime]$tree.NewestWriteUtc) -gt $newest) { $newest = [datetime]$tree.NewestWriteUtc }
        $snapshot.Bytes = [long]$tree.Bytes
        $snapshot.MtimeUtc = Format-PlanTimestamp -Value $newest
        $snapshot.LinksInside = [int]$tree.LinksInside
        $snapshot.SecretShaped = [int]$tree.SecretShaped
        $snapshot.ProtectedCount = [int]$tree.ProtectedCount
        $snapshot.ProtectedHardCount = [int]$tree.ProtectedHardCount
        $snapshot.DevTreeCount = [int]$tree.DevTreeCount
        $snapshot.SecretSetSha256 = $tree.SecretSetSha256
        $snapshot.DevTreeSetSha256 = $tree.DevTreeSetSha256
        $snapshot.SecretPaths = @($tree.SecretPaths)
        $snapshot.DevTreePaths = @($tree.DevTreePaths)
        $snapshot.LinkPaths = @($tree.LinkPaths)
        $snapshot.GitDirPaths = @($tree.GitDirPaths)
        $snapshot.GitDirCount = [int]$tree.GitDirCount
        $snapshot.GitDirSetSha256 = $tree.GitDirSetSha256
        $snapshot.RootIsRepository = [bool]$tree.RootIsRepository
        $snapshot.Unverifiable = [int]$tree.Unverifiable
        $snapshot.Complete = ($snapshot.Unverifiable -eq 0)
        $snapshot.State = 'present'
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

function Get-OwnerAcceptanceEvidence {
    [CmdletBinding()]
    param([Parameter(Mandatory)][string]$Path, [string[]]$ExtraDeny = @())
    $tree = Get-TreeProfile -Path $Path -ExtraDeny $ExtraDeny -MaxEntries (Get-SnapshotMaxEntries) -BudgetSeconds (Get-SnapshotBudgetSeconds)
    $complete = -not $tree.Reason -and -not $tree.Truncated -and [int]$tree.Unverifiable -eq 0
    $tokens = New-Object 'System.Collections.Generic.List[string]'
    if ($complete -and $null -ne $tree.SecretSetSha256) { $tokens.Add('secrets-accepted:' + $tree.SecretSetSha256) }
    if ($complete -and $null -ne $tree.DevTreeSetSha256) { $tokens.Add('devtree-accepted:' + $tree.DevTreeSetSha256) }
    if ($complete -and $null -ne $tree.GitDirSetSha256) { $tokens.Add('gitdirs-accepted:' + $tree.GitDirSetSha256) }
    [pscustomobject]@{
        GitDirCount        = [int]$tree.GitDirCount
        GitDirPaths        = @($tree.GitDirPaths)
        GitDirSetSha256    = $tree.GitDirSetSha256
        RootIsRepository   = [bool]$tree.RootIsRepository
        Root               = $tree.Root
        Complete           = $complete
        Reason             = [string]$tree.Reason
        Truncated          = [bool]$tree.Truncated
        Unverifiable       = [int]$tree.Unverifiable
        SecretShaped       = [int]$tree.SecretShaped
        SecretPaths        = @($tree.SecretPaths)
        SecretSetSha256    = $tree.SecretSetSha256
        DevTreeCount       = [int]$tree.DevTreeCount
        DevTreePaths       = @($tree.DevTreePaths)
        DevTreeSetSha256   = $tree.DevTreeSetSha256
        LinksInside        = [int]$tree.LinksInside
        ProtectedHardCount = [int]$tree.ProtectedHardCount
        ProtectedCount     = [int]$tree.ProtectedCount
        Acceptable         = ($complete -and [int]$tree.ProtectedHardCount -eq 0)
        Tokens             = $tokens.ToArray()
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

function Assert-RequiredSha256 {
    param([string]$Value, [string]$Name)
    if ([string]::IsNullOrEmpty($Value)) { throw "sha256 required for ${Name}" }
    Assert-OptionalSha256 -Value $Value -Name $Name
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
        [string]$FrozenListSha256,
        [switch]$RequireFrozenList,
        [datetime]$CreatedUtc = [datetime]::UtcNow,
        [string[]]$ExtraDeny = @(),
        [string[]]$SyncRoots,
        [int]$MaxPlanItems = $script:MaxPlanItems,
        [switch]$Force
    )
    $codeHash = Assert-RequiredSha256 -Value $CodeSha256 -Name 'code'
    $configHash = Assert-RequiredSha256 -Value $ConfigSha256 -Name 'config'
    $catalogHash = Assert-RequiredSha256 -Value $CatalogSha256 -Name 'catalog'
    $frozenHash = Assert-OptionalSha256 -Value $FrozenListSha256 -Name 'frozen list'
    if ($RequireFrozenList -and $null -eq $frozenHash) { throw 'sha256 required for frozen list' }
    if (@($Items).Count -gt $MaxPlanItems) { throw "too-many-items: $(@($Items).Count) exceeds $MaxPlanItems" }
    if (-not $PSBoundParameters.ContainsKey('SyncRoots')) { $SyncRoots = Get-DefaultSyncRoots }
    $resolvedSyncRoots = @(Resolve-SyncRoots -Roots $SyncRoots)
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
        $rule = Get-PlanField -Source $raw -Name 'rule'
        $identity = Get-PlanField -Source $raw -Name 'approved_identity'

        $decision = [string](Get-PlanField -Source $raw -Name 'decision')
        if ([string]::IsNullOrWhiteSpace($decision)) { $decision = 'pending' }
        if ($decision -cnotin $script:PlanDecisions) { throw "invalid decision ($decision): item $id" }
        $decidedBy = Get-PlanField -Source $raw -Name 'decided_by'
        $decidedRaw = Get-PlanField -Source $raw -Name 'decided_utc'
        $decidedUtc = $null
        if ($null -ne $decidedRaw -and -not [string]::IsNullOrWhiteSpace([string]$decidedRaw)) {
            $decidedUtc = ConvertTo-CanonicalUtc -Value $decidedRaw
            if ($null -eq $decidedUtc) { throw "invalid decided_utc: item $id" }
        }
        if ($decision -ceq 'approved') {
            if ([string]::IsNullOrWhiteSpace([string]$decidedBy)) { throw "approved item without decided_by: $id" }
            if ($null -eq $decidedUtc) { throw "approved item without decided_utc: $id" }
        }

        $evidence = [string](Get-PlanField -Source $raw -Name 'evidence_state')
        if ($evidence -cne 'ok') {
            if ([string]::IsNullOrWhiteSpace($evidence) -or $evidence -ceq 'unknown') { throw "evidence-unknown: item $id" }
            throw "evidence-invalid: item $id"
        }

        $linksInside = $null
        $secretShaped = $null
        $protectedCount = $null
        $unverifiable = $null
        if ($action -in $script:PlanPathActions) {
            $verdict = Test-DenyPath -Path $itemPath -ExtraDeny $ExtraDeny
            if ($verdict.Denied) { throw "denied path ($($verdict.Reason)): item $id" }
            $itemPath = $verdict.Path
            $pathState = Get-PathState -Path $itemPath
            if ($pathState -ne 'present') { throw "item not present or not verifiable ($pathState): $id" }
            $canonical = Get-CanonicalPath -Path $itemPath
            if (-not $canonical.Ok) { throw "item not present or not verifiable ($($canonical.Reason)): $id" }
            $canonicalVerdict = Test-DenyPath -Path $canonical.Path -ExtraDeny $ExtraDeny
            if ($canonicalVerdict.Denied) { throw "denied path ($($canonicalVerdict.Reason)): item $id" }
            $itemPath = $canonical.Path
            $snapshot = Get-PathSnapshot -Path $itemPath -ExtraDeny $ExtraDeny
            if ($snapshot.State -ne 'present') { throw "item not present or not verifiable ($($snapshot.State)): $id" }
            if (Get-Command -Name Get-DeleteDenial -ErrorAction SilentlyContinue) {
                $configDenial = Get-DeleteDenial -Path $itemPath -IsLink ($snapshot.Kind -eq 'link')
                if ($null -ne $configDenial) { throw "denied path ($configDenial): item $id" }
            }
            $refusal = Get-DescendantRefusal -Snapshot $snapshot -Rule ([string]$rule)
            if ($null -ne $refusal) { throw "${refusal}: item $id" }
            $repository = Get-RepositoryRefusal -Snapshot $snapshot -Backup (Get-PlanField -Source $raw -Name 'backup')
            if ($null -ne $repository) { throw "${repository}: item $id" }
            $kind = $snapshot.Kind
            $bytes = $snapshot.Bytes
            $mtime = $snapshot.MtimeUtc
            $linksInside = $snapshot.LinksInside
            $secretShaped = $snapshot.SecretShaped
            $protectedCount = $snapshot.ProtectedCount
            $unverifiable = $snapshot.Unverifiable
            if ($action -eq 'empty-dir-delete') {
                if ($kind -ne 'directory') { throw "empty-dir-delete needs a directory: item $id" }
                if ((Get-DirectoryEmptyState -Path $itemPath) -ne 'empty') { throw "dir-not-empty: item $id" }
            }
            if ($action -eq 'move') {
                if ([string]::IsNullOrWhiteSpace([string]$destination)) { throw "move item without destination: $id" }
                $target = Get-DestinationRefusal -Destination ([string]$destination) -ExtraDeny $ExtraDeny -SyncRoots $resolvedSyncRoots
                if ($null -ne $target.Reason) { throw "$($target.Reason): item $id" }
                $destination = $target.Path
            }
        }
        else {
            if ($null -ne $bytes) { $bytes = [long]$bytes }
            $resolvedIdentity = Resolve-ApprovedIdentity -Action $action -Identity $identity
            if ($null -ne $resolvedIdentity.Problem) { throw "$($resolvedIdentity.Problem): item $id" }
            $identity = $resolvedIdentity.Value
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
                rule              = $rule
                backup            = Get-PlanField -Source $raw -Name 'backup'
                destination       = $destination
                approved_identity = $identity
                decision          = $decision
                decided_by        = $decidedBy
                decided_utc       = $decidedUtc
                evidence_state    = 'ok'
                links_inside      = $linksInside
                secret_shaped     = $secretShaped
                protected_count   = $protectedCount
                unverifiable      = $unverifiable
            })
    }
    $plan = [ordered]@{
        version            = $script:PlanVersion
        created_utc        = Format-PlanTimestamp -Value $CreatedUtc
        hashes             = [ordered]@{ code_sha256 = $codeHash; config_sha256 = $configHash; catalog_sha256 = $catalogHash }
        frozen_list_sha256 = $frozenHash
        items              = $built.ToArray()
    }
    $plan['plan_sha256'] = Get-PlanHash -Plan $plan
    $json = $plan | ConvertTo-Json -Depth 8
    [System.IO.File]::WriteAllText([System.IO.Path]::GetFullPath($Path), $json, (New-Object System.Text.UTF8Encoding($false)))
    $loaded = Import-CleanupPlan -Path $Path
    $check = Test-CleanupPlan -Plan $loaded -MaxPlanItems $MaxPlanItems
    if (-not $check.Valid) { throw "plan failed its own round trip: $($check.Reason)" }
    $loaded
}

function New-PlanCheck {
    param([bool]$Valid, [string]$Reason, [string]$Computed)
    [pscustomobject]@{ Valid = $Valid; Reason = $Reason; ComputedSha256 = $Computed }
}

function Test-CleanupPlanCore {
    param($Plan, [int]$MaxPlanItems = $script:MaxPlanItems)
    if ($null -eq $Plan) { return New-PlanCheck -Valid $false -Reason 'unreadable' -Computed $null }
    $topNames = @(Get-PlanFieldNames -Source $Plan)
    if ('version' -in $topNames) {
        $declaredVersion = 0
        if (-not [int]::TryParse([string](Get-PlanField -Source $Plan -Name 'version'), [ref]$declaredVersion) -or $declaredVersion -ne $script:PlanVersion) {
            return New-PlanCheck -Valid $false -Reason 'version-unsupported' -Computed $null
        }
    }
    foreach ($field in $script:PlanTopFields) {
        if ($field -notin $topNames) { return New-PlanCheck -Valid $false -Reason "missing-field:$field" -Computed $null }
    }
    foreach ($name in $topNames) {
        if ($name -notin $script:PlanTopFields) { return New-PlanCheck -Valid $false -Reason "unknown-field:$name" -Computed $null }
    }
    $hashes = Get-PlanField -Source $Plan -Name 'hashes'
    if ($null -eq $hashes) { return New-PlanCheck -Valid $false -Reason 'missing-field:hashes' -Computed $null }
    $hashNames = @(Get-PlanFieldNames -Source $hashes)
    foreach ($field in $script:PlanHashFields) {
        if ($field -notin $hashNames) { return New-PlanCheck -Valid $false -Reason "missing-field:hashes.$field" -Computed $null }
        if ([string](Get-PlanField -Source $hashes -Name $field) -notmatch '^[0-9A-Fa-f]{64}$') {
            return New-PlanCheck -Valid $false -Reason "hash-invalid:$field" -Computed $null
        }
    }
    $frozen = Get-PlanField -Source $Plan -Name 'frozen_list_sha256'
    if ($null -ne $frozen -and [string]$frozen -notmatch '^[0-9A-Fa-f]{64}$') {
        return New-PlanCheck -Valid $false -Reason 'hash-invalid:frozen_list_sha256' -Computed $null
    }
    $planItems = @(Get-PlanField -Source $Plan -Name 'items')
    if ($planItems.Count -gt $MaxPlanItems) { return New-PlanCheck -Valid $false -Reason 'too-many-items' -Computed $null }
    $seen = @{}
    foreach ($item in $planItems) {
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
        $decision = [string](Get-PlanField -Source $item -Name 'decision')
        if ($decision -cnotin $script:PlanDecisions) {
            return New-PlanCheck -Valid $false -Reason "item-invalid:${id}:decision" -Computed $null
        }
        if ($decision -ceq 'approved') {
            $decidedBy = [string](Get-PlanField -Source $item -Name 'decided_by')
            $decidedUtc = ConvertTo-CanonicalUtc -Value (Get-PlanField -Source $item -Name 'decided_utc')
            if ([string]::IsNullOrWhiteSpace($decidedBy) -or $null -eq $decidedUtc) {
                return New-PlanCheck -Valid $false -Reason "item-invalid:${id}:decided" -Computed $null
            }
        }
        if ([string](Get-PlanField -Source $item -Name 'evidence_state') -cnotin $script:PlanEvidenceStates) {
            return New-PlanCheck -Valid $false -Reason "item-invalid:${id}:evidence_state" -Computed $null
        }
    }
    $computed = Get-PlanHash -Plan $Plan
    $declared = [string](Get-PlanField -Source $Plan -Name 'plan_sha256')
    if (-not $computed.Equals($declared, [System.StringComparison]::OrdinalIgnoreCase)) {
        return New-PlanCheck -Valid $false -Reason 'plan-hash-mismatch' -Computed $computed
    }
    New-PlanCheck -Valid $true -Reason $null -Computed $computed
}

function Read-PlanFile {
    param([Parameter(Mandatory)][string]$Path)
    $full = [System.IO.Path]::GetFullPath($Path)
    $info = New-Object System.IO.FileInfo $full
    $bytes = [System.IO.File]::ReadAllBytes($full)
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try { $digest = (($sha.ComputeHash($bytes) | ForEach-Object { $_.ToString('x2') }) -join '') }
    finally { $sha.Dispose() }
    $text = (New-Object System.Text.UTF8Encoding($false)).GetString($bytes)
    if ($text.Length -gt 0 -and $text[0] -eq [char]0xFEFF) { $text = $text.Substring(1) }
    [pscustomobject]@{
        Key  = "$digest|$($bytes.Length)|$($info.LastWriteTimeUtc.Ticks)"
        Text = $text
    }
}

function Get-ValidatedPlan {
    param([Parameter(Mandatory)]$Plan, [int]$MaxPlanItems = $script:MaxPlanItems)
    $unreadable = [pscustomobject]@{
        Plan  = $null
        Check = (New-PlanCheck -Valid $false -Reason 'unreadable' -Computed $null)
        Index = @{}
    }
    $cacheKey = $null
    if ($Plan -is [string]) {
        try {
            $file = Read-PlanFile -Path $Plan
            $cacheKey = $file.Key + '|' + $MaxPlanItems
            if ($script:PlanValidationCache.ContainsKey($cacheKey)) { return $script:PlanValidationCache[$cacheKey] }
            $Plan = $file.Text | ConvertFrom-Json
        }
        catch { return $unreadable }
    }
    if ($null -eq $Plan) { return $unreadable }
    $objectKey = $null
    if ($null -eq $cacheKey) {
        $witness = Get-PlanWitness -Plan $Plan
        if ($null -ne $witness) {
            $objectKey = 'object|' + $witness + '|' + $MaxPlanItems
            if ($script:PlanValidationCache.ContainsKey($objectKey)) {
                $known = $script:PlanValidationCache[$objectKey]
                $knownIndex = @{}
                if ($known.Check.Valid) { $knownIndex = Get-PlanItemIndex -Plan $Plan }
                return [pscustomobject]@{ Plan = $Plan; Check = $known.Check; Index = $knownIndex }
            }
        }
    }
    $check = Test-CleanupPlanCore -Plan $Plan -MaxPlanItems $MaxPlanItems
    $index = @{}
    if ($check.Valid) { $index = Get-PlanItemIndex -Plan $Plan }
    $entry = [pscustomobject]@{ Plan = $Plan; Check = $check; Index = $index }
    if ($null -ne $cacheKey) {
        if ($script:PlanValidationCache.Count -ge $script:PlanValidationCacheLimit) { $script:PlanValidationCache = @{} }
        $script:PlanValidationCache[$cacheKey] = $entry
    }
    elseif ($null -ne $objectKey) {
        if ($script:PlanValidationCache.Count -ge $script:PlanValidationCacheLimit) { $script:PlanValidationCache = @{} }
        $script:PlanValidationCache[$objectKey] = [pscustomobject]@{ Check = $check }
    }
    $entry
}

function Get-PlanItemIndex {
    param([Parameter(Mandatory)]$Plan)
    $index = @{}
    foreach ($item in @(Get-PlanField -Source $Plan -Name 'items')) {
        if ($item -is [System.Management.Automation.PSCustomObject]) { $index[[string]$item.id] = $item }
        else { $index[[string](Get-PlanField -Source $item -Name 'id')] = $item }
    }
    $index
}

function Get-PlanWitness {
    param($Plan)
    try { return Get-StringSha256 -Text ([System.Management.Automation.PSSerializer]::Serialize($Plan, 10)) }
    catch { return $null }
}

function Test-CleanupPlan {
    [CmdletBinding()]
    param([Parameter(Mandatory)]$Plan, [int]$MaxPlanItems = $script:MaxPlanItems)
    (Get-ValidatedPlan -Plan $Plan -MaxPlanItems $MaxPlanItems).Check
}

function New-PlanVerdict {
    param([bool]$Ok, [string]$Reason, [string]$ItemId, $Snapshot = $null)
    [pscustomobject]@{ Ok = $Ok; Reason = $Reason; ItemId = $ItemId; Snapshot = $Snapshot }
}

function Get-PlanGateRefusal {
    param($Validated, [string]$ExpectedPlanSha256, [bool]$Stage5 = $false)
    if ($Stage5 -and [string]::IsNullOrWhiteSpace($ExpectedPlanSha256)) { return 'plan-sha-required' }
    if (-not [string]::IsNullOrWhiteSpace($ExpectedPlanSha256)) {
        $computed = [string]$Validated.Check.ComputedSha256
        if ($ExpectedPlanSha256 -notmatch '^[0-9A-Fa-f]{64}$' -or -not $computed.Equals($ExpectedPlanSha256, [System.StringComparison]::OrdinalIgnoreCase)) {
            return 'plan-sha-mismatch'
        }
    }
    foreach ($item in @(Get-PlanField -Source $Validated.Plan -Name 'items')) {
        $decision = [string](Get-PlanField -Source $item -Name 'decision')
        if ($decision -ceq 'pending') { return 'plan-has-pending' }
        if ($Stage5) {
            if ($decision -cne 'approved') { return 'plan-has-pending' }
            if ([string](Get-PlanField -Source $item -Name 'evidence_state') -cne 'ok') { return 'plan-has-pending' }
        }
    }
    return $null
}

function Test-PlanItemExecutable {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)]$Plan,
        [Parameter(Mandatory)][string]$ItemId,
        [string[]]$ExtraDeny = @(),
        [string[]]$SyncRoots,
        $CurrentHashes = $null,
        [string]$CurrentFrozenListSha256,
        [switch]$RequireFrozenList,
        [string]$ExpectedPlanSha256,
        [switch]$Stage5,
        [int]$MaxPlanItems = $script:MaxPlanItems,
        [string]$IrrecoverableConfirmedBy
    )
    $validated = Get-ValidatedPlan -Plan $Plan -MaxPlanItems $MaxPlanItems
    if (-not $validated.Check.Valid) { return New-PlanVerdict -Ok $false -Reason $validated.Check.Reason -ItemId $ItemId }
    $gate = Get-PlanGateRefusal -Validated $validated -ExpectedPlanSha256 $ExpectedPlanSha256 -Stage5 ([bool]$Stage5)
    if ($null -ne $gate) { return New-PlanVerdict -Ok $false -Reason $gate -ItemId $ItemId }
    if ($Stage5) { $RequireFrozenList = $true }
    $planObject = $validated.Plan
    $declaredFrozen = Get-PlanField -Source $planObject -Name 'frozen_list_sha256'
    if ($RequireFrozenList) {
        if ($null -eq $declaredFrozen) { return New-PlanVerdict -Ok $false -Reason 'frozen-list-missing' -ItemId $ItemId }
        if ($null -eq $CurrentHashes) { return New-PlanVerdict -Ok $false -Reason 'provenance-not-checked' -ItemId $ItemId }
    }
    if ($null -ne $CurrentHashes) {
        $declaredHashes = Get-PlanField -Source $planObject -Name 'hashes'
        foreach ($pair in @(@('code', 'code_sha256'), @('config', 'config_sha256'), @('catalog', 'catalog_sha256'))) {
            $current = [string](Get-PlanField -Source $CurrentHashes -Name $pair[0])
            if ([string]::IsNullOrEmpty($current)) { return New-PlanVerdict -Ok $false -Reason 'provenance-not-checked' -ItemId $ItemId }
            $declared = [string](Get-PlanField -Source $declaredHashes -Name $pair[1])
            if (-not $declared.Equals($current, [System.StringComparison]::OrdinalIgnoreCase)) {
                return New-PlanVerdict -Ok $false -Reason ($pair[0] + '-changed') -ItemId $ItemId
            }
        }
    }
    if ($PSBoundParameters.ContainsKey('CurrentFrozenListSha256')) {
        if ($null -eq $declaredFrozen -or -not ([string]$declaredFrozen).Equals($CurrentFrozenListSha256, [System.StringComparison]::OrdinalIgnoreCase)) {
            return New-PlanVerdict -Ok $false -Reason 'frozen-list-changed' -ItemId $ItemId
        }
    }
    $item = $validated.Index[[string]$ItemId]
    if ($null -eq $item) { return New-PlanVerdict -Ok $false -Reason 'item-not-in-plan' -ItemId $ItemId }
    if ([string](Get-PlanField -Source $item -Name 'decision') -cne 'approved') {
        return New-PlanVerdict -Ok $false -Reason 'item-undecided' -ItemId $ItemId
    }
    if ([string](Get-PlanField -Source $item -Name 'evidence_state') -cne 'ok') {
        return New-PlanVerdict -Ok $false -Reason 'evidence-unknown' -ItemId $ItemId
    }
    $action = [string](Get-PlanField -Source $item -Name 'action')
    if ([string](Get-PlanField -Source $item -Name 'recovery') -eq 'irrecoverable') {
        $irrecoverable = Get-IrrecoverableRefusal -Action $action -Rule ([string](Get-PlanField -Source $item -Name 'rule')) -ConfirmedBy $IrrecoverableConfirmedBy
        if ($null -ne $irrecoverable) { return New-PlanVerdict -Ok $false -Reason $irrecoverable -ItemId $ItemId }
    }
    if ($action -notin $script:PlanPathActions) {
        $resolvedIdentity = Resolve-ApprovedIdentity -Action $action -Identity (Get-PlanField -Source $item -Name 'approved_identity')
        if ($null -ne $resolvedIdentity.Problem) { return New-PlanVerdict -Ok $false -Reason $resolvedIdentity.Problem -ItemId $ItemId }
        return New-PlanVerdict -Ok $true -Reason $null -ItemId $ItemId
    }
    $verdict = Test-DenyPath -Path ([string](Get-PlanField -Source $item -Name 'path')) -ExtraDeny $ExtraDeny
    if ($verdict.Denied) { return New-PlanVerdict -Ok $false -Reason ('denied:' + $verdict.Reason) -ItemId $ItemId }
    if ($action -eq 'move') {
        if (-not $PSBoundParameters.ContainsKey('SyncRoots')) { $SyncRoots = Get-DefaultSyncRoots }
        try { $resolvedSyncRoots = @(Resolve-SyncRoots -Roots $SyncRoots) }
        catch { return New-PlanVerdict -Ok $false -Reason 'sync-root-invalid' -ItemId $ItemId }
        $target = Get-DestinationRefusal -Destination ([string](Get-PlanField -Source $item -Name 'destination')) -ExtraDeny $ExtraDeny -SyncRoots $resolvedSyncRoots
        if ($null -ne $target.Reason) { return New-PlanVerdict -Ok $false -Reason $target.Reason -ItemId $ItemId }
    }
    $snapshot = Get-PathSnapshot -Path $verdict.Path -ExtraDeny $ExtraDeny
    if ($snapshot.State -eq 'absent') { return New-PlanVerdict -Ok $false -Reason 'item-missing' -ItemId $ItemId }
    if ($snapshot.State -ne 'present') { return New-PlanVerdict -Ok $false -Reason 'state-unknown' -ItemId $ItemId }
    $canonical = Get-CanonicalPath -Path $verdict.Path
    if (-not $canonical.Ok) { return New-PlanVerdict -Ok $false -Reason 'state-unknown' -ItemId $ItemId }
    if (-not ([string](Get-PlanField -Source $item -Name 'path')).Equals($canonical.Path, [System.StringComparison]::Ordinal)) {
        return New-PlanVerdict -Ok $false -Reason 'path-differs-from-plan' -ItemId $ItemId
    }
    if ([string]$snapshot.Kind -ne [string](Get-PlanField -Source $item -Name 'kind')) {
        return New-PlanVerdict -Ok $false -Reason 'kind-changed' -ItemId $ItemId
    }
    if ([long]$snapshot.Bytes -ne [long](Get-PlanField -Source $item -Name 'bytes')) {
        return New-PlanVerdict -Ok $false -Reason 'size-changed' -ItemId $ItemId
    }
    if ($snapshot.MtimeUtc -ne (ConvertTo-PlanTimestampString -Value (Get-PlanField -Source $item -Name 'mtime_utc'))) {
        return New-PlanVerdict -Ok $false -Reason 'mtime-changed' -ItemId $ItemId
    }
    $counts = @(
        @($snapshot.LinksInside, 'links_inside'), @($snapshot.SecretShaped, 'secret_shaped'),
        @($snapshot.ProtectedCount, 'protected_count'), @($snapshot.Unverifiable, 'unverifiable')
    )
    foreach ($count in $counts) {
        if ([long]$count[0] -ne [long](Get-PlanField -Source $item -Name $count[1])) {
            return New-PlanVerdict -Ok $false -Reason 'descendants-changed' -ItemId $ItemId
        }
    }
    $refusal = Get-DescendantRefusal -Snapshot $snapshot -Rule ([string](Get-PlanField -Source $item -Name 'rule'))
    if ($null -ne $refusal) { return New-PlanVerdict -Ok $false -Reason $refusal -ItemId $ItemId }
    $repository = Get-RepositoryRefusal -Snapshot $snapshot -Backup (Get-PlanField -Source $item -Name 'backup')
    if ($null -ne $repository) { return New-PlanVerdict -Ok $false -Reason $repository -ItemId $ItemId }
    if ($action -eq 'empty-dir-delete' -and (Get-DirectoryEmptyState -Path $verdict.Path) -ne 'empty') {
        return New-PlanVerdict -Ok $false -Reason 'dir-not-empty' -ItemId $ItemId
    }
    New-PlanVerdict -Ok $true -Reason $null -ItemId $ItemId -Snapshot $snapshot
}

function Assert-PlanItemUnchanged {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)]$Plan,
        [Parameter(Mandatory)][string]$ItemId,
        [string[]]$ExtraDeny = @(),
        [string[]]$SyncRoots,
        $CurrentHashes = $null,
        [string]$CurrentFrozenListSha256,
        [switch]$RequireFrozenList,
        [string]$ExpectedPlanSha256,
        [switch]$Stage5,
        [int]$MaxPlanItems = $script:MaxPlanItems,
        [string]$IrrecoverableConfirmedBy
    )
    $forward = @{
        Plan              = $Plan
        ItemId            = $ItemId
        ExtraDeny         = $ExtraDeny
        CurrentHashes     = $CurrentHashes
        RequireFrozenList = $RequireFrozenList
        Stage5            = $Stage5
        MaxPlanItems      = $MaxPlanItems
    }
    if ($PSBoundParameters.ContainsKey('ExpectedPlanSha256')) { $forward.ExpectedPlanSha256 = $ExpectedPlanSha256 }
    if ($PSBoundParameters.ContainsKey('SyncRoots')) { $forward.SyncRoots = $SyncRoots }
    if ($PSBoundParameters.ContainsKey('CurrentFrozenListSha256')) { $forward.CurrentFrozenListSha256 = $CurrentFrozenListSha256 }
    if ($PSBoundParameters.ContainsKey('IrrecoverableConfirmedBy')) { $forward.IrrecoverableConfirmedBy = $IrrecoverableConfirmedBy }
    $verdict = Test-PlanItemExecutable @forward
    if (-not $verdict.Ok) {
        throw (New-Object System.InvalidOperationException("plan item refused: $($verdict.Reason): $ItemId"))
    }
    $validated = Get-ValidatedPlan -Plan $Plan -MaxPlanItems $MaxPlanItems
    $found = $validated.Index[[string]$ItemId]
    if ($found -is [System.Collections.IDictionary]) { return $found.Clone() }
    $found.PSObject.Copy()
}
