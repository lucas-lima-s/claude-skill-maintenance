. (Join-Path $PSScriptRoot 'denycore.ps1')
. (Join-Path $PSScriptRoot 'plan.ps1')
. (Join-Path $PSScriptRoot 'measure.ps1')
. (Join-Path $PSScriptRoot 'execution_log.ps1')
. (Join-Path $PSScriptRoot 'quarantine.ps1')

$script:BaselineGitPatterns = @('[\\/]\.git($|[\\/])')
$script:BaselineSoftPatterns = @(
    '[\\/]node_modules($|[\\/])', '[\\/]\.venv($|[\\/])',
    '[\\/]site-packages($|[\\/])', '\.dist-info($|[\\/])'
)
$script:BaselineProtectedPatterns = @($script:BaselineGitPatterns) + @($script:BaselineSoftPatterns)
$script:Config = $null
$script:ConfigState = $null
$script:ConfigLoadedPath = $null
$script:MaintenanceConfigPath = $null
$script:ProtectedPatterns = $script:BaselineProtectedPatterns
$script:ProtectedPathPatterns = @()
$script:ProtectedLiterals = @()
$script:ExemptClock = { [datetime]::UtcNow }
$script:ExemptStaleDays = 180
$script:ExemptPlaceholders = [ordered]@{
    '%LOCALAPPDATA%' = 'LOCALAPPDATA'
    '%APPDATA%'      = 'APPDATA'
    '%PROGRAMDATA%'  = 'PROGRAMDATA'
    '%USERPROFILE%'  = 'USERPROFILE'
    '%REPOS_ROOT%'   = 'SKILLS_REPOS_ROOT'
}
$script:RegenerableCatalogTypes = @('cache', 'log', 'dump', 'updater', 'installer', 'build-artifact')
$script:ProgramOwnerTtlSeconds = 30
$script:ProgramOwnerCache = $null
$script:ProgramOwnerBuiltUtc = $null
$script:OwnerLocationCache = @{}
$script:UninstallProvider = $null
$script:ServiceProvider = $null
$script:ProcessProvider = $null
$script:InUseProvider = $null
$script:InUseMaxPending = 64
$script:InUseBudgetSeconds = 60
$script:InUseProbeMaxFiles = 200
$script:InUseProbeMaxEntries = 200000
$script:HandleSnapshotTtlSeconds = 60
$script:CatalogPathPin = $true
$script:HandleSnapshot = $null
$script:HandleSnapshotBuiltUtc = $null
$script:ProtectionRegexCache = $null

function ConvertTo-ProtectedPathPattern {
    param([string]$Path)
    if ([string]::IsNullOrWhiteSpace($Path)) { return $null }
    $normalized = $Path.Trim().Replace('/', '\').TrimEnd('\')
    if ($normalized.Length -eq 0) { return $null }
    $escaped = [regex]::Escape($normalized).Replace('\*', '[^\\]*').Replace('\?', '[^\\]')
    return '(?i)^' + $escaped + '($|\\)'
}

function Get-MaintenanceConfigPath {
    if (-not [string]::IsNullOrWhiteSpace($script:MaintenanceConfigPath)) { return $script:MaintenanceConfigPath }
    Join-Path (Split-Path -Parent $PSScriptRoot) 'config/maintenance.json'
}

function Set-MaintenanceConfigInvalid {
    $script:ProtectionRegexCache = $null
    $script:Config = $null
    $script:ConfigState = 'invalid'
    $script:ConfigLoadedPath = $null
    $script:ProtectedPatterns = $script:BaselineProtectedPatterns
    $script:ProtectedPathPatterns = @()
    $script:ProtectedLiterals = @()
}

function Import-MaintenanceConfig {
    param([string]$Path)
    if (-not $Path) { $Path = Get-MaintenanceConfigPath }
    $script:ProtectionRegexCache = $null
    $script:ProtectedPathPatterns = @()
    $script:ProtectedLiterals = @()
    if (-not (Test-Path -LiteralPath $Path)) {
        $script:Config = $null
        $script:ConfigState = 'not configured'
        $script:ConfigLoadedPath = $null
        $script:ProtectedPatterns = $script:BaselineProtectedPatterns
        return $null
    }
    try {
        $cfg = Get-Content -LiteralPath $Path -Raw | ConvertFrom-Json
        if ($null -eq $cfg -or $cfg -isnot [System.Management.Automation.PSCustomObject]) { throw 'config is not an object' }
    }
    catch {
        Set-MaintenanceConfigInvalid
        throw
    }
    $script:ConfigState = 'configured'
    $script:ConfigLoadedPath = $Path
    $script:Config = $cfg

    $patterns = @() + $script:BaselineProtectedPatterns
    if ($cfg.protected_patterns) { $patterns += $cfg.protected_patterns }
    $script:ProtectedPatterns = $patterns

    $pathPatterns = @()
    $literals = @()
    foreach ($p in @($cfg.protected_paths)) {
        $pattern = ConvertTo-ProtectedPathPattern -Path ([System.Environment]::ExpandEnvironmentVariables([string]$p))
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

function Initialize-MaintenanceConfig {
    if ($null -ne $script:ConfigState) { return }
    try { Import-MaintenanceConfig | Out-Null }
    catch { Set-MaintenanceConfigInvalid }
}

function Get-MaintenanceConfig {
    Initialize-MaintenanceConfig
    if ($script:ConfigState -ne 'configured') { return $null }
    return $script:Config
}

function Test-MaintenanceConfigured {
    return $null -ne (Get-MaintenanceConfig)
}

function Get-ProtectionRegexes {
    Initialize-MaintenanceConfig
    if ($script:ConfigState -eq 'invalid') { throw 'config-invalid' }
    if ($null -ne $script:ProtectionRegexCache) { return $script:ProtectionRegexCache }
    $options = [System.Text.RegularExpressions.RegexOptions]::IgnoreCase -bor [System.Text.RegularExpressions.RegexOptions]::CultureInvariant
    $patterns = New-Object 'System.Collections.Generic.List[regex]'
    $soft = New-Object 'System.Collections.Generic.List[regex]'
    $paths = New-Object 'System.Collections.Generic.List[regex]'
    $git = New-Object 'System.Collections.Generic.List[regex]'
    $softBudget = New-Object 'System.Collections.Generic.List[string]'
    $gitBudget = New-Object 'System.Collections.Generic.List[string]'
    foreach ($pattern in @($script:BaselineSoftPatterns)) { $softBudget.Add([string]$pattern) }
    foreach ($pattern in @($script:BaselineGitPatterns)) { $gitBudget.Add([string]$pattern) }
    foreach ($pattern in @($script:ProtectedPatterns)) {
        $regex = New-Object System.Text.RegularExpressions.Regex -ArgumentList ([string]$pattern), $options
        $patterns.Add($regex)
        if ($gitBudget.Remove([string]$pattern)) { $git.Add($regex) }
        elseif ($softBudget.Remove([string]$pattern)) { $soft.Add($regex) }
    }
    foreach ($pattern in @($script:ProtectedPathPatterns)) { $paths.Add((New-Object System.Text.RegularExpressions.Regex -ArgumentList ([string]$pattern), $options)) }
    $script:ProtectionRegexCache = [pscustomobject]@{ Patterns = $patterns.ToArray(); Soft = $soft.ToArray(); Git = $git.ToArray(); Paths = $paths.ToArray() }
    return $script:ProtectionRegexCache
}

function Get-GitProtectionRegexes {
    $set = Get-ProtectionRegexes
    @($set.Git)
}

function Get-AllProtectionRegexes {
    $set = Get-ProtectionRegexes
    @($set.Patterns) + @($set.Paths)
}

function Get-SoftProtectionRegexes {
    $set = Get-ProtectionRegexes
    @($set.Soft)
}

$script:DescendantMatcherProvider = { Get-AllProtectionRegexes }
$script:SoftDescendantMatcherProvider = { Get-SoftProtectionRegexes }
$script:GitDescendantMatcherProvider = { Get-GitProtectionRegexes }

function Get-DeleteDenial {
    param([string]$Path, [bool]$IsLink = $false)
    Initialize-MaintenanceConfig
    if ($script:ConfigState -eq 'invalid') { return 'config-invalid' }
    if ([string]::IsNullOrWhiteSpace($Path)) { return 'empty-path' }
    try { $set = Get-ProtectionRegexes } catch { return 'config-invalid' }
    $canonical = Get-CanonicalPath -Path $Path
    $denyInput = $Path
    $subject = $Path
    if ($canonical.Ok) { $denyInput = $canonical.Path; $subject = $canonical.Path }
    else {
        $normalized = ConvertTo-DenyPath -Path $Path
        if ($normalized.Ok) { $subject = Resolve-DenyLongPath -Path $normalized.Path }
    }
    foreach ($regex in $set.Patterns) { if ($regex.IsMatch($subject)) { return 'protected-pattern' } }
    $slashed = $subject.Replace('/', '\')
    foreach ($regex in $set.Paths) { if ($regex.IsMatch($slashed)) { return 'protected-path' } }
    $verdict = Test-DenyPath -Path $denyInput -ExtraDeny $script:ProtectedLiterals
    if ($verdict.Denied -and -not ($IsLink -and $verdict.Reason -eq 'reparse-point')) { return [string]$verdict.Reason }
    return $null
}

function Test-ProtectedPath {
    param([string]$Path)
    return $null -ne (Get-DeleteDenial -Path $Path)
}

function Get-FreeGB { param([string]$Drive) [math]::Round((Get-Volume -DriveLetter $Drive).SizeRemaining / 1GB, 2) }

function New-DeleteResult {
    param([string]$Path, [string]$Status, [string]$Reason = '', [int]$Skipped = 0, [string]$MovedTo = '')
    $warning = ''
    if ($Skipped -gt 0) { $warning = 'handle-scan-skipped:' + $Skipped }
    [pscustomobject]@{ Path = $Path; Status = $Status; Reason = $Reason; Skipped = $Skipped; Warning = $warning; MovedTo = $MovedTo }
}

function Get-CatalogDocument {
    param([string]$CatalogPath)
    if ([string]::IsNullOrWhiteSpace($CatalogPath)) { return $null }
    try {
        if (-not (Test-Path -LiteralPath $CatalogPath -PathType Leaf)) { return $null }
        $document = Get-Content -LiteralPath $CatalogPath -Raw -Encoding UTF8 | ConvertFrom-Json
    }
    catch { return $null }
    if ($null -eq $document -or $null -eq $document.PSObject.Properties['entries']) { return $null }
    $document
}

function ConvertTo-CatalogDate {
    param($Value)
    if ($Value -is [datetime]) { return $Value.Date }
    $parsed = [datetime]::MinValue
    if ([datetime]::TryParseExact([string]$Value, 'yyyy-MM-dd', [System.Globalization.CultureInfo]::InvariantCulture, [System.Globalization.DateTimeStyles]::None, [ref]$parsed)) {
        return $parsed.Date
    }
    return $null
}

function Get-CatalogEntryVerdict {
    param($Document, [string]$CatalogId, [bool]$RequireExempt)
    $fail = { param($Reason) [pscustomobject]@{ Ok = $false; Reason = $Reason; Entry = $null } }
    if ($null -eq $Document -or [string]::IsNullOrWhiteSpace($CatalogId)) { return & $fail 'exempt-not-in-catalog' }
    $found = @(@($Document.entries) | Where-Object { $null -ne $_ -and [string]$_.id -ceq $CatalogId })
    if ($found.Count -eq 0) { return & $fail 'exempt-not-in-catalog' }
    if ($found.Count -gt 1) { return & $fail 'exempt-entry-invalid' }
    $entry = $found[0]
    if ($RequireExempt -and -not ($entry.exempt -is [bool] -and $entry.exempt)) { return & $fail 'exempt-entry-invalid' }
    if (-not ($entry.neverTouch -is [bool]) -or $entry.neverTouch) { return & $fail 'exempt-entry-invalid' }
    if ([string]$entry.status -cne 'verified') { return & $fail 'exempt-entry-invalid' }
    if ([string]::IsNullOrWhiteSpace([string]$entry.pattern) -or [string]::IsNullOrWhiteSpace([string]$entry.type)) { return & $fail 'exempt-entry-invalid' }
    $verified = ConvertTo-CatalogDate -Value $entry.lastVerified
    if ($null -eq $verified) { return & $fail 'exempt-entry-invalid' }
    $today = ([datetime](& $script:ExemptClock)).ToUniversalTime().Date
    $age = ($today - $verified).Days
    if ($age -lt 0) { return & $fail 'exempt-entry-invalid' }
    if ($age -gt $script:ExemptStaleDays) { return & $fail 'exempt-stale' }
    [pscustomobject]@{ Ok = $true; Reason = $null; Entry = $entry }
}

function Get-CatalogPatternRegex {
    param([string]$Pattern)
    $segments = @($Pattern.Replace('/', '\').Split([char]'\'))
    if ($segments.Count -lt 2 -or -not $script:ExemptPlaceholders.Contains($segments[0])) { return $null }
    $value = [System.Environment]::GetEnvironmentVariable([string]$script:ExemptPlaceholders[$segments[0]])
    if ([string]::IsNullOrWhiteSpace($value)) { return $null }
    $normalized = ConvertTo-DenyPath -Path $value
    if (-not $normalized.Ok) { return $null }
    $expression = [regex]::Escape((Resolve-DenyLongPath -Path $normalized.Path).TrimEnd([char]'\'))
    foreach ($segment in $segments[1..($segments.Count - 1)]) {
        if ($segment.Length -eq 0) { return $null }
        if ($segment -eq '**') { $expression += '(?:\\[^\\]+)*'; continue }
        if ($segment.Contains('**')) { return $null }
        $part = [regex]::Escape($segment).Replace('\*', '[^\\]*').Replace('\?', '[^\\]')
        $expression += '\\' + $part
    }
    New-Object System.Text.RegularExpressions.Regex -ArgumentList @(('^' + $expression + '$'), ([System.Text.RegularExpressions.RegexOptions]::IgnoreCase -bor [System.Text.RegularExpressions.RegexOptions]::CultureInvariant))
}

function Test-CatalogPatternMatch {
    param($Entry, [string]$ResolvedPath)
    $regex = Get-CatalogPatternRegex -Pattern ([string]$Entry.pattern)
    if ($null -eq $regex) { return $false }
    $regex.IsMatch($ResolvedPath.TrimEnd([char]'\'))
}

function Get-CatalogPlaceholderRoot {
    param([string]$Placeholder)
    if (-not $script:ExemptPlaceholders.Contains($Placeholder)) { return $null }
    $value = [System.Environment]::GetEnvironmentVariable([string]$script:ExemptPlaceholders[$Placeholder])
    if ([string]::IsNullOrWhiteSpace($value)) { return $null }
    $normalized = ConvertTo-DenyPath -Path $value
    if (-not $normalized.Ok) { return $null }
    (Resolve-DenyLongPath -Path $normalized.Path).TrimEnd([char]'\')
}

function Test-PatternSegmentMatch {
    param([string]$Segment, [string]$Name)
    $part = [regex]::Escape($Segment).Replace('\*', '[^\\]*').Replace('\?', '[^\\]')
    [regex]::IsMatch($Name, ('^' + $part + '$'), ([System.Text.RegularExpressions.RegexOptions]::IgnoreCase -bor [System.Text.RegularExpressions.RegexOptions]::CultureInvariant))
}

function Test-PatternReachesBelowStep {
    param([string[]]$Pattern, [string[]]$Below, [int]$PatternIndex, [int]$BelowIndex, [hashtable]$Memo)
    $key = [string]$PatternIndex + ',' + [string]$BelowIndex
    if ($Memo.ContainsKey($key)) { return [bool]$Memo[$key] }
    $result = $false
    if ($BelowIndex -ge $Below.Count) {
        for ($index = $PatternIndex; $index -lt $Pattern.Count; $index++) {
            if ($Pattern[$index] -cne '**') { $result = $true; break }
        }
    }
    elseif ($PatternIndex -lt $Pattern.Count) {
        if ($Pattern[$PatternIndex] -ceq '**') {
            $result = [bool](Test-PatternReachesBelowStep -Pattern $Pattern -Below $Below -PatternIndex ($PatternIndex + 1) -BelowIndex $BelowIndex -Memo $Memo)
            if (-not $result) {
                $result = [bool](Test-PatternReachesBelowStep -Pattern $Pattern -Below $Below -PatternIndex $PatternIndex -BelowIndex ($BelowIndex + 1) -Memo $Memo)
            }
        }
        elseif (Test-PatternSegmentMatch -Segment $Pattern[$PatternIndex] -Name $Below[$BelowIndex]) {
            $result = [bool](Test-PatternReachesBelowStep -Pattern $Pattern -Below $Below -PatternIndex ($PatternIndex + 1) -BelowIndex ($BelowIndex + 1) -Memo $Memo)
        }
    }
    $Memo[$key] = $result
    $result
}

function Test-NeverTouchOverlap {
    param($Entry, [string]$ResolvedPath)
    $segments = @(([string]$Entry.pattern).Replace('/', '\').Split([char]'\'))
    if ($segments.Count -lt 2) { return $false }
    $root = Get-CatalogPlaceholderRoot -Placeholder $segments[0]
    if ($null -eq $root) { return $false }
    $regex = Get-CatalogPatternRegex -Pattern ([string]$Entry.pattern)
    $subject = $ResolvedPath.TrimEnd([char]'\')
    if ($null -ne $regex) {
        $prefix = $subject
        while ($prefix.Length -gt 3) {
            if ($regex.IsMatch($prefix)) { return $true }
            $cut = $prefix.LastIndexOf([char]'\')
            if ($cut -lt 0) { break }
            $prefix = $prefix.Substring(0, $cut)
        }
    }
    if ($subject.StartsWith($root + '\', [System.StringComparison]::OrdinalIgnoreCase)) {
        $below = [string[]]@($subject.Substring($root.Length + 1).Split([char]'\'))
        $rest = [string[]]@($segments[1..($segments.Count - 1)])
        return [bool](Test-PatternReachesBelowStep -Pattern $rest -Below $below -PatternIndex 0 -BelowIndex 0 -Memo @{})
    }
    return $false
}

function Get-NeverTouchRefusal {
    param($Document, [string]$ResolvedPath)
    if ($null -eq $Document) { return 'catalog-invalid' }
    foreach ($entry in @($Document.entries)) {
        if ($null -eq $entry) { return 'catalog-invalid' }
        $property = $entry.PSObject.Properties['neverTouch']
        if ($null -eq $property -or $property.Value -isnot [bool]) { return 'catalog-invalid' }
        if (-not $property.Value) { continue }
        if (Test-NeverTouchOverlap -Entry $entry -ResolvedPath $ResolvedPath) { return ('never-touch:' + [string]$entry.id) }
    }
    return $null
}

function Get-CatalogGuardRefusal {
    param([string]$CatalogPath, [string]$ResolvedPath, $Document = $null)
    $resolvedCatalog = Get-ResolvedCatalogPath -CatalogPath $CatalogPath
    if ($null -eq $Document) {
        if (-not (Test-Path -LiteralPath $resolvedCatalog -PathType Leaf)) { return 'catalog-invalid' }
        $Document = Get-CatalogDocument -CatalogPath $resolvedCatalog
    }
    Get-NeverTouchRefusal -Document $Document -ResolvedPath $ResolvedPath
}

function Test-RegenerableCoverage {
    param($Document, [string]$CatalogId, [string]$ResolvedPath, [bool]$RequirePattern)
    $verdict = Get-CatalogEntryVerdict -Document $Document -CatalogId $CatalogId -RequireExempt $false
    if (-not $verdict.Ok) { return $false }
    if ([string]$verdict.Entry.type -cnotin $script:RegenerableCatalogTypes) { return $false }
    if ($RequirePattern -and -not (Test-CatalogPatternMatch -Entry $verdict.Entry -ResolvedPath $ResolvedPath)) { return $false }
    return $true
}

function Get-PlanArtifactIds {
    param([string]$Rule)
    $ids = New-Object 'System.Collections.Generic.List[string]'
    foreach ($token in @(([string]$Rule) -split '[,;\s]+' | Where-Object { $_ })) {
        if ($token.StartsWith('artifact-of:', [System.StringComparison]::Ordinal)) { $ids.Add($token.Substring(12)) }
    }
    $ids.ToArray()
}

function Get-ProgramOwnerSources {
    param([scriptblock]$UninstallProvider, [scriptblock]$ServiceProvider, [scriptblock]$ProcessProvider)
    $custom = ($null -ne $UninstallProvider) -or ($null -ne $ServiceProvider) -or ($null -ne $ProcessProvider) -or
        ($null -ne $script:UninstallProvider) -or ($null -ne $script:ServiceProvider) -or ($null -ne $script:ProcessProvider)
    if (-not $custom -and $null -ne $script:ProgramOwnerCache -and $null -ne $script:ProgramOwnerBuiltUtc) {
        $age = ([datetime]::UtcNow - $script:ProgramOwnerBuiltUtc).TotalSeconds
        if ($age -ge 0 -and $age -lt $script:ProgramOwnerTtlSeconds) { return $script:ProgramOwnerCache }
    }
    $script:OwnerLocationCache = @{}
    if ($null -eq $UninstallProvider) { $UninstallProvider = $script:UninstallProvider }
    if ($null -eq $ServiceProvider) { $ServiceProvider = $script:ServiceProvider }
    if ($null -eq $ProcessProvider) { $ProcessProvider = $script:ProcessProvider }
    if ($null -eq $UninstallProvider) { $UninstallProvider = { Get-DefaultUninstallEntries } }
    if ($null -eq $ServiceProvider) { $ServiceProvider = { Get-DefaultServiceEntries } }
    if ($null -eq $ProcessProvider) { $ProcessProvider = { Get-DefaultProcessEntries } }
    $sources = [pscustomobject]@{ Uninstall = $null; Service = $null; Process = $null; Failed = @() }
    $failed = New-Object 'System.Collections.Generic.List[string]'
    foreach ($pair in @(@('Uninstall', $UninstallProvider), @('Service', $ServiceProvider), @('Process', $ProcessProvider))) {
        try { $sources.($pair[0]) = @(& $pair[1]) }
        catch { $sources.($pair[0]) = @(); $failed.Add([string]$pair[0]) }
    }
    $sources.Failed = $failed.ToArray()
    if (-not $custom -and $failed.Count -eq 0) {
        $script:ProgramOwnerCache = $sources
        $script:ProgramOwnerBuiltUtc = [datetime]::UtcNow
    }
    $sources
}

function Get-DefaultUninstallEntries {
    $views = @(@('LocalMachine', 'Registry64'), @('LocalMachine', 'Registry32'), @('CurrentUser', 'Registry64'))
    foreach ($view in $views) {
        $base = [Microsoft.Win32.RegistryKey]::OpenBaseKey($view[0], $view[1])
        try {
            $root = $base.OpenSubKey('SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall')
            if ($null -eq $root) { continue }
            try {
                foreach ($name in $root.GetSubKeyNames()) {
                    $key = $root.OpenSubKey($name)
                    if ($null -eq $key) { continue }
                    try {
                        $location = [string]$key.GetValue('InstallLocation')
                        if ([string]::IsNullOrWhiteSpace($location)) { continue }
                        [pscustomobject]@{ Name = [string]$key.GetValue('DisplayName'); InstallLocation = $location }
                    }
                    finally { $key.Dispose() }
                }
            }
            finally { $root.Dispose() }
        }
        finally { $base.Dispose() }
    }
}

function Get-DefaultServiceEntries {
    foreach ($service in @(Get-CimInstance -ClassName Win32_Service -ErrorAction Stop)) {
        if ([string]::IsNullOrWhiteSpace([string]$service.PathName)) { continue }
        [pscustomobject]@{ Name = [string]$service.Name; PathName = [string]$service.PathName }
    }
}

function Get-DefaultProcessEntries {
    if ([System.Environment]::Is64BitOperatingSystem -and -not [System.Environment]::Is64BitProcess) { throw 'process list is incomplete in a 32-bit host' }
    foreach ($process in @(Get-Process -ErrorAction Stop)) {
        $location = $null
        try { $location = [string]$process.Path } catch { $location = $null }
        if ([string]::IsNullOrWhiteSpace($location)) { continue }
        [pscustomobject]@{ Id = $process.Id; Name = [string]$process.ProcessName; Path = $location }
    }
}

function ConvertTo-OwnerLocation {
    param([string]$Value)
    if ([string]::IsNullOrWhiteSpace($Value)) { return $null }
    if ($script:OwnerLocationCache.ContainsKey($Value)) { return $script:OwnerLocationCache[$Value] }
    $text = [System.Environment]::ExpandEnvironmentVariables($Value.Trim()).Trim('"')
    $normalized = ConvertTo-DenyPath -Path $text
    $resolved = $null
    if ($normalized.Ok -and -not $normalized.IsRoot) { $resolved = Resolve-DenyLongPath -Path $normalized.Path }
    $script:OwnerLocationCache[$Value] = $resolved
    $resolved
}

function Get-ServiceExecutablePath {
    param([string]$PathName)
    $text = $PathName.Trim()
    if ($text.StartsWith('"')) {
        $end = $text.IndexOf('"', 1)
        if ($end -gt 1) { return $text.Substring(1, $end - 1) }
        return $text.Trim('"')
    }
    $match = [regex]::Match($text, '^(.*?\.(?:exe|sys|dll))(?:\s|$)', [System.Text.RegularExpressions.RegexOptions]::IgnoreCase)
    if ($match.Success) { return $match.Groups[1].Value }
    $text
}

function Test-BroadInstallLocation {
    param([string]$Location, $Core)
    if (-not $Core.Valid) { return $true }
    foreach ($coreEntry in @($Core.Entries)) {
        if (Test-PathBoundaryPrefix -Path ([string]$coreEntry.Path) -Prefix $Location) { return $true }
    }
    if ($Core.ProfilesDir -and (Test-PathBoundaryPrefix -Path ([string]$Core.ProfilesDir) -Prefix $Location)) { return $true }
    return $false
}

function Test-ProgramOwnedPath {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory, Position = 0)][string]$Path,
        [scriptblock]$UninstallProvider,
        [scriptblock]$ServiceProvider,
        [scriptblock]$ProcessProvider
    )
    $target = ConvertTo-OwnerLocation -Value $Path
    if ($null -eq $target) { return [pscustomobject]@{ Kind = 'unverifiable'; Name = $null; Location = $null } }
    $sources = Get-ProgramOwnerSources -UninstallProvider $UninstallProvider -ServiceProvider $ServiceProvider -ProcessProvider $ProcessProvider
    if (@($sources.Failed).Count -gt 0) { return [pscustomobject]@{ Kind = 'provider-failed'; Name = ($sources.Failed -join ','); Location = $null } }
    $core = Get-DenyCore
    foreach ($entry in @($sources.Uninstall)) {
        $location = ConvertTo-OwnerLocation -Value ([string]$entry.InstallLocation)
        if ($null -eq $location) { continue }
        $contains = Test-PathBoundaryPrefix -Path $location -Prefix $target
        $inside = (Test-PathBoundaryPrefix -Path $target -Prefix $location) -and -not (Test-BroadInstallLocation -Location $location -Core $core)
        if ($contains -or $inside) {
            return [pscustomobject]@{ Kind = 'uninstall'; Name = [string]$entry.Name; Location = $location }
        }
    }
    foreach ($entry in @($sources.Service)) {
        $location = ConvertTo-OwnerLocation -Value (Get-ServiceExecutablePath -PathName ([string]$entry.PathName))
        if ($null -ne $location -and (Test-PathBoundaryPrefix -Path $location -Prefix $target)) {
            return [pscustomobject]@{ Kind = 'service'; Name = [string]$entry.Name; Location = $location }
        }
    }
    foreach ($entry in @($sources.Process)) {
        $location = ConvertTo-OwnerLocation -Value ([string]$entry.Path)
        if ($null -ne $location -and (Test-PathBoundaryPrefix -Path $location -Prefix $target)) {
            return [pscustomobject]@{ Kind = 'process'; Name = [string]$entry.Name; Location = $location }
        }
    }
    return $null
}

function Test-InUseGuardEnabled {
    $config = Get-MaintenanceConfig
    if ($null -eq $config) { return $true }
    $property = $config.PSObject.Properties['in_use_guard']
    if ($null -eq $property) { return $true }
    if ($property.Value -is [bool] -and -not $property.Value) { return $false }
    return $true
}

function Get-InUseLimit {
    param([string]$Name, $Default)
    $config = Get-MaintenanceConfig
    if ($null -eq $config) { return $Default }
    $property = $config.PSObject.Properties[$Name]
    if ($null -eq $property) { return $Default }
    $number = 0.0
    if (-not [double]::TryParse([string]$property.Value, [System.Globalization.NumberStyles]::Float, [System.Globalization.CultureInfo]::InvariantCulture, [ref]$number) -or $number -le 0) { return $Default }
    $number
}

function Get-PathFileProbe {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)][string]$Path,
        [int]$MaxFiles = $script:InUseProbeMaxFiles,
        [double]$BudgetSeconds = $script:InUseBudgetSeconds
    )
    $result = [pscustomobject]@{ Path = $Path; Complete = $false; Reason = $null; Lockers = @(); Probed = 0; Skipped = 0; Total = 0 }
    $root = ConvertTo-ProbePath -Path $Path
    if ($null -eq $root) { $result.Reason = 'invalid-path'; return $result }
    $clock = [System.Diagnostics.Stopwatch]::StartNew()
    $recallMask = 0x1000 -bor 0x40000 -bor 0x400000
    $files = New-Object 'System.Collections.Generic.List[object]'
    $reason = $null
    try { $rootAttributes = [int](& $script:PathAttributeProvider $root) }
    catch { $result.Reason = 'probe-unreadable'; return $result }
    if (($rootAttributes -band [int][System.IO.FileAttributes]::ReparsePoint) -ne 0) {
        $result.Complete = $true
        return $result
    }
    if (($rootAttributes -band [int][System.IO.FileAttributes]::Directory) -eq 0) {
        $files.Add([pscustomobject]@{ Path = $root; Ticks = [long]0 })
    }
    else {
        $pending = New-Object 'System.Collections.Generic.Stack[string]'
        $pending.Push($root)
        $visited = 0
        $entryLimit = [Math]::Max([int]$script:InUseProbeMaxEntries, [int](Get-SnapshotMaxEntries))
        while ($pending.Count -gt 0 -and $null -eq $reason) {
            if ($clock.Elapsed.TotalSeconds -gt $BudgetSeconds) { $reason = 'probe-budget'; break }
            $directory = $pending.Pop()
            try { $children = @(& $script:TreeEntryProvider $directory) }
            catch { $reason = 'probe-unreadable'; break }
            $visited += $children.Count
            if ($visited -gt $entryLimit) { $reason = 'probe-entries-limit'; break }
            foreach ($child in $children) {
                $childPath = $directory.TrimEnd([char]'\') + '\' + [string]$child.Name
                $attributes = [int]$child.Attributes
                if (($attributes -band [int][System.IO.FileAttributes]::ReparsePoint) -ne 0) { $result.Skipped++; continue }
                if (($attributes -band [int][System.IO.FileAttributes]::Directory) -ne 0) { $pending.Push($childPath); continue }
                if (($attributes -band $recallMask) -ne 0) { $result.Skipped++; continue }
                $files.Add([pscustomobject]@{ Path = $childPath; Ticks = [long]$child.LastWriteTimeUtc.Ticks })
            }
        }
    }
    $result.Total = $files.Count
    if ($null -ne $reason) { $result.Reason = $reason }
    $files.Sort([System.Comparison[object]]{
            param($left, $right)
            if ($left.Ticks -ne $right.Ticks) { return $(if ($left.Ticks -gt $right.Ticks) { -1 } else { 1 }) }
            [string]::CompareOrdinal([string]$left.Path, [string]$right.Path)
        })
    $limit = [math]::Max(1, $MaxFiles)
    $unreadable = 0
    $found = New-Object 'System.Collections.Generic.List[object]'
    $sample = [math]::Min($limit, $files.Count)
    for ($index = 0; $index -lt $sample; $index++) {
        if ($clock.Elapsed.TotalSeconds -gt $BudgetSeconds) { if ($null -eq $result.Reason) { $result.Reason = 'probe-budget' }; break }
        $candidate = $files[$index]
        $stream = $null
        try {
            $stream = [System.IO.File]::Open([string]$candidate.Path, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, [System.IO.FileShare]::None)
            $result.Probed++
        }
        catch [System.IO.FileNotFoundException] { $result.Skipped++ }
        catch [System.IO.DirectoryNotFoundException] { $result.Skipped++ }
        catch [System.IO.IOException] {
            $inner = $_.Exception
            while ($null -ne $inner.InnerException -and $inner -isnot [System.IO.IOException]) { $inner = $inner.InnerException }
            $code = [int]($inner.HResult -band 0xFFFF)
            if ($code -eq 32 -or $code -eq 33) { $found.Add([pscustomobject]@{ Id = 0; ProcessName = $null; Path = [string]$candidate.Path }); break }
            $unreadable++
        }
        catch { $unreadable++ }
        finally { if ($null -ne $stream) { $stream.Dispose() } }
    }
    $result.Lockers = $found.ToArray()
    if ($found.Count -gt 0) { return $result }
    if ($unreadable -gt 0 -and $null -eq $result.Reason) { $result.Reason = 'probe-unreadable' }
    if ($files.Count -gt $limit -and $null -eq $result.Reason) { $result.Reason = 'probe-limit' }
    $result.Complete = ($null -eq $result.Reason)
    $result
}

function Get-InUseAssessment {
    param([string]$Path)
    $scan = $null
    $maxFiles = [int](Get-InUseLimit -Name 'in_use_probe_max_files' -Default $script:InUseProbeMaxFiles)
    $budget = [double](Get-InUseLimit -Name 'in_use_budget_seconds' -Default $script:InUseBudgetSeconds)
    try {
        if ($null -ne $script:InUseProvider) { $scan = & $script:InUseProvider $Path }
        else {
            $maxPending = [int](Get-InUseLimit -Name 'in_use_max_pending' -Default $script:InUseMaxPending)
            $cache = [double](Get-InUseLimit -Name 'in_use_cache_seconds' -Default $script:HandleSnapshotTtlSeconds)
            $scan = Get-PathLockScan -Path $Path -MaxPending $maxPending -BudgetSeconds $budget -CacheSeconds $cache
        }
    }
    catch { $scan = $null }
    $skipped = 0
    if ($null -ne $scan -and $null -ne $scan.PSObject.Properties['Skipped']) { $skipped = [int]$scan.Skipped }
    if ($null -ne $scan -and @($scan.Lockers).Count -gt 0) { return [pscustomobject]@{ Verdict = 'in-use'; Skipped = $skipped } }
    $probe = $null
    try { $probe = Get-PathFileProbe -Path $Path -MaxFiles $maxFiles -BudgetSeconds $budget }
    catch { $probe = $null }
    if ($null -ne $probe -and @($probe.Lockers).Count -gt 0) { return [pscustomobject]@{ Verdict = 'in-use'; Skipped = $skipped } }
    if ($null -eq $scan) { return [pscustomobject]@{ Verdict = 'in-use-unknown'; Skipped = 0 } }
    if ($null -eq $probe -or $probe.Complete -ne $true) { return [pscustomobject]@{ Verdict = 'in-use-unknown'; Skipped = $skipped } }
    if ($scan.Complete -ne $true) { return [pscustomobject]@{ Verdict = 'in-use-unknown'; Skipped = $skipped } }
    return [pscustomobject]@{ Verdict = $null; Skipped = $skipped }
}

function Get-InUseVerdict {
    param([string]$Path)
    (Get-InUseAssessment -Path $Path).Verdict
}

function Get-ResolvedConfigPath {
    param([string]$ConfigPath)
    if (-not [string]::IsNullOrWhiteSpace($ConfigPath)) { return $ConfigPath }
    Initialize-MaintenanceConfig
    if (-not [string]::IsNullOrWhiteSpace($script:ConfigLoadedPath)) { return $script:ConfigLoadedPath }
    Get-MaintenanceConfigPath
}

function Get-ResolvedCatalogPath {
    param([string]$CatalogPath)
    if (-not [string]::IsNullOrWhiteSpace($CatalogPath)) { return $CatalogPath }
    $relative = 'config/catalog.json'
    $config = Get-MaintenanceConfig
    if ($null -ne $config -and $null -ne $config.PSObject.Properties['catalog_path'] -and -not [string]::IsNullOrWhiteSpace([string]$config.catalog_path)) {
        $relative = [string]$config.catalog_path
    }
    if ([System.IO.Path]::IsPathRooted($relative)) { return $relative }
    Join-Path (Split-Path -Parent $PSScriptRoot) $relative
}

function Test-CatalogPathPinned {
    param([string]$CatalogPath)
    if (-not $script:CatalogPathPin -or [string]::IsNullOrWhiteSpace($CatalogPath)) { return $true }
    try {
        $given = [System.IO.Path]::GetFullPath($CatalogPath)
        $configured = [System.IO.Path]::GetFullPath((Get-ResolvedCatalogPath -CatalogPath ''))
    }
    catch { return $false }
    $given.Equals($configured, [System.StringComparison]::OrdinalIgnoreCase)
}

function Get-ProvenanceHashesForExecution {
    param([string]$ConfigPath, [string]$CatalogPath)
    try { Get-CurrentProvenanceHashes -ConfigPath (Get-ResolvedConfigPath -ConfigPath $ConfigPath) -CatalogPath (Get-ResolvedCatalogPath -CatalogPath $CatalogPath) }
    catch { $null }
}

function Get-SnapshotNewestUtc {
    param($Snapshot)
    $parsed = [datetime]::MinValue
    $styles = [System.Globalization.DateTimeStyles]::AdjustToUniversal -bor [System.Globalization.DateTimeStyles]::AssumeUniversal
    if ([datetime]::TryParseExact([string]$Snapshot.MtimeUtc, "yyyy-MM-dd'T'HH:mm:ss.fffffff'Z'", [System.Globalization.CultureInfo]::InvariantCulture, $styles, [ref]$parsed)) { return $parsed }
    return $null
}

function Get-PlannedCoverage {
    param($Planned, [string]$Resolved, [string]$CatalogPath)
    $rule = [string](Get-PlanField -Source $Planned -Name 'rule')
    $catalogDocument = Get-CatalogDocument -CatalogPath (Get-ResolvedCatalogPath -CatalogPath $CatalogPath)
    $itemCatalogId = [string](Get-PlanField -Source $Planned -Name 'catalog_id')
    if ($itemCatalogId.Length -gt 0 -and (Test-RegenerableCoverage -Document $catalogDocument -CatalogId $itemCatalogId -ResolvedPath $Resolved -RequirePattern $true)) { return $true }
    foreach ($artifactId in @(Get-PlanArtifactIds -Rule $rule)) {
        if (Test-RegenerableCoverage -Document $catalogDocument -CatalogId $artifactId -ResolvedPath $Resolved -RequirePattern $false) { return $true }
    }
    return $false
}

function Get-OwnerCheckRefusal {
    param($Entry, $Owner)
    if ($null -eq $Owner) { return $null }
    $mode = [string]$Entry.ownerCheck
    if ($mode -ceq 'none') { return $null }
    if ($mode -ceq 'process') {
        if ([string]$Owner.Kind -cin @('process', 'provider-failed', 'unverifiable')) { return 'program-owned' }
        return $null
    }
    return 'program-owned'
}

function Get-QuarantineGuardRefusal {
    param([string]$Resolved, $Planned, [string]$CatalogPath)
    Initialize-MaintenanceConfig
    $denial = Get-DeleteDenial -Path $Resolved
    if ($null -ne $denial) { return ('denied:' + $denial) }
    $guardRefusal = Get-CatalogGuardRefusal -CatalogPath $CatalogPath -ResolvedPath $Resolved
    if ($null -ne $guardRefusal) { return $guardRefusal }
    $owner = Test-ProgramOwnedPath -Path $Resolved
    if ($null -ne $owner -and -not (Get-PlannedCoverage -Planned $Planned -Resolved $Resolved -CatalogPath $CatalogPath)) { return 'program-owned' }
    if (Test-InUseGuardEnabled) {
        $assessment = Get-InUseAssessment -Path $Resolved
        if ($null -ne $assessment.Verdict) { return [string]$assessment.Verdict }
    }
    return $null
}

function ConvertTo-WildcardRegexText {
    param([string]$Pattern)
    '^' + [regex]::Escape($Pattern).Replace('\*', '.*').Replace('\?', '.').Replace('\[', '[') + '$'
}

function New-DeleteWalkGuard {
    param($Snapshot, [string]$Resolved)
    try {
        $core = Get-DenyCore
        if (-not $core.Valid) { return $null }
        $normalized = ConvertTo-DenyPath -Path $Resolved
        if (-not $normalized.Ok) { return $null }
        $guard = New-Object FsDeleteGuard
        foreach ($segment in @($normalized.Segments)) { $guard.AddRootSegment([string]$segment) }
        foreach ($parts in $core.SecretParts) {
            $texts = New-Object 'System.Collections.Generic.List[string]'
            foreach ($part in $parts) { $texts.Add((ConvertTo-WildcardRegexText -Pattern ([string]$part))) }
            $guard.AddSecretPattern($texts.ToArray())
        }
        $set = Get-ProtectionRegexes
        foreach ($regex in (@($set.Patterns) + @($set.Paths))) {
            $kind = 'hard'
            foreach ($soft in @($set.Soft)) { if ([object]::ReferenceEquals($regex, $soft)) { $kind = 'soft'; break } }
            foreach ($gitRegex in @($set.Git)) { if ([object]::ReferenceEquals($regex, $gitRegex)) { $kind = 'git'; break } }
            if ($kind -eq 'soft') { $guard.AddSoft($regex) }
            elseif ($kind -eq 'git') { $guard.AddGit($regex) }
            else { $guard.AddHard($regex) }
        }
        foreach ($rel in @($Snapshot.GitDirPaths)) { if ($null -ne $rel) { $guard.AllowGitDir([string]$rel) } }
        foreach ($rel in @($Snapshot.SecretPaths)) { if ($null -ne $rel) { $guard.AllowSecret([string]$rel) } }
        foreach ($rel in @($Snapshot.DevTreePaths)) { if ($null -ne $rel) { $guard.AllowDevTree([string]$rel) } }
        foreach ($rel in @($Snapshot.LinkPaths)) { if ($null -ne $rel) { $guard.AllowLink([string]$rel) } }
        return $guard
    }
    catch { return $null }
}

function Invoke-SafeDeleteCore {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)][string]$Path,
        $Plan = $null,
        [string]$ItemId = '',
        [switch]$Exempt,
        [string]$CatalogId = '',
        [string]$CatalogPath = '',
        [string]$ConfigPath = '',
        [string[]]$SyncRoots,
        [string]$CurrentFrozenListSha256,
        [switch]$RequireFrozenList,
        [string]$ExpectedPlanSha256,
        [switch]$Stage5,
        [string]$IrrecoverableConfirmedBy,
        $Intent = $null
    )
    $refuse = { param($Reason) New-DeleteResult -Path $Path -Status 'REFUSED' -Reason $Reason }
    $planned = $null
    $document = $null
    if ($null -ne $Plan) {
        if ($Exempt) { return & $refuse 'plan-and-exempt-conflict' }
        if ([string]::IsNullOrWhiteSpace($ItemId)) { return & $refuse 'item-id-required' }
        $validated = Get-ValidatedPlan -Plan $Plan
        if (-not $validated.Check.Valid) { return & $refuse ([string]$validated.Check.Reason) }
        $planned = $validated.Index[$ItemId]
        if ($null -eq $planned) { return & $refuse 'item-not-in-plan' }
        $gate = Get-PlanGateRefusal -Validated $validated -ExpectedPlanSha256 $ExpectedPlanSha256 -Stage5 ([bool]$Stage5)
        if ($null -ne $gate) { return & $refuse $gate }
        if ([string](Get-PlanField -Source $planned -Name 'action') -notin @('delete', 'empty-dir-delete')) { return & $refuse 'plan-item-not-delete' }
        if ([string](Get-PlanField -Source $planned -Name 'recovery') -eq 'irrecoverable') {
            $irrecoverable = Get-IrrecoverableRefusal -Action ([string](Get-PlanField -Source $planned -Name 'action')) -Rule ([string](Get-PlanField -Source $planned -Name 'rule')) -ConfirmedBy $IrrecoverableConfirmedBy
            if ($null -ne $irrecoverable) { return & $refuse $irrecoverable }
            if ($null -eq $Intent) { return & $refuse 'log-required' }
        }
    }
    elseif (-not $Exempt) {
        return New-DeleteResult -Path $Path -Status 'NO-PLAN' -Reason 'a plan item or -Exempt is required'
    }
    else {
        if ($Stage5 -or -not [string]::IsNullOrWhiteSpace($ExpectedPlanSha256)) { return & $refuse 'stage5-requires-plan' }
        $document = Get-CatalogDocument -CatalogPath (Get-ResolvedCatalogPath -CatalogPath $CatalogPath)
        if ($null -eq $document -or [string]::IsNullOrWhiteSpace($CatalogId)) { return & $refuse 'exempt-not-in-catalog' }
    }
    Initialize-MaintenanceConfig

    $state = Get-PathState -Path $Path
    if ($state -eq 'absent') { return New-DeleteResult -Path $Path -Status 'absent' }
    if ($state -ne 'present') { return New-DeleteResult -Path $Path -Status 'unknown' -Reason $state }
    $canonical = Get-CanonicalPath -Path $Path
    if (-not $canonical.Ok) { return New-DeleteResult -Path $Path -Status 'unknown' -Reason ([string]$canonical.Reason) }
    $resolved = $canonical.Path
    $probe = ConvertTo-ProbePath -Path $resolved
    if ($null -eq $probe) { return New-DeleteResult -Path $Path -Status 'unknown' -Reason 'invalid-path' }
    $attributes = [System.IO.File]::GetAttributes($probe)
    $isLink = [bool]($attributes -band [System.IO.FileAttributes]::ReparsePoint)
    $denial = Get-DeleteDenial -Path $resolved -IsLink $isLink
    if ($null -ne $denial) { return New-DeleteResult -Path $Path -Status 'PROTECTED' -Reason $denial }
    if (-not (Test-CatalogPathPinned -CatalogPath $CatalogPath)) { return & $refuse 'catalog-path-mismatch' }
    $covered = $false
    $entry = $null
    $rule = ''
    if ($null -ne $planned) {
        if (-not ([string](Get-PlanField -Source $planned -Name 'path')).Equals($resolved, [System.StringComparison]::Ordinal)) {
            return & $refuse 'path-differs-from-plan'
        }
        $guardRefusal = Get-CatalogGuardRefusal -CatalogPath $CatalogPath -ResolvedPath $resolved
        if ($null -ne $guardRefusal) { return & $refuse $guardRefusal }
        $rule = [string](Get-PlanField -Source $planned -Name 'rule')
    }
    else {
        $entryVerdict = Get-CatalogEntryVerdict -Document $document -CatalogId $CatalogId -RequireExempt $true
        if (-not $entryVerdict.Ok) { return & $refuse $entryVerdict.Reason }
        $entry = $entryVerdict.Entry
        if (-not (Test-CatalogPatternMatch -Entry $entry -ResolvedPath $resolved)) { return & $refuse 'exempt-not-in-catalog' }
        $guardRefusal = Get-CatalogGuardRefusal -CatalogPath $CatalogPath -ResolvedPath $resolved -Document $document
        if ($null -ne $guardRefusal) { return & $refuse $guardRefusal }
        $covered = [string]$entry.type -cin $script:RegenerableCatalogTypes
    }

    $owner = Test-ProgramOwnedPath -Path $resolved
    if ($null -ne $owner) {
        if ($null -ne $entry) {
            $ownerRefusal = Get-OwnerCheckRefusal -Entry $entry -Owner $owner
            if ($null -ne $ownerRefusal) { return & $refuse $ownerRefusal }
        }
        if (-not $covered) {
            if ($null -ne $planned -and (Get-PlannedCoverage -Planned $planned -Resolved $resolved -CatalogPath $CatalogPath)) { $covered = $true }
            if (-not $covered) { return & $refuse 'program-owned' }
        }
    }

    $skipped = 0
    if (Test-InUseGuardEnabled) {
        $assessment = Get-InUseAssessment -Path $resolved
        if ($null -ne $assessment.Verdict) { return & $refuse ([string]$assessment.Verdict) }
        $skipped = [int]$assessment.Skipped
    }

    if ($null -ne $planned) {
        $hashes = Get-ProvenanceHashesForExecution -ConfigPath $ConfigPath -CatalogPath $CatalogPath
        if ($null -eq $hashes) { return & $refuse 'provenance-unavailable' }
        $verify = @{
            Plan              = $Plan
            ItemId            = $ItemId
            ExtraDeny         = $script:ProtectedLiterals
            CurrentHashes     = $hashes
            RequireFrozenList = ([bool]$RequireFrozenList -or [bool]$Stage5)
            Stage5            = $Stage5
        }
        if ($PSBoundParameters.ContainsKey('ExpectedPlanSha256')) { $verify.ExpectedPlanSha256 = $ExpectedPlanSha256 }
        if ($PSBoundParameters.ContainsKey('SyncRoots')) { $verify.SyncRoots = $SyncRoots }
        if ($PSBoundParameters.ContainsKey('CurrentFrozenListSha256')) { $verify.CurrentFrozenListSha256 = $CurrentFrozenListSha256 }
        if ($PSBoundParameters.ContainsKey('IrrecoverableConfirmedBy')) { $verify.IrrecoverableConfirmedBy = $IrrecoverableConfirmedBy }
        $verdict = Test-PlanItemExecutable @verify
        if (-not $verdict.Ok) { return & $refuse ([string]$verdict.Reason) }
        $live = $verdict.Snapshot
        if ($null -eq $live) { return & $refuse 'state-unknown' }
        $strictRule = (@(Get-RuleTokens -Rule $rule | Where-Object { $_ -cne 'secrets-accepted' })) -join ' '
        $recorded = [pscustomobject]@{
            Kind               = [string](Get-PlanField -Source $planned -Name 'kind')
            Unverifiable       = [int](Get-PlanField -Source $planned -Name 'unverifiable')
            SecretShaped       = [int](Get-PlanField -Source $planned -Name 'secret_shaped')
            LinksInside        = [int](Get-PlanField -Source $planned -Name 'links_inside')
            ProtectedCount     = [int](Get-PlanField -Source $planned -Name 'protected_count')
            ProtectedHardCount = [int]$live.ProtectedHardCount
            DevTreeCount       = [int]$live.DevTreeCount
            SecretSetSha256    = $live.SecretSetSha256
            DevTreeSetSha256   = $live.DevTreeSetSha256
            GitDirCount        = [int]$live.GitDirCount
            GitDirSetSha256    = $live.GitDirSetSha256
        }
        $strict = Get-DescendantRefusal -Snapshot $recorded -Rule $strictRule
        if ($null -ne $strict) { return & $refuse $strict }
        $walkSource = $live
    }
    else {
        $snapshot = Get-PathSnapshot -Path $resolved -ExtraDeny $script:ProtectedLiterals
        $walkSource = $snapshot
        if ($snapshot.State -ne 'present') { return & $refuse $(if ($snapshot.Kind -eq 'directory') { 'unverifiable-descendants' } else { 'state-unknown' }) }
        $refusal = Get-DescendantRefusal -Snapshot $snapshot -Rule ''
        if ($null -ne $refusal) { return & $refuse $refusal }
        $newest = Get-SnapshotNewestUtc -Snapshot $snapshot
        $now = ([datetime](& $script:ExemptClock)).ToUniversalTime()
        $minimumAge = 0
        if (-not [int]::TryParse([string]$entry.minAgeDays, [ref]$minimumAge) -or $minimumAge -lt 0) { return & $refuse 'exempt-entry-invalid' }
        if ($null -eq $newest -or $newest -ge $now.AddDays(-$minimumAge)) { return & $refuse 'exempt-age' }
    }

    $guard = $null
    if ([string]$walkSource.Kind -eq 'directory') {
        $guard = New-DeleteWalkGuard -Snapshot $walkSource -Resolved $resolved
        if ($null -eq $guard) { return & $refuse 'state-unknown' }
    }

    if ($null -ne $Intent) {
        try { Write-ExecutionIntent -Intent $Intent }
        catch { return & $refuse 'intent-not-logged' }
    }

    $action = 'delete'
    if ($null -ne $planned) { $action = [string](Get-PlanField -Source $planned -Name 'action') }
    $outcome = $null
    try { $outcome = [FsSafe]::Delete($probe, $resolved, ($action -eq 'empty-dir-delete'), $guard) }
    catch { $outcome = $null }
    $after = Get-PathState -Path $resolved
    $deleted = $null -ne $outcome -and $outcome.Deleted
    if ($null -ne $outcome -and $outcome.Moved) {
        return New-DeleteResult -Path $Path -Status 'moved' -Reason 'moved-elsewhere' -Skipped $skipped -MovedTo ([string]$outcome.MovedTo)
    }
    $abort = 'delete-failed'
    if ($null -ne $outcome -and -not [string]::IsNullOrEmpty([string]$outcome.Abort)) { $abort = [string]$outcome.Abort }
    if ($isLink) {
        if ($after -eq 'absent' -and $deleted) { return New-DeleteResult -Path $Path -Status 'link removed' -Skipped $skipped }
        return New-DeleteResult -Path $Path -Status 'LEFT' -Reason $abort -Skipped $skipped
    }
    if ($after -eq 'absent' -and $deleted) { return New-DeleteResult -Path $Path -Status 'removed' -Skipped $skipped }
    if ($after -eq 'absent') { return New-DeleteResult -Path $Path -Status 'unknown' -Reason 'vanished-not-deleted' -Skipped $skipped }
    if ($after -eq 'present') { return New-DeleteResult -Path $Path -Status 'LEFT' -Reason $abort -Skipped $skipped }
    New-DeleteResult -Path $Path -Status 'unknown' -Reason $after -Skipped $skipped
}

function ConvertTo-DeleteLogStatus {
    param([string]$Status, [string]$Reason)
    switch -CaseSensitive ($Status) {
        'removed' { return [pscustomobject]@{ Status = 'ok'; Reason = $Reason } }
        'link removed' { return [pscustomobject]@{ Status = 'ok'; Reason = $Reason } }
        'absent' { return [pscustomobject]@{ Status = 'skipped'; Reason = 'absent' } }
        'LEFT' { return [pscustomobject]@{ Status = 'failed'; Reason = $(if ([string]::IsNullOrEmpty($Reason)) { 'left-in-place' } else { 'left-in-place:' + $Reason }) } }
        'moved' { return [pscustomobject]@{ Status = 'failed'; Reason = 'moved-elsewhere' } }
        'unknown' { return [pscustomobject]@{ Status = 'unknown'; Reason = $Reason } }
        'PROTECTED' { return [pscustomobject]@{ Status = 'refused'; Reason = $Reason } }
        'REFUSED' { return [pscustomobject]@{ Status = 'refused'; Reason = $Reason } }
        'NO-PLAN' { return [pscustomobject]@{ Status = 'refused'; Reason = 'no-plan' } }
        default { return [pscustomobject]@{ Status = 'unknown'; Reason = ('unmapped-status:' + $Status) } }
    }
}

function Get-PlanLogSha256 {
    param($Plan, [string]$ExpectedPlanSha256)
    if ($null -ne $Plan) {
        try {
            $validated = Get-ValidatedPlan -Plan $Plan
            if ($validated.Check.Valid) { return [string]$validated.Check.ComputedSha256 }
        }
        catch { $null = $_ }
    }
    if ($ExpectedPlanSha256 -match '^[0-9A-Fa-f]{64}$') { return $ExpectedPlanSha256.ToLowerInvariant() }
    return ''
}

function Invoke-SafeDelete {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)][string]$Path,
        $Plan = $null,
        [string]$ItemId = '',
        [switch]$Exempt,
        [string]$CatalogId = '',
        [string]$CatalogPath = '',
        [string]$ConfigPath = '',
        [string[]]$SyncRoots,
        [string]$CurrentFrozenListSha256,
        [switch]$RequireFrozenList,
        [string]$ExpectedPlanSha256,
        [switch]$Stage5,
        [string]$IrrecoverableConfirmedBy,
        $ExecutionLog = $null,
        [string]$Lot = 'unassigned'
    )
    $forward = @{}
    foreach ($key in $PSBoundParameters.Keys) {
        if ($key -notin @('ExecutionLog', 'Lot')) { $forward[$key] = $PSBoundParameters[$key] }
    }
    if ($null -eq $ExecutionLog) {
        if (Test-ExecutionLogRequired) { return New-DeleteResult -Path $Path -Status 'REFUSED' -Reason 'log-required' }
        return Invoke-SafeDeleteCore @forward
    }
    if ($Lot -notmatch $script:ExecutionLogNamePattern -or $Lot.EndsWith('.')) {
        return New-DeleteResult -Path $Path -Status 'REFUSED' -Reason 'invalid-lot'
    }
    $planSha = Get-PlanLogSha256 -Plan $Plan -ExpectedPlanSha256 $ExpectedPlanSha256
    $planItem = Get-ExecutionLogPlanItem -Plan $Plan -ItemId $ItemId
    $bytes = $null
    $backup = ''
    $confirmation = ''
    if ($null -ne $planItem) {
        $bytes = Get-PlanField -Source $planItem -Name 'bytes'
        $backup = [string](Get-PlanField -Source $planItem -Name 'backup')
        if ([string](Get-PlanField -Source $planItem -Name 'recovery') -eq 'irrecoverable' -and $null -eq (Get-ConfirmerProblem -Text $IrrecoverableConfirmedBy)) {
            $confirmation = 'irrecoverable-confirmed-by: ' + (ConvertTo-ConfirmerText -Text $IrrecoverableConfirmedBy)
        }
    }
    $stopped = $true
    $runWide = $planSha.Length -eq 0
    try { $stopped = Test-BatchShouldStop -Log $ExecutionLog -Lot $Lot -PlanSha256 $planSha -RunWide:$runWide } catch { $stopped = $true }
    if ($stopped) {
        $result = New-DeleteResult -Path $Path -Status 'REFUSED' -Reason 'batch-stopped'
        return Register-ExecutionOutcome -Result $result -Log $ExecutionLog -Lot $Lot -Action 'delete' -Status 'refused' -Path $Path -Bytes $bytes -Backup $backup -Reason 'batch-stopped' -PlanItemId $ItemId -PlanSha256 $planSha -RunWide:$runWide
    }
    $intentReason = 'attempt'
    if ($confirmation.Length -gt 0) { $intentReason = 'attempt; ' + $confirmation }
    $intent = New-ExecutionIntent -Log $ExecutionLog -Lot $Lot -Action 'delete' -Path $Path -Bytes $bytes -Backup $backup -PlanItemId $ItemId -PlanSha256 $planSha -Reason $intentReason
    $forward['Intent'] = $intent
    $result = Invoke-SafeDeleteCore @forward
    $mapped = ConvertTo-DeleteLogStatus -Status ([string]$result.Status) -Reason ([string]$result.Reason)
    if ($confirmation.Length -gt 0 -and $intent.Written) {
        $mapped.Reason = $(if ([string]::IsNullOrEmpty([string]$mapped.Reason)) { $confirmation } else { [string]$mapped.Reason + '; ' + $confirmation })
    }
    $attemptId = ''
    if ($intent.Written) { $attemptId = $intent.AttemptId }
    if (-not [string]::IsNullOrEmpty([string]$result.MovedTo)) { $backup = [string]$result.MovedTo }
    Register-ExecutionOutcome -Result $result -Log $ExecutionLog -Lot $Lot -Action 'delete' -Status $mapped.Status -Path $Path -Bytes $bytes -Backup $backup -Reason $mapped.Reason -PlanItemId $ItemId -AttemptId $attemptId -PlanSha256 $planSha -RunWide:$runWide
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

function Get-EmptyFolderCandidates {
    [CmdletBinding()]
    param([Parameter(Mandatory)][string]$Root, [int]$MaxDepth = 6, [int]$MaxEntries = 200000)
    $rootState = Get-PathState -Path $Root
    if ($rootState -eq 'absent') { return }
    if ($rootState -ne 'present') {
        Write-Warning "empty folders under ${Root}: not checked ($rootState)"
        return
    }
    $rootNormalized = ConvertTo-DenyPath -Path $Root
    if (-not $rootNormalized.Ok) {
        Write-Warning "empty folders under ${Root}: not checked ($($rootNormalized.Reason))"
        return
    }
    $skipped = 0
    $visited = 0
    $candidates = New-Object 'System.Collections.Generic.List[object]'
    $pending = New-Object 'System.Collections.Generic.Stack[object]'
    $pending.Push([pscustomobject]@{ Path = $rootNormalized.Path; Depth = 0 })
    while ($pending.Count -gt 0) {
        $current = $pending.Pop()
        $probe = ConvertTo-ProbePath -Path $current.Path
        if ($null -eq $probe) { $skipped++; continue }
        try { $children = @(& $script:TreeEntryProvider $probe) }
        catch { $skipped++; continue }
        $visited += $children.Count
        if ($visited -gt $MaxEntries) { $skipped++; break }
        if ($children.Count -eq 0) {
            if ($current.Depth -gt 0 -and (Get-DirectoryEmptyState -Path $current.Path) -eq 'empty') {
                $candidates.Add([pscustomobject]@{ Path = $current.Path; Depth = $current.Depth; Action = 'empty-dir-delete' })
            }
            continue
        }
        if ($current.Depth -ge $MaxDepth) { continue }
        foreach ($child in $children) {
            $isDirectory = $false
            $isLink = $false
            try {
                $isDirectory = [bool]($child.Attributes -band [System.IO.FileAttributes]::Directory)
                $isLink = [bool]($child.Attributes -band [System.IO.FileAttributes]::ReparsePoint)
            }
            catch { $skipped++; continue }
            if (-not $isDirectory -or $isLink) { continue }
            $childPath = $current.Path.TrimEnd([char]'\') + '\' + [string]$child.Name
            if (Test-ProtectedPath $childPath) { continue }
            $pending.Push([pscustomobject]@{ Path = $childPath; Depth = $current.Depth + 1 })
        }
    }
    if ($skipped -gt 0) { Write-Warning "empty folders under ${Root}: skipped as unreadable or unverifiable: $skipped" }
    $candidates | Sort-Object -Property @{ Expression = 'Depth'; Descending = $true }, @{ Expression = 'Path'; Descending = $false }
}

function Remove-EmptyFolders {
    [CmdletBinding()]
    param([Parameter(Mandatory)][string]$Root, [int]$MaxDepth = 6)
    Get-EmptyFolderCandidates -Root $Root -MaxDepth $MaxDepth
}

function Get-CloudOnlyState {
    param([string]$Path)
    $all = Get-ChildItem -LiteralPath $Path -Recurse -Force -File -ErrorAction SilentlyContinue
    $offline = ($all | Where-Object { $_.Attributes -match 'Offline' }).Count
    [pscustomobject]@{ Total = $all.Count; CloudOnly = $offline; LocalOnly = ($all.Count - $offline) }
}

function Initialize-HandleProbe {
    if ('HandleProbe' -as [type]) { return }
    Add-Type -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Threading;

public sealed class HandleScanResult {
  public string Reason;
  public int Pending;
  public int Examined;
  public int TimedOut;
  public int Skipped;
  public int SkippedAccess;
  public long ElapsedMs;
  public List<int> Pids = new List<int>();
  public List<string> Names = new List<string>();
  public bool Complete { get { return Reason == null; } }
}

public static class HandleProbe {
  [DllImport("ntdll.dll")] static extern int NtQuerySystemInformation(int c, IntPtr b, int l, out int r);
  [DllImport("ntdll.dll")] static extern int NtQueryObject(IntPtr h, int c, IntPtr b, int l, out int r);
  [DllImport("kernel32.dll", SetLastError = true)] static extern IntPtr OpenProcess(int a, bool i, int pid);
  [DllImport("kernel32.dll", SetLastError = true)] static extern bool DuplicateHandle(IntPtr sp, IntPtr sh, IntPtr dp, out IntPtr dh, int a, bool i, int o);
  [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr h);
  [DllImport("kernel32.dll")] static extern IntPtr GetCurrentProcess();
  [StructLayout(LayoutKind.Sequential)]
  struct HE { public IntPtr Obj; public IntPtr Pid; public IntPtr Handle; public uint Access; public ushort CBTI; public ushort Type; public uint Attr; public uint Res; }

  public static volatile bool Stall;
  static int stallCount;
  public static int StallCount { get { return Interlocked.CompareExchange(ref stallCount, 0, 0); } set { Interlocked.Exchange(ref stallCount, value); } }
  public static int QueryTimeoutMs = 50;
  static int pending;
  static readonly HashSet<long> hungObjects = new HashSet<long>();
  public static int HungKnown { get { lock (hungObjects) { return hungObjects.Count; } } }
  public static void ClearHung() { lock (hungObjects) { hungObjects.Clear(); } }
  public static int Pending { get { return Interlocked.CompareExchange(ref pending, 0, 0); } }

  sealed class Query { public IntPtr Dup; public string Name; }

  static void RunQuery(object state) {
    Query q = (Query)state;
    try {
      if (Stall || Interlocked.Decrement(ref stallCount) >= 0) { Thread.Sleep(Timeout.Infinite); }
      int len = 0x2000;
      IntPtr b = Marshal.AllocHGlobal(len);
      try {
        int rl;
        if (NtQueryObject(q.Dup, 1, b, len, out rl) == 0) {
          short sl = Marshal.ReadInt16(b);
          IntPtr sb = Marshal.ReadIntPtr(b, 8);
          if (sb != IntPtr.Zero && sl > 0) { q.Name = Marshal.PtrToStringUni(sb, sl / 2); }
        }
      } finally { Marshal.FreeHGlobal(b); }
    } catch (Exception) { }
    finally { CloseHandle(q.Dup); Interlocked.Decrement(ref pending); }
  }

  static string NameOf(IntPtr dup, out bool timedOut) {
    Query q = new Query();
    q.Dup = dup;
    Interlocked.Increment(ref pending);
    Thread t = new Thread(new ParameterizedThreadStart(RunQuery), 262144);
    t.IsBackground = true;
    try { t.Start(q); }
    catch (Exception) { Interlocked.Decrement(ref pending); CloseHandle(dup); timedOut = false; return null; }
    if (!t.Join(QueryTimeoutMs)) { timedOut = true; return null; }
    timedOut = false;
    return q.Name;
  }

  static int DetectFileType(long start, long cnt, int es, long handleValue) {
    int me = Process.GetCurrentProcess().Id;
    for (long i = 0; i < cnt; i++) {
      HE e = (HE)Marshal.PtrToStructure((IntPtr)(start + i * es), typeof(HE));
      if ((int)e.Pid == me && (long)e.Handle == handleValue) { return e.Type; }
    }
    return -1;
  }

  static void ScanInto(HandleScanResult res, int maxPending, int budgetMs, Stopwatch sw) {
    if (IntPtr.Size != 8) { res.Reason = "unsupported-bitness"; return; }
    int len = 0x100000;
    int rl;
    IntPtr buf = Marshal.AllocHGlobal(len);
    Dictionary<int, IntPtr> opened = new Dictionary<int, IntPtr>();
    Dictionary<long, string> known = new Dictionary<long, string>();
    FileStream anchor = null;
    try {
      try { anchor = new FileStream(typeof(object).Assembly.Location, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete); }
      catch (Exception) { anchor = null; }
      if (anchor == null) { res.Reason = "self-test-failed"; return; }
      int status = NtQuerySystemInformation(0x40, buf, len, out rl);
      while (status == unchecked((int)0xC0000004)) {
        Marshal.FreeHGlobal(buf);
        buf = IntPtr.Zero;
        len *= 2;
        if (len > 0x40000000) { res.Reason = "scan-failed"; return; }
        buf = Marshal.AllocHGlobal(len);
        status = NtQuerySystemInformation(0x40, buf, len, out rl);
      }
      if (status != 0) { res.Reason = "scan-failed"; return; }
      long cnt = (long)Marshal.ReadIntPtr(buf);
      long start = (long)buf + 16;
      int es = Marshal.SizeOf(typeof(HE));
      int fileType = DetectFileType(start, cnt, es, (long)anchor.SafeFileHandle.DangerousGetHandle());
      if (fileType < 0) { res.Reason = "self-test-failed"; return; }
      IntPtr me = GetCurrentProcess();
      for (long i = 0; i < cnt; i++) {
        if (sw.ElapsedMilliseconds > budgetMs) { res.Reason = "budget"; return; }
        HE e = (HE)Marshal.PtrToStructure((IntPtr)(start + i * es), typeof(HE));
        if (e.Type != fileType) { continue; }
        if (e.Access == 0x0012019f || e.Access == 0x001a019f || e.Access == 0x00120189 || e.Access == 0x0012008f) { res.SkippedAccess++; continue; }
        int pid = (int)e.Pid;
        if (pid <= 4) { continue; }
        long obj = (long)e.Obj;
        bool knownHung;
        lock (hungObjects) { knownHung = hungObjects.Contains(obj); }
        if (knownHung) { res.Skipped++; continue; }
        string cached;
        if (known.TryGetValue(obj, out cached)) {
          if (cached != null) { res.Pids.Add(pid); res.Names.Add(cached); }
          continue;
        }
        IntPtr hp;
        if (!opened.TryGetValue(pid, out hp)) { hp = OpenProcess(0x40, false, pid); opened[pid] = hp; }
        if (hp == IntPtr.Zero) { continue; }
        IntPtr dup;
        if (!DuplicateHandle(hp, e.Handle, me, out dup, 0, false, 0)) { continue; }
        res.Examined++;
        if (Pending >= maxPending) { CloseHandle(dup); res.Reason = "pending-limit"; return; }
        bool timedOut;
        string nm = NameOf(dup, out timedOut);
        if (timedOut) {
          lock (hungObjects) { hungObjects.Add(obj); }
          res.TimedOut++;
          if (Pending >= maxPending) { res.Reason = "pending-limit"; return; }
          continue;
        }
        known[obj] = nm;
        if (nm != null) { res.Pids.Add(pid); res.Names.Add(nm); }
      }
    } finally {
      foreach (KeyValuePair<int, IntPtr> kv in opened) { if (kv.Value != IntPtr.Zero) { CloseHandle(kv.Value); } }
      if (buf != IntPtr.Zero) { Marshal.FreeHGlobal(buf); }
      if (anchor != null) { anchor.Dispose(); }
    }
  }

  public static HandleScanResult Scan(int maxPending, int budgetMs) {
    HandleScanResult res = new HandleScanResult();
    Stopwatch sw = Stopwatch.StartNew();
    if (Pending >= maxPending) {
      res.Reason = "pending-limit";
    } else {
      try { ScanInto(res, maxPending, budgetMs, sw); }
      catch (Exception) { if (res.Reason == null) { res.Reason = "scan-failed"; } }
    }
    res.Pending = Pending;
    res.ElapsedMs = sw.ElapsedMilliseconds;
    return res;
  }

  public static List<int> Match(HandleScanResult r, string needle) {
    List<int> found = new List<int>();
    if (r == null || string.IsNullOrEmpty(needle)) { return found; }
    for (int i = 0; i < r.Names.Count; i++) {
      string name = r.Names[i];
      int at = name.IndexOf(needle, 0, StringComparison.OrdinalIgnoreCase);
      while (at >= 0) {
        int end = at + needle.Length;
        if (end == name.Length || name[end] == '\\') {
          if (!found.Contains(r.Pids[i])) { found.Add(r.Pids[i]); }
          break;
        }
        at = name.IndexOf(needle, at + 1, StringComparison.OrdinalIgnoreCase);
      }
    }
    return found;
  }
}
'@
}

function Reset-HandleSnapshot {
    $script:HandleSnapshot = $null
    $script:HandleSnapshotBuiltUtc = $null
}

function Get-HandleSnapshot {
    param([int]$MaxPending, [double]$BudgetSeconds, [double]$CacheSeconds = $script:HandleSnapshotTtlSeconds, [switch]$Fresh)
    Initialize-HandleProbe
    if (-not $Fresh -and $null -ne $script:HandleSnapshot -and $null -ne $script:HandleSnapshotBuiltUtc) {
        $age = ([datetime]::UtcNow - $script:HandleSnapshotBuiltUtc).TotalSeconds
        if ($age -ge 0 -and $age -lt $CacheSeconds) { return $script:HandleSnapshot }
    }
    $snapshot = [HandleProbe]::Scan($MaxPending, [int][math]::Max(1, [math]::Round($BudgetSeconds * 1000)))
    $previous = $script:HandleSnapshot
    $keepPrevious = (-not $snapshot.Complete) -and $null -ne $previous -and $previous.Complete -and $null -ne $script:HandleSnapshotBuiltUtc -and
        ([datetime]::UtcNow - $script:HandleSnapshotBuiltUtc).TotalSeconds -lt $CacheSeconds
    if ($keepPrevious) { return $snapshot }
    $script:HandleSnapshot = $snapshot
    $script:HandleSnapshotBuiltUtc = [datetime]::UtcNow
    $snapshot
}

function Get-PathLockScan {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)][string]$Path,
        [int]$MaxPending = $script:InUseMaxPending,
        [double]$BudgetSeconds = $script:InUseBudgetSeconds,
        [double]$CacheSeconds = $script:HandleSnapshotTtlSeconds,
        [switch]$Fresh
    )
    $result = [pscustomobject]@{ Path = $Path; Complete = $false; Reason = $null; Lockers = @(); Pending = 0; ElapsedMs = [long]0; Skipped = 0 }
    if ($env:OS -ne 'Windows_NT') { $result.Reason = 'unsupported-platform'; return $result }
    $normalized = ConvertTo-DenyPath -Path $Path
    if (-not $normalized.Ok -or $normalized.Base.StartsWith('\\')) { $result.Reason = 'unsupported-path'; return $result }
    $needle = (Resolve-DenyLongPath -Path $normalized.Path).TrimEnd([char]'\').Substring(2)
    try { $snapshot = Get-HandleSnapshot -MaxPending $MaxPending -BudgetSeconds $BudgetSeconds -CacheSeconds $CacheSeconds -Fresh:$Fresh }
    catch { $result.Reason = 'scan-failed'; return $result }
    $result.Pending = $snapshot.Pending
    $result.ElapsedMs = $snapshot.ElapsedMs
    $result.Skipped = $snapshot.Skipped + $snapshot.SkippedAccess
    $lockers = New-Object 'System.Collections.Generic.List[object]'
    foreach ($processId in @([HandleProbe]::Match($snapshot, $needle))) {
        $process = Get-Process -Id $processId -ErrorAction SilentlyContinue
        if ($process) { $lockers.Add([pscustomobject]@{ Id = $process.Id; ProcessName = $process.ProcessName; Path = $process.Path }) }
        else { $lockers.Add([pscustomobject]@{ Id = $processId; ProcessName = $null; Path = $null }) }
    }
    $result.Lockers = $lockers.ToArray()
    $result.Complete = [bool]$snapshot.Complete
    if (-not $snapshot.Complete) { $result.Reason = $snapshot.Reason }
    $result
}

function Get-PathLocker {
    param([string]$Path)
    $scan = Get-PathLockScan -Path $Path
    if (-not $scan.Complete) { Write-Warning "lock scan inconclusive for ${Path}: $($scan.Reason)" }
    $scan.Lockers
}
