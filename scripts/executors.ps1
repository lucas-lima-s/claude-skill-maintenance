if (-not (Get-Command -Name Get-ValidatedPlan -ErrorAction SilentlyContinue)) {
    . (Join-Path $PSScriptRoot 'plan.ps1')
}
if (-not (Get-Command -Name Register-ExecutionOutcome -ErrorAction SilentlyContinue)) {
    . (Join-Path $PSScriptRoot 'execution_log.ps1')
}
if (-not (Get-Command -Name Get-ProvenanceHashesForExecution -ErrorAction SilentlyContinue)) {
    . (Join-Path $PSScriptRoot 'cleanup_helpers.ps1')
}

$script:PlannedClock = { [datetime]::UtcNow }
$script:PlannedRegistryDefaultAllow = @(
    'HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall\*',
    'HKCU\Software\*'
)
$script:PlannedRegistryDeny = @(
    '^hklm\\(system|sam|security|hardware|bcd00000000)(\\|$)',
    '(^|\\)(currentcontrolset|controlset\d{3})(\\|$)',
    '(^|\\)(services|drivers)(\\|$)',
    '(^|\\)profilelist(\\|$)',
    '(^|\\)(\.netframework|net framework setup|javasoft|java runtime environment|java development kit)(\\|$)',
    '^hklm\\software\\(wow6432node\\)?microsoft\\(windows nt|windows\\currentversion\\(policies|run|runonce|installer|appx))(\\|$)',
    '^hk(cu|lm)\\software\\(wow6432node\\)?(python|javasoft|eclipse adoptium|adoptopenjdk|azul systems|amazon corretto|node\.js|dotnet|powershell|powershellcore)(\\|$)',
    '^hkcu\\software\\(classes|policies|wow6432node)(\\|$)',
    '^hkcu\\software\\microsoft$',
    '^hk(cu|lm)\\software\\(wow6432node\\)?microsoft\\windows\\currentversion\\uninstall$'
)
$script:PlannedPruneMarginSeconds = 60
$script:PlannedBuildProcessPattern = '(?i)(^|[\s"\\])(build|bake)(\s|"|$)|\bcompose\b.*\b(build|up)\b'
$script:PlannedAbsentPattern = '(?i)no such|not found|unable to find|cannot find|does not exist'
$script:PlannedTaskPathPattern = '^\\([^\\\x00-\x1f*?\[\]"<>|/:]+\\)*[^\\\x00-\x1f*?\[\]"<>|/:]+$'

function Get-PlannedNow {
    param([scriptblock]$Clock)
    if ($null -eq $Clock) { $Clock = $script:PlannedClock }
    ([datetime](& $Clock)).ToUniversalTime()
}

function Invoke-PlannedProcess {
    param([string]$Command, $Arguments)
    $call = [pscustomobject]@{ ExitCode = $null; Output = @(); Error = $null }
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $info = Get-Command -Name $Command -ErrorAction Stop | Select-Object -First 1
        if ($info.CommandType -eq 'Application') {
            $raw = @(& $info.Source @Arguments 2>&1)
            $call.ExitCode = $LASTEXITCODE
            $call.Output = @($raw | ForEach-Object { [string]$_ })
        }
        else {
            $call.Output = @(& $info @Arguments)
            $call.ExitCode = 0
        }
    }
    catch {
        $call.ExitCode = 1
        $call.Error = [string]$_.Exception.Message
    }
    finally { $ErrorActionPreference = $previous }
    $call
}

function Invoke-PlannedCommand {
    param([scriptblock]$Runner, [string]$Command, $Arguments)
    $failed = { param($Message) [pscustomobject]@{ ExitCode = $null; Output = @(); Error = $Message } }
    $raw = $null
    try {
        if ($null -ne $Runner) { $raw = & $Runner $Command $Arguments }
        else { $raw = Invoke-PlannedProcess -Command $Command -Arguments $Arguments }
    }
    catch { return & $failed ([string]$_.Exception.Message) }
    $raw = @($raw | ForEach-Object { if ($_ -is [System.Collections.IDictionary]) { [pscustomobject]$_ } else { $_ } })
    $candidates = @($raw | Where-Object { $null -ne $_ -and $_ -isnot [string] -and $null -ne $_.PSObject.Properties['ExitCode'] })
    if ($candidates.Count -eq 0) { return & $failed 'runner-returned-no-result' }
    $last = $candidates[$candidates.Count - 1]
    $code = $null
    if ($null -ne $last.ExitCode) {
        $parsed = 0
        if ([int]::TryParse([string]$last.ExitCode, [ref]$parsed)) { $code = $parsed }
    }
    $errorText = $null
    if ($null -ne $last.PSObject.Properties['Error'] -and $null -ne $last.Error) { $errorText = [string]$last.Error }
    [pscustomobject]@{ ExitCode = $code; Output = @($last.Output | Where-Object { $null -ne $_ }); Error = $errorText }
}

function Test-PlannedSuccess {
    param($Call)
    $null -ne $Call.ExitCode -and [int]$Call.ExitCode -eq 0
}

function Test-PlannedAbsent {
    param($Call)
    if ($null -eq $Call.ExitCode -or [int]$Call.ExitCode -eq 0) { return $false }
    $text = (@($Call.Output | ForEach-Object { [string]$_ }) + @([string]$Call.Error)) -join ' '
    $text -match $script:PlannedAbsentPattern
}

function Get-PlannedFirstLine {
    param($Output)
    foreach ($line in @($Output)) {
        $text = ([string]$line).Trim()
        if ($text.Length -gt 0) { return $text }
    }
    return $null
}

function Get-PlannedFailureText {
    param($Call, [string]$Prefix)
    $detail = Get-PlannedFirstLine -Output $Call.Output
    if ($null -eq $detail) { $detail = [string]$Call.Error }
    if ([string]::IsNullOrWhiteSpace($detail)) { return ($Prefix + ':' + [string]$Call.ExitCode) }
    $Prefix + ':' + [string]$Call.ExitCode + ': ' + $detail
}

function New-PlannedResult {
    param([string]$Status, [string]$Reason, [string]$ItemId, [string]$Action, [string]$Backup = '', [string[]]$Command = @())
    [pscustomobject]@{
        Status       = $Status
        Reason       = $Reason
        ItemId       = $ItemId
        Action       = $Action
        Backup       = $Backup
        Command      = $Command
        Logged       = $false
        LogError     = $null
        BatchStopped = $true
    }
}

function New-PlannedPrep {
    param($Refusal = $null, [string]$Backup = '', [string]$IntentReason = 'attempt', $Data = $null)
    [pscustomobject]@{ Refusal = $Refusal; Backup = $Backup; IntentReason = $IntentReason; Data = $Data }
}

function Get-PlannedExportPath {
    param($Context, [string]$Prefix, [string]$Extension)
    $stamp = $Context.Now.ToString('yyyyMMdd\THHmmss', [System.Globalization.CultureInfo]::InvariantCulture)
    $unique = [guid]::NewGuid().ToString('N').Substring(0, 8)
    $name = $Prefix + '-' + $Context.ItemId + '-' + $stamp + '-' + $unique + $Extension
    ([string]$Context.Log.Directory).TrimEnd([char]'\') + '\' + $name
}

function ConvertTo-EngineUtc {
    param([string]$Text)
    if ([string]::IsNullOrWhiteSpace($Text)) { return $null }
    $trimmed = ($Text.Trim() -replace '(\.\d{7})\d+', '$1')
    $parsed = [datetimeoffset]::MinValue
    if (-not [datetimeoffset]::TryParse($trimmed, [System.Globalization.CultureInfo]::InvariantCulture, [System.Globalization.DateTimeStyles]::AssumeUniversal, [ref]$parsed)) { return $null }
    Format-PlanTimestamp -Value $parsed.UtcDateTime
}

function Get-DockerSizeSummary {
    param([string]$Label, $Call)
    if (-not (Test-PlannedSuccess -Call $Call)) { return ($Label + ' unavailable') }
    $text = @($Call.Output | ForEach-Object { [string]$_ }) -join "`n"
    $reclaimable = [regex]::Match($text, '(?im)^\s*Reclaimable:\s*(\S+)')
    $total = [regex]::Match($text, '(?im)^\s*Total:\s*(\S+)')
    if (-not $reclaimable.Success -and -not $total.Success) { return ($Label + ' unparsed') }
    $parts = @()
    if ($total.Success) { $parts += ('total=' + $total.Groups[1].Value) }
    if ($reclaimable.Success) { $parts += ('reclaimable=' + $reclaimable.Groups[1].Value) }
    $Label + ' ' + ($parts -join ' ')
}

function Initialize-DockerRmiAction {
    param($Context)
    $image = [string]$Context.Identity
    if ($image -cnotmatch '^sha256:[0-9a-f]{64}$') { return New-PlannedPrep -Refusal 'identity-invalid' }
    $inspect = Invoke-PlannedCommand -Runner $Context.Runner -Command 'docker' -Arguments @('image', 'inspect', '--format', '{{.Id}}', $image)
    if (-not (Test-PlannedSuccess -Call $inspect)) {
        if (Test-PlannedAbsent -Call $inspect) { return New-PlannedPrep -Refusal 'image-absent' }
        return New-PlannedPrep -Refusal 'engine-unavailable'
    }
    $current = Get-PlannedFirstLine -Output $inspect.Output
    $check = Test-PlanItemIdentity -Item $Context.Item -CurrentIdentity $current
    if (-not $check.Ok) { return New-PlannedPrep -Refusal ([string]$check.Reason) }
    $users = Invoke-PlannedCommand -Runner $Context.Runner -Command 'docker' -Arguments @('ps', '-a', '-q', '--filter', ('ancestor=' + $image))
    if (-not (Test-PlannedSuccess -Call $users)) { return New-PlannedPrep -Refusal 'in-use-unknown' }
    if ($null -ne (Get-PlannedFirstLine -Output $users.Output)) { return New-PlannedPrep -Refusal 'image-in-use' }
    New-PlannedPrep -Data ([pscustomobject]@{ Image = $image })
}

function Invoke-DockerRmiAction {
    param($Context, $Prep)
    $image = [string]$Prep.Data.Image
    $argv = @('rmi', $image)
    $run = Invoke-PlannedCommand -Runner $Context.Runner -Command 'docker' -Arguments $argv
    if ($null -eq $run.ExitCode) { return [pscustomobject]@{ Status = 'unknown'; Reason = 'docker-rmi-no-result'; Command = $argv } }
    if (-not (Test-PlannedSuccess -Call $run)) { return [pscustomobject]@{ Status = 'failed'; Reason = (Get-PlannedFailureText -Call $run -Prefix 'docker-rmi-exit'); Command = $argv } }
    $after = Invoke-PlannedCommand -Runner $Context.Runner -Command 'docker' -Arguments @('image', 'inspect', '--format', '{{.Id}}', $image)
    if (Test-PlannedAbsent -Call $after) { return [pscustomobject]@{ Status = 'removed'; Reason = $null; Command = $argv } }
    if (Test-PlannedSuccess -Call $after) { return [pscustomobject]@{ Status = 'failed'; Reason = 'image-still-present'; Command = $argv } }
    [pscustomobject]@{ Status = 'unknown'; Reason = 'verify-failed'; Command = $argv }
}

function Initialize-DockerVolumeRmAction {
    param($Context)
    $pair = ([string]$Context.Identity).Split([char]'|', 2)
    $name = $pair[0]
    if ($name -cnotmatch '^[A-Za-z0-9][A-Za-z0-9_.-]{0,254}$' -or $pair.Count -lt 2) { return New-PlannedPrep -Refusal 'identity-invalid' }
    $inspect = Invoke-PlannedCommand -Runner $Context.Runner -Command 'docker' -Arguments @('volume', 'inspect', '--format', '{{.Name}}|{{.CreatedAt}}', $name)
    if (-not (Test-PlannedSuccess -Call $inspect)) {
        if (Test-PlannedAbsent -Call $inspect) { return New-PlannedPrep -Refusal 'volume-absent' }
        return New-PlannedPrep -Refusal 'engine-unavailable'
    }
    $line = Get-PlannedFirstLine -Output $inspect.Output
    $fields = ([string]$line).Split([char]'|', 2)
    $created = $null
    if ($fields.Count -eq 2) { $created = ConvertTo-EngineUtc -Text $fields[1] }
    if ($fields.Count -ne 2 -or $null -eq $created) { return New-PlannedPrep -Refusal 'identity-unavailable' }
    $check = Test-PlanItemIdentity -Item $Context.Item -CurrentIdentity ([pscustomobject]@{ name = $fields[0]; created = $created })
    if (-not $check.Ok) { return New-PlannedPrep -Refusal ([string]$check.Reason) }
    $users = Invoke-PlannedCommand -Runner $Context.Runner -Command 'docker' -Arguments @('ps', '-a', '-q', '--filter', ('volume=' + $name))
    if (-not (Test-PlannedSuccess -Call $users)) { return New-PlannedPrep -Refusal 'in-use-unknown' }
    if ($null -ne (Get-PlannedFirstLine -Output $users.Output)) { return New-PlannedPrep -Refusal 'volume-in-use' }
    New-PlannedPrep -Data ([pscustomobject]@{ Name = $name })
}

function Invoke-DockerVolumeRmAction {
    param($Context, $Prep)
    $name = [string]$Prep.Data.Name
    $argv = @('volume', 'rm', $name)
    $run = Invoke-PlannedCommand -Runner $Context.Runner -Command 'docker' -Arguments $argv
    if ($null -eq $run.ExitCode) { return [pscustomobject]@{ Status = 'unknown'; Reason = 'docker-volume-rm-no-result'; Command = $argv } }
    if (-not (Test-PlannedSuccess -Call $run)) { return [pscustomobject]@{ Status = 'failed'; Reason = (Get-PlannedFailureText -Call $run -Prefix 'docker-volume-rm-exit'); Command = $argv } }
    $after = Invoke-PlannedCommand -Runner $Context.Runner -Command 'docker' -Arguments @('volume', 'inspect', '--format', '{{.Name}}|{{.CreatedAt}}', $name)
    if (Test-PlannedAbsent -Call $after) { return [pscustomobject]@{ Status = 'removed'; Reason = $null; Command = $argv } }
    if (Test-PlannedSuccess -Call $after) { return [pscustomobject]@{ Status = 'failed'; Reason = 'volume-still-present'; Command = $argv } }
    [pscustomobject]@{ Status = 'unknown'; Reason = 'verify-failed'; Command = $argv }
}

function Initialize-DockerBuilderPruneAction {
    param($Context)
    $cutoff = [string]$Context.Identity
    $check = Test-PlanItemIdentity -Item $Context.Item -CurrentIdentity $cutoff
    if (-not $check.Ok) { return New-PlannedPrep -Refusal ([string]$check.Reason) }
    $cutoffTime = [datetime]::ParseExact($cutoff, "yyyy-MM-dd'T'HH:mm:ss.fffffff'Z'", [System.Globalization.CultureInfo]::InvariantCulture, ([System.Globalization.DateTimeStyles]::AssumeUniversal -bor [System.Globalization.DateTimeStyles]::AdjustToUniversal))
    if ($cutoffTime -ge $Context.Now) { return New-PlannedPrep -Refusal 'cutoff-in-future' }
    $age = [long][math]::Ceiling(($Context.Now - $cutoffTime).TotalSeconds) + $script:PlannedPruneMarginSeconds
    $filter = [string]$age + 's'
    $processes = Invoke-PlannedCommand -Runner $Context.Runner -Command 'Get-CimInstance' -Arguments @{ ClassName = 'Win32_Process'; Filter = "Name = 'docker.exe'"; ErrorAction = 'Stop' }
    if (-not (Test-PlannedSuccess -Call $processes)) { return New-PlannedPrep -Refusal 'build-state-unknown' }
    foreach ($process in @($processes.Output)) {
        $commandLine = [string]$process.CommandLine
        if ($commandLine -match $script:PlannedBuildProcessPattern) { return New-PlannedPrep -Refusal 'build-in-progress' }
    }
    $before = Invoke-PlannedCommand -Runner $Context.Runner -Command 'docker' -Arguments @('buildx', 'du')
    $summary = Get-DockerSizeSummary -Label 'du-before' -Call $before
    New-PlannedPrep -IntentReason ('attempt; cutoff=' + $cutoff.Substring(0, 19) + 'Z; until=' + $filter + '; ' + $summary) -Data ([pscustomobject]@{ Filter = $filter })
}

function Invoke-DockerBuilderPruneAction {
    param($Context, $Prep)
    $filter = [string]$Prep.Data.Filter
    $argv = @('builder', 'prune', '--filter', ('until=' + $filter), '--force')
    $run = Invoke-PlannedCommand -Runner $Context.Runner -Command 'docker' -Arguments $argv
    if ($null -eq $run.ExitCode) { return [pscustomobject]@{ Status = 'unknown'; Reason = 'docker-builder-prune-no-result'; Command = $argv } }
    if (-not (Test-PlannedSuccess -Call $run)) { return [pscustomobject]@{ Status = 'failed'; Reason = (Get-PlannedFailureText -Call $run -Prefix 'docker-builder-prune-exit'); Command = $argv } }
    $after = Invoke-PlannedCommand -Runner $Context.Runner -Command 'docker' -Arguments @('buildx', 'du')
    [pscustomobject]@{ Status = 'removed'; Reason = ('pruned; ' + (Get-DockerSizeSummary -Label 'du-after' -Call $after)); Command = $argv }
}

function ConvertTo-RegExeKey {
    param([string]$Key)
    $text = $Key.Trim().Replace('/', '\').TrimEnd([char]'\')
    $aliases = [ordered]@{
        'HKEY_CURRENT_USER' = 'HKCU'; 'HKEY_LOCAL_MACHINE' = 'HKLM'; 'HKEY_CLASSES_ROOT' = 'HKCR'
        'HKEY_USERS' = 'HKU'; 'HKEY_CURRENT_CONFIG' = 'HKCC'
    }
    foreach ($long in @($aliases.GetEnumerator())) {
        if ($text.StartsWith([string]$long.Key, [System.StringComparison]::OrdinalIgnoreCase)) { $text = [string]$long.Value + $text.Substring(([string]$long.Key).Length); break }
    }
    $text -replace '^([A-Za-z]+):', '$1'
}

function Get-RegistryKeyRefusal {
    param([string]$Token)
    $segments = @($Token.Split([char]'\') | Where-Object { $_.Length -gt 0 })
    if ($segments.Count -lt 3) { return 'registry-key-too-shallow' }
    if ($segments[0] -notin @('hkcu', 'hklm')) { return 'registry-hive-not-allowed' }
    $joined = $segments -join '\'
    foreach ($pattern in $script:PlannedRegistryDeny) {
        if ($joined -match $pattern) { return 'registry-key-denied' }
    }
    return $null
}

function Test-RegistryKeyAllowed {
    param([string]$Token, [string[]]$Allow)
    foreach ($entry in @($Allow)) {
        if ([string]::IsNullOrWhiteSpace($entry)) { continue }
        $pattern = ConvertTo-RegistryKeyToken -Key $entry
        if ($pattern.EndsWith('\*')) {
            $prefix = $pattern.Substring(0, $pattern.Length - 2)
            if ($Token.StartsWith($prefix + '\', [System.StringComparison]::Ordinal)) {
                $rest = $Token.Substring($prefix.Length + 1)
                if ($rest.Length -gt 0 -and $rest.IndexOf([char]'\') -lt 0) { return $true }
            }
        }
        elseif ($Token -ceq $pattern) { return $true }
    }
    return $false
}

function Get-RegistryAllowList {
    param([string[]]$Allowed)
    if ($PSBoundParameters.ContainsKey('Allowed') -and $null -ne $Allowed) { return [pscustomobject]@{ Ok = $true; List = @($Allowed) } }
    $config = $null
    try { $config = Get-MaintenanceConfig } catch { $config = $null }
    if ($null -ne $config) {
        $property = $config.PSObject.Properties['registry_delete_allow']
        if ($null -ne $property -and $null -ne $property.Value) {
            $values = @($property.Value)
            foreach ($value in $values) {
                if ($value -isnot [string]) { return [pscustomobject]@{ Ok = $false; List = @() } }
            }
            return [pscustomobject]@{ Ok = $true; List = @($values) }
        }
    }
    [pscustomobject]@{ Ok = $true; List = @($script:PlannedRegistryDefaultAllow) }
}

function Initialize-RegistryDeleteAction {
    param($Context)
    $pair = ([string]$Context.Identity).Split([char]'|', 2)
    if ($pair.Count -lt 2) { return New-PlannedPrep -Refusal 'identity-not-pinned' }
    $token = ConvertTo-RegistryKeyToken -Key $pair[0]
    $pathToken = ConvertTo-RegistryKeyToken -Key ([string](Get-PlanField -Source $Context.Item -Name 'path'))
    if ($pathToken -cne $token) { return New-PlannedPrep -Refusal 'path-differs-from-identity' }
    $refusal = Get-RegistryKeyRefusal -Token $token
    if ($null -ne $refusal) { return New-PlannedPrep -Refusal $refusal }
    $allow = $Context.Options.Allow
    if (-not $allow.Ok) { return New-PlannedPrep -Refusal 'registry-allowlist-invalid' }
    if (-not (Test-RegistryKeyAllowed -Token $token -Allow $allow.List)) { return New-PlannedPrep -Refusal 'registry-key-not-allowed' }
    $key = ConvertTo-RegExeKey -Key $pair[0]
    $exportPath = Get-PlannedExportPath -Context $Context -Prefix 'registry' -Extension '.reg'
    $export = Invoke-PlannedCommand -Runner $Context.Runner -Command 'reg' -Arguments @('export', $key, $exportPath, '/y')
    if (-not (Test-PlannedSuccess -Call $export)) {
        if (Test-PlannedAbsent -Call $export) { return New-PlannedPrep -Refusal 'key-absent' }
        return New-PlannedPrep -Refusal 'export-failed'
    }
    $probe = ConvertTo-ProbePath -Path $exportPath
    if ($null -eq $probe -or -not [System.IO.File]::Exists($probe)) { return New-PlannedPrep -Refusal 'export-missing' }
    if ((New-Object System.IO.FileInfo $probe).Length -le 0) { return New-PlannedPrep -Refusal 'export-empty' }
    $text = $null
    try { $text = [System.IO.File]::ReadAllText($probe) } catch { return New-PlannedPrep -Refusal 'export-unreadable' }
    $exportSha = Get-RegistryExportSha256 -Text $text
    $check = Test-PlanItemIdentity -Item $Context.Item -CurrentIdentity ([pscustomobject]@{ key = $key; export_sha256 = $exportSha })
    if (-not $check.Ok) { return New-PlannedPrep -Refusal ([string]$check.Reason) -Backup $exportPath }
    New-PlannedPrep -Backup $exportPath -Data ([pscustomobject]@{ Key = $key })
}

function Invoke-RegistryDeleteAction {
    param($Context, $Prep)
    $key = [string]$Prep.Data.Key
    $argv = @('delete', $key, '/f')
    $run = Invoke-PlannedCommand -Runner $Context.Runner -Command 'reg' -Arguments $argv
    if ($null -eq $run.ExitCode) { return [pscustomobject]@{ Status = 'unknown'; Reason = 'reg-delete-no-result'; Command = $argv } }
    if (-not (Test-PlannedSuccess -Call $run)) { return [pscustomobject]@{ Status = 'failed'; Reason = (Get-PlannedFailureText -Call $run -Prefix 'reg-delete-exit'); Command = $argv } }
    $after = Invoke-PlannedCommand -Runner $Context.Runner -Command 'reg' -Arguments @('query', $key)
    if ($null -ne $after.ExitCode -and [int]$after.ExitCode -eq 1) { return [pscustomobject]@{ Status = 'removed'; Reason = $null; Command = $argv } }
    if (Test-PlannedSuccess -Call $after) { return [pscustomobject]@{ Status = 'failed'; Reason = 'key-still-present'; Command = $argv } }
    [pscustomobject]@{ Status = 'unknown'; Reason = 'verify-failed'; Command = $argv }
}

function Split-ScheduledTaskPath {
    param([string]$Path)
    if ($Path -cnotmatch $script:PlannedTaskPathPattern) { return $null }
    $cut = $Path.LastIndexOf([char]'\')
    [pscustomobject]@{ TaskPath = $Path.Substring(0, $cut + 1); TaskName = $Path.Substring($cut + 1) }
}

function Initialize-TaskDeleteAction {
    param($Context)
    $parts = Split-ScheduledTaskPath -Path ([string](Get-PlanField -Source $Context.Item -Name 'path'))
    if ($null -eq $parts) { return New-PlannedPrep -Refusal 'task-path-invalid' }
    if ($parts.TaskPath -match '(?i)^\\microsoft\\') { return New-PlannedPrep -Refusal 'task-path-system' }
    $arguments = @{ TaskPath = $parts.TaskPath; TaskName = $parts.TaskName; ErrorAction = 'Stop' }
    $query = Invoke-PlannedCommand -Runner $Context.Runner -Command 'Get-ScheduledTask' -Arguments @{ TaskPath = $parts.TaskPath; TaskName = $parts.TaskName; ErrorAction = 'SilentlyContinue' }
    if (-not (Test-PlannedSuccess -Call $query)) { return New-PlannedPrep -Refusal 'task-query-failed' }
    $tasks = @($query.Output | Where-Object { $null -ne $_ })
    if ($tasks.Count -eq 0) { return New-PlannedPrep -Refusal 'task-absent' }
    if ($tasks.Count -gt 1) { return New-PlannedPrep -Refusal 'task-ambiguous' }
    $actions = @($tasks[0].Actions | Where-Object { $null -ne $_ })
    if ($actions.Count -eq 0) { return New-PlannedPrep -Refusal 'task-action-unverifiable' }
    foreach ($action in $actions) {
        $execute = [string]$action.Execute
        if ([string]::IsNullOrWhiteSpace($execute)) { return New-PlannedPrep -Refusal 'task-action-unverifiable' }
        $expanded = [System.Environment]::ExpandEnvironmentVariables($execute.Trim()).Trim('"')
        if ($expanded.Contains('%') -or -not [System.IO.Path]::IsPathRooted($expanded)) { return New-PlannedPrep -Refusal 'task-executable-unresolved' }
        $state = Get-PathState -Path $expanded
        if ($state -eq 'present') { return New-PlannedPrep -Refusal 'task-executable-exists' }
        if ($state -ne 'absent') { return New-PlannedPrep -Refusal 'task-executable-unverifiable' }
    }
    $export = Invoke-PlannedCommand -Runner $Context.Runner -Command 'Export-ScheduledTask' -Arguments $arguments
    if (-not (Test-PlannedSuccess -Call $export)) { return New-PlannedPrep -Refusal 'export-failed' }
    $xml = (@($export.Output | Where-Object { $null -ne $_ } | ForEach-Object { [string]$_ })) -join "`n"
    if ([string]::IsNullOrWhiteSpace($xml)) { return New-PlannedPrep -Refusal 'export-empty' }
    $check = Test-PlanItemIdentity -Item $Context.Item -CurrentIdentity (Get-TaskXmlSha256 -Text $xml)
    if (-not $check.Ok) { return New-PlannedPrep -Refusal ([string]$check.Reason) }
    $exportPath = Get-PlannedExportPath -Context $Context -Prefix 'task' -Extension '.xml'
    $probe = ConvertTo-ProbePath -Path $exportPath
    try { [System.IO.File]::WriteAllText($probe, $xml, (New-Object System.Text.UTF8Encoding($false))) }
    catch { return New-PlannedPrep -Refusal 'export-not-written' }
    New-PlannedPrep -Backup $exportPath -Data ([pscustomobject]@{ TaskPath = $parts.TaskPath; TaskName = $parts.TaskName })
}

function Invoke-TaskDeleteAction {
    param($Context, $Prep)
    $arguments = @{ TaskPath = [string]$Prep.Data.TaskPath; TaskName = [string]$Prep.Data.TaskName; Confirm = $false; ErrorAction = 'Stop' }
    $argv = @('Unregister-ScheduledTask', $arguments.TaskPath, $arguments.TaskName)
    $run = Invoke-PlannedCommand -Runner $Context.Runner -Command 'Unregister-ScheduledTask' -Arguments $arguments
    if ($null -eq $run.ExitCode) { return [pscustomobject]@{ Status = 'unknown'; Reason = 'task-delete-no-result'; Command = $argv } }
    if (-not (Test-PlannedSuccess -Call $run)) { return [pscustomobject]@{ Status = 'failed'; Reason = (Get-PlannedFailureText -Call $run -Prefix 'task-delete-exit'); Command = $argv } }
    $after = Invoke-PlannedCommand -Runner $Context.Runner -Command 'Get-ScheduledTask' -Arguments @{ TaskPath = $arguments.TaskPath; TaskName = $arguments.TaskName; ErrorAction = 'SilentlyContinue' }
    if (Test-PlannedSuccess -Call $after) {
        if (@($after.Output | Where-Object { $null -ne $_ }).Count -eq 0) { return [pscustomobject]@{ Status = 'removed'; Reason = $null; Command = $argv } }
        return [pscustomobject]@{ Status = 'failed'; Reason = 'task-still-present'; Command = $argv }
    }
    [pscustomobject]@{ Status = 'unknown'; Reason = 'verify-failed'; Command = $argv }
}

function Invoke-PlannedAction {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)][string]$PlanAction,
        [Parameter(Mandatory)][string]$LogAction,
        $Plan = $null,
        [string]$ItemId = '',
        $ExecutionLog = $null,
        [string]$ExpectedPlanSha256 = '',
        [bool]$Stage5 = $false,
        [string]$Lot = 'unassigned',
        [scriptblock]$Runner,
        [scriptblock]$Clock,
        $CurrentHashes = $null,
        [string]$ConfigPath = '',
        [string]$CatalogPath = '',
        [hashtable]$Forward = @{},
        $Options = $null,
        [Parameter(Mandatory)][scriptblock]$Prepare,
        [Parameter(Mandatory)][scriptblock]$Execute
    )
    $unlogged = { param($Reason) New-PlannedResult -Status 'refused' -Reason $Reason -ItemId $ItemId -Action $PlanAction }
    if ($null -eq $ExecutionLog) { return & $unlogged 'log-required' }
    try { Assert-ExecutionLogObject -Log $ExecutionLog } catch { return & $unlogged 'log-invalid' }
    if ($Lot -notmatch $script:ExecutionLogNamePattern -or $Lot.EndsWith('.')) { return & $unlogged 'invalid-lot' }
    $validated = $null
    if ($null -ne $Plan) {
        try { $validated = Get-ValidatedPlan -Plan $Plan } catch { $validated = $null }
    }
    $planSha = ''
    $item = $null
    if ($null -ne $validated -and $validated.Check.Valid) {
        $planSha = ([string]$validated.Check.ComputedSha256).ToLowerInvariant()
        $item = $validated.Index[[string]$ItemId]
    }
    elseif ($ExpectedPlanSha256 -match '^[0-9A-Fa-f]{64}$') { $planSha = $ExpectedPlanSha256.ToLowerInvariant() }
    $runWide = $planSha.Length -eq 0
    $bytes = $null
    $path = ''
    if ($null -ne $item) {
        $bytes = Get-PlanField -Source $item -Name 'bytes'
        $path = [string](Get-PlanField -Source $item -Name 'path')
    }
    $settle = {
        param($Result, $Status, $Reason, $AttemptId)
        Register-ExecutionOutcome -Result $Result -Log $ExecutionLog -Lot $Lot -Action $LogAction -Status $Status -Path $path -Bytes $bytes -Backup ([string]$Result.Backup) -Reason $Reason -PlanItemId $ItemId -AttemptId $AttemptId -PlanSha256 $planSha -RunWide:$runWide
    }
    $refuse = {
        param($Reason, $Backup)
        $refused = New-PlannedResult -Status 'refused' -Reason $Reason -ItemId $ItemId -Action $PlanAction -Backup ([string]$Backup)
        & $settle $refused 'refused' $Reason ''
    }
    if ($null -eq $Plan) { return & $refuse 'plan-required' '' }
    if ([string]::IsNullOrWhiteSpace($ItemId)) { return & $refuse 'item-id-required' '' }
    $stopped = $true
    try { $stopped = Test-BatchShouldStop -Log $ExecutionLog -Lot $Lot -PlanSha256 $planSha -RunWide:$runWide } catch { $stopped = $true }
    if ($stopped) { return & $refuse 'batch-stopped' '' }
    if ([string]::IsNullOrWhiteSpace($ExpectedPlanSha256)) { return & $refuse 'plan-sha-required' '' }
    $hashes = $CurrentHashes
    if ($null -eq $hashes) { $hashes = Get-ProvenanceHashesForExecution -ConfigPath $ConfigPath -CatalogPath $CatalogPath }
    if ($null -eq $hashes) { return & $refuse 'provenance-unavailable' '' }
    $verify = @{
        Plan               = $Plan
        ItemId             = $ItemId
        CurrentHashes      = $hashes
        RequireFrozenList  = $Stage5
        Stage5             = $Stage5
        ExpectedPlanSha256 = $ExpectedPlanSha256
        SyncRoots          = @()
    }
    foreach ($name in @($Forward.Keys)) { $verify[$name] = $Forward[$name] }
    $verdict = Test-PlanItemExecutable @verify
    if (-not $verdict.Ok) { return & $refuse ([string]$verdict.Reason) '' }
    if ([string](Get-PlanField -Source $item -Name 'action') -cne $PlanAction) { return & $refuse 'plan-item-wrong-action' '' }
    $resolved = Resolve-ApprovedIdentity -Action $PlanAction -Identity (Get-PlanField -Source $item -Name 'approved_identity')
    if ($null -ne $resolved.Problem) { return & $refuse ([string]$resolved.Problem) '' }
    if (-not $resolved.Pinned) { return & $refuse 'identity-not-pinned' '' }
    $context = [pscustomobject]@{
        Item     = $item
        ItemId   = $ItemId
        Identity = [string]$resolved.Value
        Runner   = $Runner
        Log      = $ExecutionLog
        Lot      = $Lot
        Now      = (Get-PlannedNow -Clock $Clock)
        PlanSha  = $planSha
        Options  = $Options
    }
    $prep = $null
    try { $prep = & $Prepare $context }
    catch { return & $refuse ('prepare-failed: ' + [string]$_.Exception.Message) '' }
    if (-not [string]::IsNullOrEmpty([string]$prep.Refusal)) { return & $refuse ([string]$prep.Refusal) ([string]$prep.Backup) }
    $intent = New-ExecutionIntent -Log $ExecutionLog -Lot $Lot -Action $LogAction -Path $path -Bytes $bytes -Backup ([string]$prep.Backup) -PlanItemId $ItemId -PlanSha256 $planSha -Reason ([string]$prep.IntentReason)
    try { Write-ExecutionIntent -Intent $intent }
    catch { return & $refuse 'intent-not-logged' ([string]$prep.Backup) }
    $outcome = $null
    try { $outcome = & $Execute $context $prep }
    catch { $outcome = [pscustomobject]@{ Status = 'unknown'; Reason = ('execute-threw: ' + [string]$_.Exception.Message); Command = @() } }
    $status = [string]$outcome.Status
    if ($status -notin @('removed', 'failed', 'unknown')) { $status = 'unknown' }
    $logStatus = switch ($status) { 'removed' { 'ok' } 'failed' { 'failed' } default { 'unknown' } }
    $result = New-PlannedResult -Status $status -Reason ([string]$outcome.Reason) -ItemId $ItemId -Action $PlanAction -Backup ([string]$prep.Backup) -Command ([string[]]@($outcome.Command))
    & $settle $result $logStatus ([string]$outcome.Reason) $intent.AttemptId
}

function Invoke-PlannedDockerRmi {
    [CmdletBinding()]
    param(
        $Plan = $null,
        [string]$ItemId = '',
        $ExecutionLog = $null,
        [string]$ExpectedPlanSha256 = '',
        [switch]$Stage5,
        [string]$Lot = 'unassigned',
        [scriptblock]$Runner,
        [scriptblock]$Clock,
        $CurrentHashes = $null,
        [string]$ConfigPath = '',
        [string]$CatalogPath = '',
        [string]$CurrentFrozenListSha256
    )
    $forward = @{}
    if ($PSBoundParameters.ContainsKey('CurrentFrozenListSha256')) { $forward['CurrentFrozenListSha256'] = $CurrentFrozenListSha256 }
    Invoke-PlannedAction -PlanAction 'docker-rmi' -LogAction 'docker-rm' -Plan $Plan -ItemId $ItemId -ExecutionLog $ExecutionLog -ExpectedPlanSha256 $ExpectedPlanSha256 -Stage5 ([bool]$Stage5) -Lot $Lot -Runner $Runner -Clock $Clock -CurrentHashes $CurrentHashes -ConfigPath $ConfigPath -CatalogPath $CatalogPath -Forward $forward -Prepare ${function:Initialize-DockerRmiAction} -Execute ${function:Invoke-DockerRmiAction}
}

function Invoke-PlannedDockerVolumeRm {
    [CmdletBinding()]
    param(
        $Plan = $null,
        [string]$ItemId = '',
        $ExecutionLog = $null,
        [string]$ExpectedPlanSha256 = '',
        [switch]$Stage5,
        [string]$Lot = 'unassigned',
        [scriptblock]$Runner,
        [scriptblock]$Clock,
        $CurrentHashes = $null,
        [string]$ConfigPath = '',
        [string]$CatalogPath = '',
        [string]$CurrentFrozenListSha256
    )
    $forward = @{}
    if ($PSBoundParameters.ContainsKey('CurrentFrozenListSha256')) { $forward['CurrentFrozenListSha256'] = $CurrentFrozenListSha256 }
    Invoke-PlannedAction -PlanAction 'docker-volume-rm' -LogAction 'docker-rm' -Plan $Plan -ItemId $ItemId -ExecutionLog $ExecutionLog -ExpectedPlanSha256 $ExpectedPlanSha256 -Stage5 ([bool]$Stage5) -Lot $Lot -Runner $Runner -Clock $Clock -CurrentHashes $CurrentHashes -ConfigPath $ConfigPath -CatalogPath $CatalogPath -Forward $forward -Prepare ${function:Initialize-DockerVolumeRmAction} -Execute ${function:Invoke-DockerVolumeRmAction}
}

function Invoke-PlannedDockerBuilderPrune {
    [CmdletBinding()]
    param(
        $Plan = $null,
        [string]$ItemId = '',
        $ExecutionLog = $null,
        [string]$ExpectedPlanSha256 = '',
        [switch]$Stage5,
        [string]$Lot = 'unassigned',
        [scriptblock]$Runner,
        [scriptblock]$Clock,
        $CurrentHashes = $null,
        [string]$ConfigPath = '',
        [string]$CatalogPath = '',
        [string]$CurrentFrozenListSha256
    )
    $forward = @{}
    if ($PSBoundParameters.ContainsKey('CurrentFrozenListSha256')) { $forward['CurrentFrozenListSha256'] = $CurrentFrozenListSha256 }
    Invoke-PlannedAction -PlanAction 'docker-builder-prune' -LogAction 'docker-rm' -Plan $Plan -ItemId $ItemId -ExecutionLog $ExecutionLog -ExpectedPlanSha256 $ExpectedPlanSha256 -Stage5 ([bool]$Stage5) -Lot $Lot -Runner $Runner -Clock $Clock -CurrentHashes $CurrentHashes -ConfigPath $ConfigPath -CatalogPath $CatalogPath -Forward $forward -Prepare ${function:Initialize-DockerBuilderPruneAction} -Execute ${function:Invoke-DockerBuilderPruneAction}
}

function Invoke-PlannedRegistryDelete {
    [CmdletBinding()]
    param(
        $Plan = $null,
        [string]$ItemId = '',
        $ExecutionLog = $null,
        [string]$ExpectedPlanSha256 = '',
        [switch]$Stage5,
        [string]$Lot = 'unassigned',
        [scriptblock]$Runner,
        [scriptblock]$Clock,
        $CurrentHashes = $null,
        [string]$ConfigPath = '',
        [string]$CatalogPath = '',
        [string]$CurrentFrozenListSha256,
        [string[]]$AllowedKeys
    )
    $forward = @{}
    if ($PSBoundParameters.ContainsKey('CurrentFrozenListSha256')) { $forward['CurrentFrozenListSha256'] = $CurrentFrozenListSha256 }
    if ($PSBoundParameters.ContainsKey('AllowedKeys')) { $allow = Get-RegistryAllowList -Allowed $AllowedKeys }
    else { $allow = Get-RegistryAllowList }
    Invoke-PlannedAction -PlanAction 'registry-delete' -LogAction 'registry-remove' -Plan $Plan -ItemId $ItemId -ExecutionLog $ExecutionLog -ExpectedPlanSha256 $ExpectedPlanSha256 -Stage5 ([bool]$Stage5) -Lot $Lot -Runner $Runner -Clock $Clock -CurrentHashes $CurrentHashes -ConfigPath $ConfigPath -CatalogPath $CatalogPath -Forward $forward -Options ([pscustomobject]@{ Allow = $allow }) -Prepare ${function:Initialize-RegistryDeleteAction} -Execute ${function:Invoke-RegistryDeleteAction}
}

function Invoke-PlannedTaskDelete {
    [CmdletBinding()]
    param(
        $Plan = $null,
        [string]$ItemId = '',
        $ExecutionLog = $null,
        [string]$ExpectedPlanSha256 = '',
        [switch]$Stage5,
        [string]$Lot = 'unassigned',
        [scriptblock]$Runner,
        [scriptblock]$Clock,
        $CurrentHashes = $null,
        [string]$ConfigPath = '',
        [string]$CatalogPath = '',
        [string]$CurrentFrozenListSha256
    )
    $forward = @{}
    if ($PSBoundParameters.ContainsKey('CurrentFrozenListSha256')) { $forward['CurrentFrozenListSha256'] = $CurrentFrozenListSha256 }
    Invoke-PlannedAction -PlanAction 'task-delete' -LogAction 'task-remove' -Plan $Plan -ItemId $ItemId -ExecutionLog $ExecutionLog -ExpectedPlanSha256 $ExpectedPlanSha256 -Stage5 ([bool]$Stage5) -Lot $Lot -Runner $Runner -Clock $Clock -CurrentHashes $CurrentHashes -ConfigPath $ConfigPath -CatalogPath $CatalogPath -Forward $forward -Prepare ${function:Initialize-TaskDeleteAction} -Execute ${function:Invoke-TaskDeleteAction}
}
