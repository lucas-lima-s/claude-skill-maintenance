[CmdletBinding()]
param(
    [string]$ConfigPath
)

Set-StrictMode -Version Latest

$script:StartupDefaults = [ordered]@{
    startup_known_debuggers = @('vsjitdebugger.exe', 'ntsd.exe', 'cdb.exe', 'windbg.exe', 'drwtsn32.exe', 'dbgx.shell.exe')
    startup_ignored_entries = @()
}

$script:StartupWarnings = New-Object System.Collections.Generic.List[object]

$script:StartupRunSources = @(
    @{
        Label = 'HKCU Run'; Prefix = 'HKCU'; Hive = 'CurrentUser'
        Path = 'Software\Microsoft\Windows\CurrentVersion\Run'
        ApprovedPath = 'Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run'
    },
    @{
        Label = 'HKLM Run'; Prefix = 'HKLM'; Hive = 'LocalMachine'
        Path = 'SOFTWARE\Microsoft\Windows\CurrentVersion\Run'
        ApprovedPath = 'SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run'
    },
    @{
        Label = 'HKLM Run (32 bits)'; Prefix = 'HKLM'; Hive = 'LocalMachine'
        Path = 'SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Run'
        ApprovedPath = 'SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run32'
    }
)

$script:StartupIfeoPaths = @(
    'SOFTWARE\Microsoft\Windows NT\CurrentVersion\Image File Execution Options',
    'SOFTWARE\WOW6432Node\Microsoft\Windows NT\CurrentVersion\Image File Execution Options'
)

$script:StartupStorePath = 'Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion\AppModel\SystemAppData'

function New-StartupFinding {
    param(
        [Parameter(Mandatory)][string]$Check,
        [Parameter(Mandatory)][ValidateSet('keep', 'candidate', 'review', 'unknown', 'not covered')][string]$Verdict,
        [string]$Subject = '',
        [string]$Detail = '',
        [string]$Evidence = ''
    )
    [pscustomobject][ordered]@{
        check    = $Check
        verdict  = $Verdict
        subject  = $Subject
        detail   = $Detail
        evidence = $Evidence
    }
}

function Get-StartupConfig {
    param([string]$Path)
    $config = [ordered]@{}
    foreach ($key in $script:StartupDefaults.Keys) { $config[$key] = @($script:StartupDefaults[$key]) }
    $problem = $null
    if (-not [string]::IsNullOrWhiteSpace($Path) -and (Test-Path -LiteralPath $Path -PathType Leaf)) {
        try {
            $raw = Get-Content -LiteralPath $Path -Raw -Encoding UTF8 | ConvertFrom-Json
            if ($null -eq $raw -or $raw -isnot [pscustomobject]) { throw 'o arquivo de configuração não é um objeto JSON' }
            foreach ($key in @($script:StartupDefaults.Keys)) {
                $property = $raw.PSObject.Properties[$key]
                if ($null -ne $property -and $null -ne $property.Value) {
                    $config[$key] = @($property.Value | ForEach-Object { [string]$_ })
                }
            }
        }
        catch { $problem = [string]$_.Exception.Message }
    }
    [pscustomobject]@{ Values = [pscustomobject]$config; Problem = $problem }
}

function Get-StartupApprovedState {
    param([AllowNull()]$FirstByte)
    if ($null -eq $FirstByte) { return 'enabled' }
    switch ([int]$FirstByte) {
        2 { return 'enabled' }
        6 { return 'enabled' }
        3 { return 'disabled' }
        7 { return 'disabled' }
        default { return 'unknown' }
    }
}

function Get-StartupStateText {
    param([string]$State)
    switch ($State) {
        'enabled' { return 'habilitada' }
        'disabled' { return 'desabilitada' }
        default { return 'estado desconhecido' }
    }
}

function Get-StartupCommandTarget {
    param([AllowNull()][string]$Command)
    if ([string]::IsNullOrWhiteSpace($Command)) { return $null }
    $text = $Command.Trim()
    $path = $null
    if ($text.StartsWith('"')) {
        $end = $text.IndexOf('"', 1)
        if ($end -gt 1) { $path = $text.Substring(1, $end - 1) }
        else { $path = $text.Substring(1) }
    }
    else {
        $pattern = '^(?<p>(?:[A-Za-z]:|%[^%]+%|\\\\).*?\.(?:exe|com|bat|cmd|lnk|scr|vbs|ahk|msc|cpl))(?=\s|$)'
        $match = [regex]::Match($text, $pattern, [System.Text.RegularExpressions.RegexOptions]::IgnoreCase)
        if ($match.Success) { $path = $match.Groups['p'].Value }
        else { $path = ($text -split '\s+', 2)[0] }
    }
    [System.Environment]::ExpandEnvironmentVariables($path)
}

function Test-StartupTargetExists {
    param(
        [AllowNull()][string]$Target,
        [Parameter(Mandatory)][scriptblock]$Exists
    )
    if ([string]::IsNullOrWhiteSpace($Target)) { return $null }
    if ($Target.Contains('%')) { return $null }
    if ($Target.Contains('\') -or $Target.Contains('/') -or $Target -match '^[A-Za-z]:') {
        return [bool](& $Exists $Target)
    }
    $names = @($Target)
    if ([System.IO.Path]::GetExtension($Target).Length -eq 0) { $names += ($Target + '.exe') }
    $dirs = New-Object System.Collections.Generic.List[string]
    $root = [string]$env:SystemRoot
    if ($root.Length -gt 0) {
        $dirs.Add((Join-Path $root 'System32'))
        $dirs.Add($root)
    }
    foreach ($entry in @(([string]$env:PATH) -split ';')) {
        if (-not [string]::IsNullOrWhiteSpace($entry)) { $dirs.Add($entry.Trim()) }
    }
    foreach ($dir in $dirs) {
        foreach ($name in $names) {
            if ([bool](& $Exists (Join-Path $dir $name))) { return $true }
        }
    }
    $false
}

function Test-StartupNameIgnored {
    param([string]$Name, [string[]]$Patterns)
    foreach ($pattern in @($Patterns)) {
        if ([string]::IsNullOrWhiteSpace($pattern)) { continue }
        if ($Name -like $pattern) { return $true }
    }
    $false
}

function Get-StartupItems {
    param($Value)
    @($Value | Where-Object { $null -ne $_ })
}

function Get-StartupInventoryFinding {
    param(
        [Parameter(Mandatory)][string]$Check,
        [Parameter(Mandatory)][string]$Subject,
        [Parameter(Mandatory)][object[]]$Rows
    )
    $enabled = @($Rows | Where-Object { $_.State -eq 'enabled' })
    $disabled = @($Rows | Where-Object { $_.State -eq 'disabled' })
    $other = @($Rows | Where-Object { $_.State -ne 'enabled' -and $_.State -ne 'disabled' })
    $names = @($Rows | ForEach-Object { $_.Name + ' (' + (Get-StartupStateText -State $_.State) + ')' }) -join '; '
    $detail = "$($Rows.Count) entrada(s): $($enabled.Count) habilitada(s), $($disabled.Count) desabilitada(s)"
    if ($other.Count -gt 0) { $detail += ", $($other.Count) com estado desconhecido" }
    $detail += ". $names"
    New-StartupFinding -Check $Check -Verdict 'keep' -Subject $Subject -Detail $detail -Evidence ("entradas=$($Rows.Count) habilitadas=$($enabled.Count)")
}

function Get-StartupEntryFindings {
    param(
        [Parameter(Mandatory)][string]$Check,
        [Parameter(Mandatory)][string]$Group,
        [object[]]$Entries,
        [Parameter(Mandatory)][scriptblock]$Exists,
        [string[]]$IgnoredEntries,
        [Parameter(Mandatory)][scriptblock]$TargetOf
    )
    $findings = New-Object System.Collections.Generic.List[object]
    $rows = New-Object System.Collections.Generic.List[object]
    foreach ($entry in @(Get-StartupItems -Value $Entries)) {
        $state = Get-StartupApprovedState -FirstByte $entry.ApprovedByte
        $rows.Add([pscustomobject]@{ Name = [string]$entry.Name; State = $state })
        if (Test-StartupNameIgnored -Name ([string]$entry.Name) -Patterns $IgnoredEntries) { continue }
        $target = & $TargetOf $entry
        $found = Test-StartupTargetExists -Target $target -Exists $Exists
        $stateText = Get-StartupStateText -State $state
        $subject = "$Group\$($entry.Name)"
        if ($null -eq $found) {
            $shown = [string]$target
            if ($shown.Length -eq 0) { $shown = '(sem destino)' }
            $findings.Add((New-StartupFinding -Check $Check -Verdict 'unknown' -Subject $subject `
                        -Detail "Não foi possível resolver o executável da entrada ($stateText): $shown." -Evidence ([string]$entry.KeyPath)))
        }
        elseif (-not $found) {
            $findings.Add((New-StartupFinding -Check $Check -Verdict 'candidate' -Subject $subject `
                        -Detail "O executável da entrada de inicialização ($stateText) não existe: $target. É resíduo de um programa removido." `
                        -Evidence ([string]$entry.KeyPath)))
        }
    }
    [pscustomobject]@{ Findings = @($findings.ToArray()); Rows = @($rows.ToArray()) }
}

function Get-StartupIfeoFindings {
    param(
        [object[]]$Entries,
        [Parameter(Mandatory)][scriptblock]$Exists,
        [string[]]$KnownDebuggers
    )
    $findings = New-Object System.Collections.Generic.List[object]
    $groups = [ordered]@{}
    foreach ($entry in @(Get-StartupItems -Value $Entries)) {
        $debugger = [string]$entry.Debugger
        if ([string]::IsNullOrWhiteSpace($debugger)) { continue }
        $target = Get-StartupCommandTarget -Command $debugger
        $leaf = ''
        if (-not [string]::IsNullOrWhiteSpace($target)) { $leaf = [System.IO.Path]::GetFileName($target.TrimEnd('\', '/')) }
        $isKnown = $false
        foreach ($known in @($KnownDebuggers)) {
            if ($leaf.Length -gt 0 -and $leaf -ieq [string]$known) { $isKnown = $true }
        }
        if ($isKnown) { continue }
        $key = ([string]$entry.Exe).ToLowerInvariant() + '|' + $debugger.ToLowerInvariant()
        if (-not $groups.Contains($key)) {
            $groups[$key] = [pscustomobject]@{ Exe = [string]$entry.Exe; Debugger = $debugger; Target = $target; Paths = (New-Object System.Collections.Generic.List[string]) }
        }
        $groups[$key].Paths.Add([string]$entry.KeyPath)
    }
    foreach ($group in $groups.Values) {
        $exe = $group.Exe
        $target = $group.Target
        $evidence = (@($group.Paths.ToArray()) -join ' ; ') + " Debugger=$($group.Debugger)"
        $found = Test-StartupTargetExists -Target $target -Exists $Exists
        if ($null -eq $found) {
            $findings.Add((New-StartupFinding -Check 'startup-ifeo' -Verdict 'unknown' -Subject $exe `
                        -Detail "O Debugger de $exe aponta para um destino que não foi possível resolver: $($group.Debugger)." -Evidence $evidence))
        }
        elseif (-not $found) {
            $findings.Add((New-StartupFinding -Check 'startup-ifeo' -Verdict 'candidate' -Subject $exe `
                        -Detail "Todo lançamento de $exe é redirecionado para $target, que não existe: o programa provavelmente não abre. É resíduo de um redirecionamento (Image File Execution Options) deixado por outro programa." `
                        -Evidence $evidence))
        }
        else {
            $findings.Add((New-StartupFinding -Check 'startup-ifeo' -Verdict 'review' -Subject $exe `
                        -Detail "Todo lançamento de $exe é redirecionado para $target (Image File Execution Options, valor Debugger). Se esse redirecionador depender de um serviço parado ou de um programa removido, $exe deixa de abrir (saída com código 1060, como no CCleaner 7 com o serviço parado); confirme se o redirecionamento é intencional." `
                        -Evidence $evidence))
        }
    }
    @($findings.ToArray())
}

function Get-StartupStoreFindings {
    param([object[]]$Tasks)
    $items = @(Get-StartupItems -Value $Tasks)
    $enabled = @($items | Where-Object { [int]$_.State -eq 2 })
    $off = $items.Count - $enabled.Count
    $families = @($enabled | ForEach-Object { [string]$_.Family } | Sort-Object -Unique)
    $names = @($enabled | Sort-Object -Property Family, TaskId | ForEach-Object { "$($_.Family)\$($_.TaskId)" }) -join '; '
    $detail = "$($enabled.Count) tarefa(s) de pacote da Store habilitada(s) em $($families.Count) pacote(s), $off desabilitada(s). As habilitadas religam sozinhas, então não são candidatas a remoção."
    if ($enabled.Count -gt 0) { $detail += " $names" }
    New-StartupFinding -Check 'startup-store-tasks' -Verdict 'keep' -Subject 'Tarefas de pacote da Store' -Detail $detail `
        -Evidence ("habilitadas=$($enabled.Count) desabilitadas=$off pacotes=$($families.Count)")
}

function Get-StartupFindings {
    param(
        [Parameter(Mandatory)][hashtable]$Data,
        [Parameter(Mandatory)]$Config,
        [Parameter(Mandatory)][scriptblock]$Exists
    )
    $findings = New-Object System.Collections.Generic.List[object]
    $ignored = @($Config.startup_ignored_entries)
    $runEntries = @(Get-StartupItems -Value $Data['RunEntries'])
    $sources = @($runEntries | ForEach-Object { [string]$_.Source } | Sort-Object -Unique)
    foreach ($source in $sources) {
        $subset = @($runEntries | Where-Object { [string]$_.Source -eq $source })
        $result = Get-StartupEntryFindings -Check 'startup-run' -Group $source -Entries $subset -Exists $Exists -IgnoredEntries $ignored `
            -TargetOf { param($entry) Get-StartupCommandTarget -Command ([string]$entry.Command) }
        foreach ($finding in @($result.Findings)) { $findings.Add($finding) }
        $findings.Add((Get-StartupInventoryFinding -Check 'startup-run' -Subject $source -Rows @($result.Rows)))
    }
    $fileEntries = @(Get-StartupItems -Value $Data['StartupFiles'])
    $scopes = @($fileEntries | ForEach-Object { [string]$_.Scope } | Sort-Object -Unique)
    foreach ($scope in $scopes) {
        $subset = @($fileEntries | Where-Object { [string]$_.Scope -eq $scope })
        $result = Get-StartupEntryFindings -Check 'startup-folder' -Group $scope -Entries $subset -Exists $Exists -IgnoredEntries $ignored `
            -TargetOf { param($entry) [string]$entry.Target }
        foreach ($finding in @($result.Findings)) { $findings.Add($finding) }
        $findings.Add((Get-StartupInventoryFinding -Check 'startup-folder' -Subject $scope -Rows @($result.Rows)))
    }
    foreach ($finding in @(Get-StartupIfeoFindings -Entries @(Get-StartupItems -Value $Data['IfeoEntries']) -Exists $Exists -KnownDebuggers @($Config.startup_known_debuggers))) {
        $findings.Add($finding)
    }
    if ($Data.ContainsKey('StoreTasks') -and $null -ne $Data['StoreTasks']) {
        $findings.Add((Get-StartupStoreFindings -Tasks @(Get-StartupItems -Value $Data['StoreTasks'])))
    }
    foreach ($problem in @(Get-StartupItems -Value $Data['Errors'])) {
        $findings.Add((New-StartupFinding -Check 'startup-collector' -Verdict 'unknown' -Subject ([string]$problem.Collector) `
                    -Detail 'Falha ao coletar esta fonte de inicialização; ela não foi avaliada.' -Evidence ([string]$problem.Message)))
    }
    @($findings.ToArray())
}

function Open-StartupRegistryKey {
    param(
        [Parameter(Mandatory)][string]$Hive,
        [Parameter(Mandatory)][string]$SubKey
    )
    $base = [Microsoft.Win32.RegistryKey]::OpenBaseKey([Microsoft.Win32.RegistryHive]$Hive, [Microsoft.Win32.RegistryView]::Registry64)
    try { $base.OpenSubKey($SubKey, $false) }
    finally { $base.Dispose() }
}

function Get-StartupFirstByte {
    param($Key, [string]$Name)
    if ($null -eq $Key) { return $null }
    $bytes = $Key.GetValue($Name)
    if ($bytes -is [byte[]] -and $bytes.Length -gt 0) { return [int]$bytes[0] }
    $null
}

function Get-StartupRunCollected {
    param([Parameter(Mandatory)]$Source)
    $key = Open-StartupRegistryKey -Hive $Source.Hive -SubKey $Source.Path
    if ($null -eq $key) { return @() }
    $approved = Open-StartupRegistryKey -Hive $Source.Hive -SubKey $Source.ApprovedPath
    $rows = New-Object System.Collections.Generic.List[object]
    try {
        foreach ($name in $key.GetValueNames()) {
            if ([string]::IsNullOrEmpty($name)) { continue }
            $raw = $key.GetValue($name, $null, [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
            $rows.Add([pscustomobject]@{
                    Source       = [string]$Source.Label
                    Name         = $name
                    Command      = [string]$raw
                    ApprovedByte = (Get-StartupFirstByte -Key $approved -Name $name)
                    KeyPath      = "$($Source.Prefix)\$($Source.Path)\$name = $raw"
                })
        }
    }
    finally {
        $key.Dispose()
        if ($null -ne $approved) { $approved.Dispose() }
    }
    @($rows.ToArray())
}

function Get-StartupFolderCollected {
    $rows = New-Object System.Collections.Generic.List[object]
    $shell = $null
    $scopes = @(
        @{
            Label = 'Pasta Inicializar do usuário'; Folder = 'Startup'; Hive = 'CurrentUser'
            ApprovedPath = 'Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\StartupFolder'
        },
        @{
            Label = 'Pasta Inicializar comum'; Folder = 'CommonStartup'; Hive = 'LocalMachine'
            ApprovedPath = 'SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\StartupFolder'
        }
    )
    foreach ($scope in $scopes) {
        $folder = [Environment]::GetFolderPath($scope.Folder)
        if ([string]::IsNullOrWhiteSpace($folder) -or -not [System.IO.Directory]::Exists($folder)) { continue }
        $approved = Open-StartupRegistryKey -Hive $scope.Hive -SubKey $scope.ApprovedPath
        try {
            foreach ($file in [System.IO.Directory]::GetFiles($folder)) {
                $leaf = [System.IO.Path]::GetFileName($file)
                if ($leaf -ieq 'desktop.ini') { continue }
                $target = $file
                if ([System.IO.Path]::GetExtension($file) -ieq '.lnk') {
                    try {
                        if ($null -eq $shell) { $shell = New-Object -ComObject WScript.Shell }
                        $target = [Environment]::ExpandEnvironmentVariables([string]$shell.CreateShortcut($file).TargetPath)
                    }
                    catch {
                        $target = $null
                        $script:StartupWarnings.Add([pscustomobject]@{ Collector = "atalho $leaf"; Message = [string]$_.Exception.Message })
                    }
                }
                $rows.Add([pscustomobject]@{
                        Scope        = [string]$scope.Label
                        Name         = $leaf
                        Path         = $file
                        Target       = $target
                        ApprovedByte = (Get-StartupFirstByte -Key $approved -Name $leaf)
                        KeyPath      = $file
                    })
            }
        }
        finally { if ($null -ne $approved) { $approved.Dispose() } }
    }
    @($rows.ToArray())
}

function Get-StartupIfeoCollected {
    $rows = New-Object System.Collections.Generic.List[object]
    foreach ($path in $script:StartupIfeoPaths) {
        $base = Open-StartupRegistryKey -Hive 'LocalMachine' -SubKey $path
        if ($null -eq $base) { continue }
        try {
            foreach ($name in $base.GetSubKeyNames()) {
                try {
                    $sub = $base.OpenSubKey($name, $false)
                    if ($null -eq $sub) { continue }
                    try {
                        $value = $sub.GetValue('Debugger', $null, [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
                        if ($null -ne $value -and -not [string]::IsNullOrWhiteSpace([string]$value)) {
                            $rows.Add([pscustomobject]@{ Exe = $name; Debugger = [string]$value; KeyPath = "HKLM\$path\$name" })
                        }
                    }
                    finally { $sub.Dispose() }
                }
                catch {
                    $script:StartupWarnings.Add([pscustomobject]@{ Collector = "IFEO $name"; Message = [string]$_.Exception.Message })
                }
            }
        }
        finally { $base.Dispose() }
    }
    @($rows.ToArray())
}

function Get-StartupStoreCollected {
    $rows = New-Object System.Collections.Generic.List[object]
    $base = Open-StartupRegistryKey -Hive 'CurrentUser' -SubKey $script:StartupStorePath
    if ($null -eq $base) { return @() }
    try {
        foreach ($family in $base.GetSubKeyNames()) {
            $familyKey = $base.OpenSubKey($family, $false)
            if ($null -eq $familyKey) { continue }
            try {
                foreach ($task in $familyKey.GetSubKeyNames()) {
                    $taskKey = $familyKey.OpenSubKey($task, $false)
                    if ($null -eq $taskKey) { continue }
                    try {
                        $state = $taskKey.GetValue('State')
                        if ($null -ne $state) {
                            $rows.Add([pscustomobject]@{ Family = $family; TaskId = $task; State = [int]$state })
                        }
                    }
                    finally { $taskKey.Dispose() }
                }
            }
            finally { $familyKey.Dispose() }
        }
    }
    finally { $base.Dispose() }
    @($rows.ToArray())
}

function Invoke-StartupAudit {
    param([string]$ConfigPath)
    $loaded = Get-StartupConfig -Path $ConfigPath
    $errors = New-Object System.Collections.Generic.List[object]
    if ($null -ne $loaded.Problem) {
        $errors.Add([pscustomobject]@{ Collector = 'configuração'; Message = "Configuração ilegível, valores padrão em uso: $($loaded.Problem)" })
    }
    $data = @{ RunEntries = @(); StartupFiles = @(); StoreTasks = $null; IfeoEntries = @(); Errors = @() }
    $runAll = New-Object System.Collections.Generic.List[object]
    foreach ($source in $script:StartupRunSources) {
        try { foreach ($row in @(Get-StartupRunCollected -Source $source)) { $runAll.Add($row) } }
        catch { $errors.Add([pscustomobject]@{ Collector = [string]$source.Label; Message = [string]$_.Exception.Message }) }
    }
    $data['RunEntries'] = @($runAll.ToArray())
    try { $data['StartupFiles'] = @(Get-StartupFolderCollected) }
    catch { $errors.Add([pscustomobject]@{ Collector = 'Pastas Inicializar'; Message = [string]$_.Exception.Message }) }
    try { $data['IfeoEntries'] = @(Get-StartupIfeoCollected) }
    catch { $errors.Add([pscustomobject]@{ Collector = 'Image File Execution Options'; Message = [string]$_.Exception.Message }) }
    try { $data['StoreTasks'] = @(Get-StartupStoreCollected) }
    catch { $errors.Add([pscustomobject]@{ Collector = 'Tarefas de pacote da Store'; Message = [string]$_.Exception.Message }) }
    foreach ($warning in @($script:StartupWarnings.ToArray())) { $errors.Add($warning) }
    $data['Errors'] = @($errors.ToArray())
    $exists = { param($path) [System.IO.File]::Exists([string]$path) }
    @(Get-StartupFindings -Data $data -Config $loaded.Values -Exists $exists)
}

if ($MyInvocation.InvocationName -ne '.') {
    [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
    if ($env:OS -ne 'Windows_NT') {
        $all = @(New-StartupFinding -Check 'startup-collector' -Verdict 'not covered' -Subject 'inicialização' `
                -Detail 'A auditoria de inicialização só existe no Windows.' -Evidence ([string]$env:OS))
    }
    else { $all = @(Invoke-StartupAudit -ConfigPath $ConfigPath) }
    ConvertTo-Json -InputObject $all -Depth 4
}
