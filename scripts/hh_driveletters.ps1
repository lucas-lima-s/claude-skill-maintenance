param([string]$ConfigPath)

$script:HhDriveCheck = 'drive-letter-reference'
$script:HhDriveRefPattern = '(?<![A-Za-z0-9])([A-Za-z]):(?=[\\/]|$)'
$script:HhSecretNamePattern = '(?i)(token|secret|passw|pwd|api[_-]?key|credential|private[_-]?key)'
$script:HhEvidenceMaxLength = 300

function New-HhFinding {
    param(
        [Parameter(Mandatory)][string]$Check,
        [Parameter(Mandatory)][string]$Verdict,
        [Parameter(Mandatory)][string]$Subject,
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

function Format-HhEvidence {
    param([string]$Name, [string]$Value)
    if ($Name -match $script:HhSecretNamePattern) { return '[valor omitido: o nome tem formato de segredo]' }
    if ($null -eq $Value) { return '' }
    if ($Value.Length -gt $script:HhEvidenceMaxLength) { return $Value.Substring(0, $script:HhEvidenceMaxLength) + '...' }
    $Value
}

function New-HhReferenceRecord {
    param(
        [Parameter(Mandatory)][string]$Location,
        [Parameter(Mandatory)][string]$Name,
        [AllowEmptyString()][string]$Value,
        [ValidateSet('auto', 'path', 'path-list', 'command-line', 'arguments')][string]$Role = 'path',
        [bool]$Dormant = $false
    )
    [pscustomobject]@{ Location = $Location; Name = $Name; Value = $Value; Role = $Role; Dormant = $Dormant }
}

function ConvertTo-HhLetter {
    param([string]$Text)
    if ([string]::IsNullOrWhiteSpace($Text)) { return $null }
    $Text.Trim().Substring(0, 1).ToUpperInvariant()
}

function Get-DriveLetterReferences {
    param([string]$Text)
    if ([string]::IsNullOrEmpty($Text)) { return @() }
    $found = New-Object 'System.Collections.Generic.List[object]'
    foreach ($match in [regex]::Matches($Text, $script:HhDriveRefPattern)) {
        $found.Add([pscustomobject]@{ Letter = $match.Groups[1].Value.ToUpperInvariant(); Index = $match.Index })
    }
    return $found.ToArray()
}

function Test-LeadingDriveReference {
    param([string]$Text, [int]$Index)
    $prefix = $Text.Substring(0, $Index)
    return ($prefix -match '^[\s"'']*(?:\\\\\?\\)?$')
}

function Split-HhRecordEntries {
    param($Record)
    $value = [string]$Record.Value
    $roleProperty = $Record.PSObject.Properties['Role']
    $role = if ($null -ne $roleProperty -and $roleProperty.Value) { [string]$roleProperty.Value } else { 'path' }
    if ($role -eq 'auto') { $role = if ($value.Contains(';')) { 'path-list' } else { 'path' } }
    if ($role -ne 'path-list') {
        return @([pscustomobject]@{ Text = $value; Role = $role; Position = 0 })
    }
    $entries = New-Object 'System.Collections.Generic.List[object]'
    $position = 0
    foreach ($part in $value.Split(';')) {
        if ([string]::IsNullOrWhiteSpace($part)) { continue }
        $position++
        $entries.Add([pscustomobject]@{ Text = $part; Role = 'path'; Position = $position })
    }
    return $entries.ToArray()
}

function Get-DriveLetterFindings {
    param(
        [object[]]$Records = @(),
        [string[]]$PresentLetters = @()
    )
    $present = New-Object 'System.Collections.Generic.HashSet[string]'
    foreach ($item in @($PresentLetters)) {
        $letter = ConvertTo-HhLetter -Text $item
        if ($null -ne $letter) { [void]$present.Add($letter) }
    }
    $findings = New-Object 'System.Collections.Generic.List[object]'
    $groups = [ordered]@{}
    foreach ($candidate in @($Records)) {
        if ($null -eq $candidate) { continue }
        $location = [string]$candidate.Location
        if (-not $groups.Contains($location)) { $groups[$location] = New-Object 'System.Collections.Generic.List[object]' }
        $groups[$location].Add($candidate)
    }
    foreach ($location in @($groups.Keys)) {
        foreach ($record in $groups[$location]) {
            foreach ($entry in @(Split-HhRecordEntries -Record $record)) {
                $absent = @(@(Get-DriveLetterReferences -Text $entry.Text) | Where-Object { -not $present.Contains($_.Letter) })
                if ($absent.Count -eq 0) { continue }
                $letters = @($absent | ForEach-Object { $_.Letter + ':' } | Select-Object -Unique)
                $functional = $false
                if ($entry.Role -ne 'arguments') {
                    foreach ($reference in $absent) {
                        if (Test-LeadingDriveReference -Text $entry.Text -Index $reference.Index) { $functional = $true; break }
                    }
                }
                $verdict = if ($functional) { 'candidate' } else { 'review' }
                $detail = $null
                if ($functional) {
                    $detail = 'Aponta para a unidade ' + ($letters -join ', ') + ', que não existe nesta máquina (sem volume nem unidade lógica); a referência é funcional e está quebrada.'
                }
                else {
                    $detail = 'Menciona a unidade ' + ($letters -join ', ') + ', ausente nesta máquina, dentro de argumentos ou texto livre; confirme se é um caminho em uso.'
                }
                $dormantProperty = $record.PSObject.Properties['Dormant']
                $dormant = ($null -ne $dormantProperty -and [bool]$dormantProperty.Value)
                if ($dormant -and $verdict -eq 'candidate') {
                    $verdict = 'review'
                    $detail += ' O item está desabilitado, então não quebra nada agora.'
                }
                $name = [string]$record.Name
                $subjectName = if ($entry.Position -gt 0) { $name + '[' + $entry.Position + ']' } else { $name }
                $findings.Add((New-HhFinding -Check $script:HhDriveCheck -Verdict $verdict -Subject ($record.Location + ': ' + $subjectName) -Detail $detail -Evidence (Format-HhEvidence -Name $name -Value $entry.Text)))
            }
        }
    }
    return $findings.ToArray()
}

function Get-HhPresentLetters {
    $letters = New-Object 'System.Collections.Generic.HashSet[string]'
    foreach ($drive in [System.IO.DriveInfo]::GetDrives()) {
        $letter = ConvertTo-HhLetter -Text $drive.Name
        if ($null -ne $letter) { [void]$letters.Add($letter) }
    }
    try {
        foreach ($volume in @(Get-Volume -ErrorAction Stop)) {
            if ($volume.DriveLetter) { [void]$letters.Add(([string]$volume.DriveLetter).ToUpperInvariant()) }
        }
    }
    catch {
        Write-Verbose ('Get-Volume indisponível: ' + $_.Exception.Message)
    }
    foreach ($psDrive in @(Get-PSDrive -PSProvider FileSystem -ErrorAction SilentlyContinue)) {
        if ($psDrive.Name.Length -eq 1) { [void]$letters.Add($psDrive.Name.ToUpperInvariant()) }
    }
    $network = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Network')
    if ($null -ne $network) {
        try {
            foreach ($name in $network.GetSubKeyNames()) {
                if ($name.Length -eq 1) { [void]$letters.Add($name.ToUpperInvariant()) }
            }
        }
        finally { $network.Close() }
    }
    return [string[]]@($letters | Sort-Object)
}

function Get-HhRegistryRecords {
    param(
        [Parameter(Mandatory)][ValidateSet('HKCU', 'HKLM')][string]$Hive,
        [Parameter(Mandatory)][string]$SubKey,
        [Parameter(Mandatory)][string]$Location,
        [string]$Role = 'path'
    )
    $root = if ($Hive -eq 'HKCU') { [Microsoft.Win32.Registry]::CurrentUser } else { [Microsoft.Win32.Registry]::LocalMachine }
    $key = $root.OpenSubKey($SubKey)
    if ($null -eq $key) { return @() }
    $records = New-Object 'System.Collections.Generic.List[object]'
    try {
        foreach ($name in $key.GetValueNames()) {
            $kind = $key.GetValueKind($name)
            if ($kind -ne [Microsoft.Win32.RegistryValueKind]::String -and $kind -ne [Microsoft.Win32.RegistryValueKind]::ExpandString) { continue }
            $value = [string]$key.GetValue($name, '', [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
            $label = if ($name.Length -eq 0) { '(Default)' } else { $name }
            $records.Add((New-HhReferenceRecord -Location $Location -Name $label -Value $value -Role $Role))
        }
    }
    finally { $key.Close() }
    return $records.ToArray()
}

function Get-HhScheduledTaskRecords {
    $records = New-Object 'System.Collections.Generic.List[object]'
    foreach ($task in @(Get-ScheduledTask -ErrorAction Stop)) {
        $dormant = ([string]$task.State -eq 'Disabled')
        $index = 0
        foreach ($action in @($task.Actions)) {
            $index++
            $base = ([string]$task.TaskPath + [string]$task.TaskName)
            $executeProperty = $action.PSObject.Properties['Execute']
            if ($null -eq $executeProperty) { continue }
            $label = $base + ' (ação ' + $index + ')'
            if ($executeProperty.Value) { $records.Add((New-HhReferenceRecord -Location 'Tarefas agendadas' -Name ($label + ' Execute') -Value ([string]$executeProperty.Value) -Role 'command-line' -Dormant $dormant)) }
            $arguments = $action.PSObject.Properties['Arguments']
            if ($null -ne $arguments -and $arguments.Value) { $records.Add((New-HhReferenceRecord -Location 'Tarefas agendadas' -Name ($label + ' Arguments') -Value ([string]$arguments.Value) -Role 'arguments' -Dormant $dormant)) }
            $working = $action.PSObject.Properties['WorkingDirectory']
            if ($null -ne $working -and $working.Value) { $records.Add((New-HhReferenceRecord -Location 'Tarefas agendadas' -Name ($label + ' WorkingDirectory') -Value ([string]$working.Value) -Role 'path' -Dormant $dormant)) }
        }
    }
    return $records.ToArray()
}

function Get-HhShortcutRecords {
    param([Parameter(Mandatory)][string]$Folder, [Parameter(Mandatory)][string]$Location)
    if (-not (Test-Path -LiteralPath $Folder -PathType Container)) { return @() }
    $records = New-Object 'System.Collections.Generic.List[object]'
    $shell = New-Object -ComObject WScript.Shell
    try {
        foreach ($file in @(Get-ChildItem -LiteralPath $Folder -Filter '*.lnk' -File -Force -ErrorAction Stop)) {
            $shortcut = $shell.CreateShortcut($file.FullName)
            try {
                if ($shortcut.TargetPath) { $records.Add((New-HhReferenceRecord -Location $Location -Name ($file.Name + ' Target') -Value ([string]$shortcut.TargetPath) -Role 'path')) }
                if ($shortcut.Arguments) { $records.Add((New-HhReferenceRecord -Location $Location -Name ($file.Name + ' Arguments') -Value ([string]$shortcut.Arguments) -Role 'arguments')) }
                if ($shortcut.WorkingDirectory) { $records.Add((New-HhReferenceRecord -Location $Location -Name ($file.Name + ' WorkingDirectory') -Value ([string]$shortcut.WorkingDirectory) -Role 'path')) }
            }
            finally { [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($shortcut) }
        }
    }
    finally { [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($shell) }
    return $records.ToArray()
}

function Get-HhCollectors {
    $collectors = @(
        @{ Location = 'HKCU\Environment'; Script = { Get-HhRegistryRecords -Hive HKCU -SubKey 'Environment' -Location 'HKCU\Environment' -Role 'auto' } },
        @{ Location = 'HKLM\Session Manager\Environment'; Script = { Get-HhRegistryRecords -Hive HKLM -SubKey 'SYSTEM\CurrentControlSet\Control\Session Manager\Environment' -Location 'HKLM\Session Manager\Environment' -Role 'auto' } },
        @{ Location = 'HKCU\User Shell Folders'; Script = { Get-HhRegistryRecords -Hive HKCU -SubKey 'Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders' -Location 'HKCU\User Shell Folders' -Role 'path' } },
        @{ Location = 'Tarefas agendadas'; Script = { Get-HhScheduledTaskRecords } },
        @{ Location = 'Startup do usuário'; Script = { Get-HhShortcutRecords -Folder ([Environment]::GetFolderPath('Startup')) -Location 'Startup do usuário' } },
        @{ Location = 'Startup comum'; Script = { Get-HhShortcutRecords -Folder ([Environment]::GetFolderPath('CommonStartup')) -Location 'Startup comum' } },
        @{ Location = 'HKCU\Run'; Script = { Get-HhRegistryRecords -Hive HKCU -SubKey 'Software\Microsoft\Windows\CurrentVersion\Run' -Location 'HKCU\Run' -Role 'command-line' } },
        @{ Location = 'HKCU\RunOnce'; Script = { Get-HhRegistryRecords -Hive HKCU -SubKey 'Software\Microsoft\Windows\CurrentVersion\RunOnce' -Location 'HKCU\RunOnce' -Role 'command-line' } },
        @{ Location = 'HKLM\Run'; Script = { Get-HhRegistryRecords -Hive HKLM -SubKey 'SOFTWARE\Microsoft\Windows\CurrentVersion\Run' -Location 'HKLM\Run' -Role 'command-line' } },
        @{ Location = 'HKLM\RunOnce'; Script = { Get-HhRegistryRecords -Hive HKLM -SubKey 'SOFTWARE\Microsoft\Windows\CurrentVersion\RunOnce' -Location 'HKLM\RunOnce' -Role 'command-line' } },
        @{ Location = 'HKLM\WOW6432Node\Run'; Script = { Get-HhRegistryRecords -Hive HKLM -SubKey 'SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Run' -Location 'HKLM\WOW6432Node\Run' -Role 'command-line' } }
    )
    return $collectors
}

function Invoke-DriveLetterCheck {
    $findings = New-Object 'System.Collections.Generic.List[object]'
    $present = @()
    try { $present = @(Get-HhPresentLetters) }
    catch {
        $findings.Add((New-HhFinding -Check $script:HhDriveCheck -Verdict 'unknown' -Subject 'Letras de unidade presentes' -Detail ('Não foi possível listar as unidades, então nenhuma referência pôde ser avaliada: ' + $_.Exception.Message)))
        return $findings.ToArray()
    }
    $records = New-Object 'System.Collections.Generic.List[object]'
    $locations = 0
    foreach ($collector in @(Get-HhCollectors)) {
        try {
            foreach ($record in @(& $collector.Script)) { $records.Add($record) }
            $locations++
        }
        catch {
            $findings.Add((New-HhFinding -Check $script:HhDriveCheck -Verdict 'unknown' -Subject $collector.Location -Detail ('A leitura deste local falhou e ele não foi avaliado: ' + $_.Exception.Message)))
        }
    }
    foreach ($finding in @(Get-DriveLetterFindings -Records $records.ToArray() -PresentLetters $present)) { $findings.Add($finding) }
    $reported = @($findings | Where-Object { $_.verdict -in @('candidate', 'review') })
    if ($reported.Count -eq 0) {
        $findings.Add((New-HhFinding -Check $script:HhDriveCheck -Verdict 'keep' -Subject 'Referências a letras de unidade' -Detail ('Nenhuma referência a letra ausente em ' + $locations + ' locais lidos. Letras presentes: ' + ($present -join ', ') + '.')))
    }
    return $findings.ToArray()
}

if ($MyInvocation.InvocationName -ne '.') {
    [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
    Set-StrictMode -Version Latest
    $result = @(Invoke-DriveLetterCheck)
    ConvertTo-Json -InputObject $result -Depth 4
}
