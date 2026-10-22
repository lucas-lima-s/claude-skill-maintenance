param(
    [string]$ConfigPath
)

Set-StrictMode -Version Latest

$script:HhIgnoredResults = @(0x41301, 0x41303, 0x41325)
$script:HhExecutableExtensions = @('.exe', '.ps1')
$script:HhSidPattern = 'S-1-5-21-\d+-\d+-\d+-\d+'

function Format-HhMessage {
    param(
        [Parameter(Mandatory = $true)][string]$Template,
        [object[]]$Values = @()
    )
    $decoded = [regex]::Replace($Template, '\\u([0-9a-fA-F]{4})', {
            param($match)
            [string][char][Convert]::ToInt32($match.Groups[1].Value, 16)
        })
    if (@($Values).Count -eq 0) { return $decoded }
    return ($decoded -f $Values)
}

function New-HhFinding {
    param(
        [Parameter(Mandatory = $true)][string]$Check,
        [Parameter(Mandatory = $true)][ValidateSet('keep', 'candidate', 'review', 'unknown', 'not covered')][string]$Verdict,
        [Parameter(Mandatory = $true)][string]$Subject,
        [Parameter(Mandatory = $true)][string]$Detail,
        [string]$Evidence = ''
    )
    return [pscustomobject][ordered]@{
        check    = $Check
        verdict  = $Verdict
        subject  = $Subject
        detail   = $Detail
        evidence = $Evidence
    }
}

function Get-HhProperty {
    param(
        [object]$InputObject,
        [Parameter(Mandatory = $true)][string]$Name,
        [object]$Default = $null
    )
    if ($null -eq $InputObject) { return $Default }
    if ($InputObject -is [System.Collections.IDictionary]) {
        if ($InputObject.Contains($Name)) { return $InputObject[$Name] }
        return $Default
    }
    $property = $InputObject.PSObject.Properties[$Name]
    if ($null -eq $property) { return $Default }
    return $property.Value
}

function Get-HhTaskConfig {
    param([string]$Path)
    $config = @{
        scratch_root         = 'D:\scratch'
        scratch_purge_task   = 'scratch-purge'
        task_recent_run_days = 2
    }
    if ([string]::IsNullOrWhiteSpace($Path)) { return $config }
    if (-not [IO.File]::Exists($Path)) { return $config }
    $json = Get-Content -Raw -LiteralPath $Path -Encoding UTF8 | ConvertFrom-Json
    foreach ($key in @($config.Keys)) {
        $property = $json.PSObject.Properties[$key]
        if ($null -ne $property -and $null -ne $property.Value -and "$($property.Value)" -ne '') {
            $config[$key] = $property.Value
        }
    }
    return $config
}

function Test-HhElevated {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Test-HhPathExists {
    param([Parameter(Mandatory = $true)][string]$Path)
    if ($Path -match '[\\/]') {
        return ([IO.File]::Exists($Path) -or [IO.Directory]::Exists($Path))
    }
    $found = Get-Command -Name $Path -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    return ($null -ne $found)
}

function ConvertTo-HhResultCode {
    param([object]$Value)
    if ($null -eq $Value) { return [int64]0 }
    return ([int64]$Value -band [int64]4294967295)
}

function Format-HhResultCode {
    param([object]$Value)
    return ('0x{0:X8}' -f (ConvertTo-HhResultCode -Value $Value))
}

function Split-HhArguments {
    param([string]$Text)
    $tokens = New-Object System.Collections.Generic.List[string]
    if ([string]::IsNullOrWhiteSpace($Text)) { return @() }
    foreach ($match in [regex]::Matches($Text, '"([^"]*)"|(\S+)')) {
        if ($match.Groups[1].Success) { $tokens.Add($match.Groups[1].Value) } else { $tokens.Add($match.Groups[2].Value) }
    }
    return $tokens.ToArray()
}

function Expand-HhToken {
    param([string]$Text)
    if ([string]::IsNullOrEmpty($Text)) { return '' }
    return [Environment]::ExpandEnvironmentVariables($Text.Trim().Trim('"'))
}

function Test-HhRootedPath {
    param([string]$Path)
    return ($Path -match '^[A-Za-z]:[\\/]' -or $Path -match '^\\\\')
}

function Get-HhActionTargets {
    param([object]$Action)
    $targets = New-Object System.Collections.Generic.List[object]
    $execute = Expand-HhToken -Text ([string](Get-HhProperty -InputObject $Action -Name 'Execute' -Default ''))
    if ($execute -ne '') {
        $targets.Add([pscustomobject]@{ Path = $execute; Kind = 'execute' })
    }
    $arguments = [string](Get-HhProperty -InputObject $Action -Name 'Arguments' -Default '')
    foreach ($token in @(Split-HhArguments -Text $arguments)) {
        $expanded = Expand-HhToken -Text $token
        if (-not (Test-HhRootedPath -Path $expanded)) { continue }
        $extension = [IO.Path]::GetExtension($expanded).ToLowerInvariant()
        if ($script:HhExecutableExtensions -contains $extension) {
            $targets.Add([pscustomobject]@{ Path = $expanded; Kind = 'argument' })
        }
    }
    return $targets.ToArray()
}

function Get-HhMissingTargets {
    param(
        [object]$Task,
        [scriptblock]$Exists = { param($path) Test-HhPathExists -Path $path }
    )
    $missing = New-Object System.Collections.Generic.List[string]
    foreach ($action in @(Get-HhProperty -InputObject $Task -Name 'Actions' -Default @())) {
        if ($null -eq $action) { continue }
        if ([bool](Get-HhProperty -InputObject $action -Name 'IsCom' -Default $false)) { continue }
        foreach ($target in @(Get-HhActionTargets -Action $action)) {
            if ($target.Path -match '%[^%]+%') { continue }
            if (-not (& $Exists $target.Path)) {
                if (-not $missing.Contains($target.Path)) { $missing.Add($target.Path) }
            }
        }
    }
    return $missing.ToArray()
}

function Get-HhFullTaskName {
    param([object]$Task)
    $path = [string](Get-HhProperty -InputObject $Task -Name 'Path' -Default '\')
    $name = [string](Get-HhProperty -InputObject $Task -Name 'Name' -Default '')
    if (-not $path.EndsWith('\')) { $path = $path + '\' }
    return ($path + $name)
}

function Get-HhRunTimeState {
    param(
        [object]$LastRunTime,
        [datetime]$Now,
        [int]$RecentDays
    )
    if ($null -eq $LastRunTime) { return 'never' }
    $run = [datetime]$LastRunTime
    if ($run.Year -lt 2000) { return 'never' }
    if (($Now - $run).TotalDays -gt $RecentDays) { return 'stale' }
    return 'recent'
}

function Format-HhRunTime {
    param([object]$LastRunTime)
    if ($null -eq $LastRunTime) { return 'never' }
    $run = [datetime]$LastRunTime
    if ($run.Year -lt 2000) { return 'never' }
    return $run.ToString('yyyy-MM-ddTHH:mm:ss')
}

function ConvertTo-HhNormalizedPath {
    param([string]$Path)
    if ([string]::IsNullOrEmpty($Path)) { return '' }
    return $Path.Trim().Trim('"').Replace('/', '\').TrimEnd('\').ToLowerInvariant()
}

function Test-HhTempEnvironment {
    param(
        [object]$Values,
        [string]$ScratchRoot
    )
    $check = 'task-health.temp-env'
    if ([string]::IsNullOrWhiteSpace($ScratchRoot)) {
        return @(New-HhFinding -Check $check -Verdict 'not covered' -Subject 'TEMP/TMP' `
                -Detail (Format-HhMessage 'scratch_root n\u00e3o configurado; a verifica\u00e7\u00e3o de TEMP/TMP n\u00e3o foi feita (SETUP.md).'))
    }
    $expected = Join-Path $ScratchRoot 'tmp'
    $expectedNormalized = ConvertTo-HhNormalizedPath -Path $expected
    $findings = New-Object System.Collections.Generic.List[object]
    foreach ($name in @('TEMP', 'TMP')) {
        $entry = Get-HhProperty -InputObject $Values -Name $name
        $raw = [string](Get-HhProperty -InputObject $entry -Name 'Raw' -Default '')
        $expanded = [string](Get-HhProperty -InputObject $entry -Name 'Expanded' -Default '')
        $subject = 'HKCU\Environment\' + $name
        $evidence = 'raw=' + $raw + '; expanded=' + $expanded + '; expected=' + $expected
        if ($null -eq $entry -or $raw -eq '') {
            $findings.Add((New-HhFinding -Check $check -Verdict 'review' -Subject $subject `
                        -Detail (Format-HhMessage 'O valor {0} do usu\u00e1rio n\u00e3o est\u00e1 definido; o esperado \u00e9 {1}.' @($name, $expected)) `
                        -Evidence $evidence))
            continue
        }
        if ((ConvertTo-HhNormalizedPath -Path $expanded) -ne $expectedNormalized) {
            $findings.Add((New-HhFinding -Check $check -Verdict 'review' -Subject $subject `
                        -Detail (Format-HhMessage '{0} do usu\u00e1rio aponta para {1}, fora de {2}; o scratch n\u00e3o recebe os tempor\u00e1rios e a purga n\u00e3o os alcan\u00e7a.' @($name, $expanded, $expected)) `
                        -Evidence $evidence))
        }
    }
    return $findings.ToArray()
}

function Test-HhScratchTask {
    param(
        [object]$Task,
        [string]$TaskName,
        [datetime]$Now,
        [int]$RecentDays = 2,
        [bool]$Elevated = $true,
        [scriptblock]$Exists = { param($path) Test-HhPathExists -Path $path }
    )
    $check = 'task-health.scratch-purge'
    if ($null -eq $Task) {
        if ($Elevated) {
            return @(New-HhFinding -Check $check -Verdict 'review' -Subject $TaskName `
                    -Detail (Format-HhMessage 'A tarefa agendada {0} n\u00e3o existe; o scratch deixou de ser purgado automaticamente.' @($TaskName)))
        }
        return @(New-HhFinding -Check $check -Verdict 'unknown' -Subject $TaskName `
                -Detail (Format-HhMessage 'A tarefa {0} n\u00e3o foi encontrada, mas a sess\u00e3o n\u00e3o est\u00e1 elevada e tarefas protegidas ficam invis00edveis; n\u00e3o d\u00e1 para afirmar que ela n\u00e3o existe.' @($TaskName)))
    }
    $findings = New-Object System.Collections.Generic.List[object]
    $subject = Get-HhFullTaskName -Task $Task
    $code = ConvertTo-HhResultCode -Value (Get-HhProperty -InputObject $Task -Name 'LastTaskResult' -Default 0)
    $lastRun = Get-HhProperty -InputObject $Task -Name 'LastRunTime'
    $evidence = 'LastTaskResult=' + (Format-HhResultCode -Value $code) + '; LastRunTime=' + (Format-HhRunTime -LastRunTime $lastRun)
    if (-not [bool](Get-HhProperty -InputObject $Task -Name 'Enabled' -Default $false)) {
        $findings.Add((New-HhFinding -Check $check -Verdict 'review' -Subject $subject `
                    -Detail (Format-HhMessage 'A tarefa de purga do scratch est\u00e1 desabilitada.') -Evidence $evidence))
    }
    if ($code -ne 0 -and $script:HhIgnoredResults -notcontains $code) {
        $findings.Add((New-HhFinding -Check $check -Verdict 'review' -Subject $subject `
                    -Detail (Format-HhMessage 'A \u00faltima execu\u00e7\u00e3o da purga do scratch falhou com o c\u00f3digo {0}.' @((Format-HhResultCode -Value $code))) -Evidence $evidence))
    }
    $state = Get-HhRunTimeState -LastRunTime $lastRun -Now $Now -RecentDays $RecentDays
    if ($state -eq 'never') {
        $findings.Add((New-HhFinding -Check $check -Verdict 'review' -Subject $subject `
                    -Detail (Format-HhMessage 'A purga do scratch nunca executou.') -Evidence $evidence))
    }
    elseif ($state -eq 'stale') {
        $findings.Add((New-HhFinding -Check $check -Verdict 'review' -Subject $subject `
                    -Detail (Format-HhMessage 'A purga do scratch n\u00e3o executa h\u00e1 mais de {0} dias.' @($RecentDays)) -Evidence $evidence))
    }
    foreach ($path in @(Get-HhMissingTargets -Task $Task -Exists $Exists)) {
        $findings.Add((New-HhFinding -Check $check -Verdict 'review' -Subject $subject `
                    -Detail (Format-HhMessage 'A a\u00e7\u00e3o da purga cita um caminho que n\u00e3o existe mais: {0}. A tarefa falha em sil\u00eancio at\u00e9 ser corrigida.' @($path)) `
                    -Evidence ('missing=' + $path)))
    }
    return $findings.ToArray()
}

function Get-HhOrphanSids {
    param(
        [object]$Task,
        [string[]]$KnownSids
    )
    $text = (Get-HhFullTaskName -Task $Task)
    $orphans = New-Object System.Collections.Generic.List[string]
    foreach ($match in [regex]::Matches($text, $script:HhSidPattern)) {
        $known = $false
        foreach ($sid in @($KnownSids)) {
            if ([string]::Equals($sid, $match.Value, [StringComparison]::OrdinalIgnoreCase)) { $known = $true; break }
        }
        if (-not $known -and -not $orphans.Contains($match.Value)) { $orphans.Add($match.Value) }
    }
    return $orphans.ToArray()
}

function Test-HhTaskHealth {
    param(
        [object[]]$Tasks,
        [string[]]$KnownSids,
        [bool]$Elevated,
        [datetime]$Now,
        [scriptblock]$Exists = { param($path) Test-HhPathExists -Path $path }
    )
    $check = 'task-health.scheduled-tasks'
    if (-not $Elevated) {
        return @(New-HhFinding -Check $check -Verdict 'not covered' -Subject 'Agendador de Tarefas' `
                -Detail (Format-HhMessage 'Sess\u00e3o sem eleva\u00e7\u00e3o: tarefas protegidas ficam invis\u00edveis na enumera\u00e7\u00e3o, ent\u00e3o nada foi afirmado sobre a sa\u00fade das tarefas. Rode em uma sess\u00e3o que voc\u00ea j\u00e1 elevou (SETUP.md, se\u00e7\u00e3o 10) ou execute o comando manualmente.') `
                -Evidence 'elevated=false')
    }
    $findings = New-Object System.Collections.Generic.List[object]
    $sidsAvailable = ($null -ne $KnownSids -and @($KnownSids).Count -gt 0)
    if (-not $sidsAvailable) {
        $findings.Add((New-HhFinding -Check ($check + '.orphan-sid') -Verdict 'unknown' -Subject 'contas locais' `
                    -Detail (Format-HhMessage 'N\u00e3o foi poss\u00edvel listar as contas locais; tarefas \u00f3rf\u00e3s por SID n\u00e3o foram avaliadas.') -Evidence 'known_sids=unavailable'))
    }
    foreach ($task in @($Tasks)) {
        if ($null -eq $task) { continue }
        $subject = Get-HhFullTaskName -Task $task
        $enabled = [bool](Get-HhProperty -InputObject $task -Name 'Enabled' -Default $false)
        $code = ConvertTo-HhResultCode -Value (Get-HhProperty -InputObject $task -Name 'LastTaskResult' -Default 0)
        $lastRun = Get-HhProperty -InputObject $task -Name 'LastRunTime'
        $evidence = 'LastTaskResult=' + (Format-HhResultCode -Value $code) + '; LastRunTime=' + (Format-HhRunTime -LastRunTime $lastRun)
        if ($enabled -and $code -ne 0 -and $script:HhIgnoredResults -notcontains $code) {
            $findings.Add((New-HhFinding -Check ($check + '.last-result') -Verdict 'review' -Subject $subject `
                        -Detail (Format-HhMessage 'Tarefa habilitada cuja \u00faltima execu\u00e7\u00e3o falhou com o c\u00f3digo {0}.' @((Format-HhResultCode -Value $code))) -Evidence $evidence))
        }
        if ($enabled) {
            foreach ($path in @(Get-HhMissingTargets -Task $task -Exists $Exists)) {
                $findings.Add((New-HhFinding -Check ($check + '.missing-executable') -Verdict 'candidate' -Subject $subject `
                            -Detail (Format-HhMessage 'Tarefa habilitada cuja a\u00e7\u00e3o aponta para um caminho que n\u00e3o existe: {0}. Remover a tarefa exige item de plano pr\u00f3prio e exporta\u00e7\u00e3o do XML antes.' @($path)) `
                            -Evidence ('missing=' + $path)))
            }
        }
        if ($sidsAvailable) {
            foreach ($sid in @(Get-HhOrphanSids -Task $task -KnownSids $KnownSids)) {
                $findings.Add((New-HhFinding -Check ($check + '.orphan-sid') -Verdict 'review' -Subject $subject `
                            -Detail (Format-HhMessage 'O caminho da tarefa cont\u00e9m o SID {0}, que n\u00e3o corresponde a nenhuma conta local existente nem ao usu\u00e1rio atual (conta removida, outra instala\u00e7\u00e3o ou conta de dom\u00ednio).' @($sid)) `
                            -Evidence ('sid=' + $sid + '; enabled=' + $enabled)))
            }
        }
    }
    return $findings.ToArray()
}

function Convert-HhScheduledTask {
    param(
        [Parameter(Mandatory = $true)][object]$Task,
        [object]$Info
    )
    $actions = New-Object System.Collections.Generic.List[object]
    foreach ($action in @($Task.Actions)) {
        $execute = [string](Get-HhProperty -InputObject $action -Name 'Execute' -Default '')
        $classId = [string](Get-HhProperty -InputObject $action -Name 'ClassId' -Default '')
        $actions.Add([pscustomobject]@{
                Execute   = $execute
                Arguments = [string](Get-HhProperty -InputObject $action -Name 'Arguments' -Default '')
                IsCom     = ($execute -eq '' -and $classId -ne '')
            })
    }
    $settings = Get-HhProperty -InputObject $Task -Name 'Settings'
    return [pscustomobject]@{
        Path           = [string]$Task.TaskPath
        Name           = [string]$Task.TaskName
        Enabled        = [bool](Get-HhProperty -InputObject $settings -Name 'Enabled' -Default $true)
        LastTaskResult = (ConvertTo-HhResultCode -Value (Get-HhProperty -InputObject $Info -Name 'LastTaskResult' -Default 0))
        LastRunTime    = (Get-HhProperty -InputObject $Info -Name 'LastRunTime')
        Actions        = $actions.ToArray()
    }
}

function Get-HhScheduledTaskRecords {
    param([string]$Name)
    $params = @{ ErrorAction = 'Stop' }
    if ($Name) { $params['TaskName'] = $Name }
    $records = New-Object System.Collections.Generic.List[object]
    $failed = 0
    $tasks = @()
    try {
        $tasks = @(Get-ScheduledTask @params)
    }
    catch {
        if ($Name -and $_.FullyQualifiedErrorId -match 'NotFound') {
            return [pscustomobject]@{ Records = @(); Failed = 0 }
        }
        throw
    }
    foreach ($task in $tasks) {
        try {
            $info = Get-ScheduledTaskInfo -TaskName $task.TaskName -TaskPath $task.TaskPath -ErrorAction Stop
            $records.Add((Convert-HhScheduledTask -Task $task -Info $info))
        }
        catch {
            $failed++
        }
    }
    return [pscustomobject]@{ Records = $records.ToArray(); Failed = $failed }
}

function Get-HhTempEnvironmentValues {
    $key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment')
    if ($null -eq $key) { throw 'HKCU\Environment cannot be opened' }
    try {
        $values = @{}
        foreach ($name in @('TEMP', 'TMP')) {
            $raw = $key.GetValue($name, $null, [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
            if ($null -eq $raw) { continue }
            $values[$name] = [pscustomobject]@{ Raw = [string]$raw; Expanded = [Environment]::ExpandEnvironmentVariables([string]$raw) }
        }
        return $values
    }
    finally {
        $key.Close()
    }
}

function Get-HhKnownSids {
    $sids = New-Object System.Collections.Generic.List[string]
    foreach ($user in @(Get-LocalUser -ErrorAction Stop)) { $sids.Add($user.SID.Value) }
    $sids.Add([Security.Principal.WindowsIdentity]::GetCurrent().User.Value)
    return $sids.ToArray()
}

function Invoke-HhTasksMain {
    param([string]$ConfigPath)
    [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
    $findings = New-Object System.Collections.Generic.List[object]
    $config = Get-HhTaskConfig -Path $ConfigPath
    $now = Get-Date
    $elevated = Test-HhElevated
    $recentDays = [int]$config['task_recent_run_days']

    try {
        $values = Get-HhTempEnvironmentValues
        foreach ($finding in @(Test-HhTempEnvironment -Values $values -ScratchRoot ([string]$config['scratch_root']))) { $findings.Add($finding) }
    }
    catch {
        $findings.Add((New-HhFinding -Check 'task-health.temp-env' -Verdict 'unknown' -Subject 'TEMP/TMP' `
                    -Detail (Format-HhMessage 'Falha ao ler HKCU\Environment; TEMP/TMP n\u00e3o avaliados.') -Evidence $_.Exception.Message))
    }

    $taskName = [string]$config['scratch_purge_task']
    try {
        $query = Get-HhScheduledTaskRecords -Name $taskName
        $scratchTask = $null
        if (@($query.Records).Count -gt 0) { $scratchTask = @($query.Records)[0] }
        foreach ($finding in @(Test-HhScratchTask -Task $scratchTask -TaskName $taskName -Now $now -RecentDays $recentDays -Elevated $elevated)) { $findings.Add($finding) }
    }
    catch {
        $findings.Add((New-HhFinding -Check 'task-health.scratch-purge' -Verdict 'unknown' -Subject $taskName `
                    -Detail (Format-HhMessage 'Falha ao consultar a tarefa {0}; estado da purga desconhecido.' @($taskName)) -Evidence $_.Exception.Message))
    }

    if (-not $elevated) {
        foreach ($finding in @(Test-HhTaskHealth -Tasks @() -KnownSids @() -Elevated $false -Now $now)) { $findings.Add($finding) }
    }
    else {
        try {
            $all = Get-HhScheduledTaskRecords
            $known = $null
            try { $known = Get-HhKnownSids } catch { $known = $null }
            foreach ($finding in @(Test-HhTaskHealth -Tasks @($all.Records) -KnownSids $known -Elevated $true -Now $now)) { $findings.Add($finding) }
            if ($all.Failed -gt 0) {
                $findings.Add((New-HhFinding -Check 'task-health.scheduled-tasks' -Verdict 'unknown' -Subject 'Agendador de Tarefas' `
                            -Detail (Format-HhMessage '{0} tarefa(s) n\u00e3o puderam ser lidas; o estado delas \u00e9 desconhecido.' @($all.Failed)) -Evidence ('failed=' + $all.Failed)))
            }
        }
        catch {
            $findings.Add((New-HhFinding -Check 'task-health.scheduled-tasks' -Verdict 'unknown' -Subject 'Agendador de Tarefas' `
                        -Detail (Format-HhMessage 'Falha ao enumerar as tarefas agendadas; sa\u00fade das tarefas desconhecida.') -Evidence $_.Exception.Message))
        }
    }

    if ($findings.Count -eq 0) { return '[]' }
    return (ConvertTo-Json -InputObject $findings.ToArray() -Depth 4)
}

if ($MyInvocation.InvocationName -ne '.') {
    Invoke-HhTasksMain -ConfigPath $ConfigPath
}
