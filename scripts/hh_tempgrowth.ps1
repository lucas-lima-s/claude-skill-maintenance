param([string]$ConfigPath)

$script:HhTempConfigPath = $ConfigPath

if (-not (Get-Command -Name ConvertTo-ProtectedPathPattern -ErrorAction SilentlyContinue)) {
    . (Join-Path $PSScriptRoot 'cleanup_helpers.ps1')
}

$script:HhTempCheck = 'temp-growth'
$script:HhDefaultTempPatterns = @('cdk.out*')
$script:HhCountThreshold = 20
$script:HhBytesThreshold = [long]1073741824
$script:HhBudgetSeconds = 120
$script:HhSampleSize = 3
$script:HhTempOrigins = @(
    [pscustomobject]@{ Pattern = 'cdk.out*'; Origin = 'testes de infraestrutura com aws-cdk-lib que criam new App() sem outdir ou sem o contexto aws:cdk:disable-asset-staging; cada síntese grava uma pasta cdk.out* no TEMP e copia os assets para dentro dela' },
    [pscustomobject]@{ Pattern = 'vitest*'; Origin = 'execuções do runner de testes vitest (diretórios temporários de cache e de workers)' },
    [pscustomobject]@{ Pattern = 'jest_*'; Origin = 'execuções do runner de testes jest (cache e diretórios temporários do jest)' },
    [pscustomobject]@{ Pattern = 'pip-*'; Origin = 'pip (pastas pip-build-*, pip-unpack-* e pip-req-build-* deixadas por instalações interrompidas)' },
    [pscustomobject]@{ Pattern = 'pytest-of-*'; Origin = 'pytest (diretório base de execuções anteriores)' }
)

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

function Get-HhConfigValue {
    param($Config, [string]$Name, $Default)
    if ($null -eq $Config) { return $Default }
    $property = $Config.PSObject.Properties[$Name]
    if ($null -eq $property -or $null -eq $property.Value) { return $Default }
    return $property.Value
}

function Format-HhBytes {
    param([long]$Bytes)
    $invariant = [System.Globalization.CultureInfo]::InvariantCulture
    if ($Bytes -ge 1073741824) { return ([math]::Round($Bytes / 1073741824.0, 2)).ToString('0.##', $invariant) + ' GB' }
    if ($Bytes -ge 1048576) { return ([math]::Round($Bytes / 1048576.0, 1)).ToString('0.#', $invariant) + ' MB' }
    if ($Bytes -ge 1024) { return ([math]::Round($Bytes / 1024.0, 1)).ToString('0.#', $invariant) + ' KB' }
    return ([string]$Bytes) + ' B'
}

function Format-HhAge {
    param($NewestUtc, [datetime]$NowUtc = [datetime]::UtcNow)
    if ($null -eq $NewestUtc) { return 'sem arquivos' }
    $days = ($NowUtc - ([datetime]$NewestUtc).ToUniversalTime()).TotalDays
    if ($days -lt 0) { $days = 0 }
    $invariant = [System.Globalization.CultureInfo]::InvariantCulture
    return 'há ' + ([math]::Round($days, 1)).ToString('0.#', $invariant) + ' dias'
}

function Test-HhProtectedPath {
    param([string]$Path, [string[]]$ProtectedPaths = @())
    if ([string]::IsNullOrWhiteSpace($Path)) { return $false }
    $slashed = $Path.Replace('/', '\')
    foreach ($protected in @($ProtectedPaths)) {
        $pattern = ConvertTo-ProtectedPathPattern -Path ([System.Environment]::ExpandEnvironmentVariables([string]$protected))
        if ($null -ne $pattern -and $slashed -match $pattern) { return $true }
    }
    return $false
}

function Get-HhProtectedInside {
    param([string]$Root, [string[]]$ProtectedPaths = @())
    $prefix = $Root.Replace('/', '\').TrimEnd('\') + '\'
    $found = New-Object 'System.Collections.Generic.List[string]'
    foreach ($protected in @($ProtectedPaths)) {
        $expanded = ([System.Environment]::ExpandEnvironmentVariables([string]$protected)).Replace('/', '\').TrimEnd('\')
        if ($expanded.Length -eq 0) { continue }
        if (($expanded + '\').StartsWith($prefix, [System.StringComparison]::OrdinalIgnoreCase)) { $found.Add($expanded) }
    }
    return $found.ToArray()
}

function Get-HhSettings {
    param([string]$ConfigPath)
    Set-StrictMode -Off
    $settings = [ordered]@{
        Patterns        = @($script:HhDefaultTempPatterns)
        ExtraCacheRoots = @()
        ProtectedPaths  = @()
        ScratchRoot     = $null
        MaxEntries      = 200000
        BudgetSeconds   = $script:HhBudgetSeconds
        ConfigState     = 'defaults'
        ConfigError     = $null
    }
    try {
        $config = $null
        if ($ConfigPath) { $config = Import-MaintenanceConfig -Path $ConfigPath }
        else { $config = Import-MaintenanceConfig }
        if ($null -ne $config) {
            $settings.ConfigState = 'configured'
            $settings.Patterns = @(Get-HhConfigValue -Config $config -Name 'temp_growth_patterns' -Default $settings.Patterns)
            $settings.ExtraCacheRoots = @(Get-HhConfigValue -Config $config -Name 'extra_cache_roots' -Default @())
            $settings.ProtectedPaths = @(Get-HhConfigValue -Config $config -Name 'protected_paths' -Default @())
            $settings.ScratchRoot = Get-HhConfigValue -Config $config -Name 'scratch_root' -Default $null
            $settings.MaxEntries = [int](Get-SnapshotMaxEntries)
            $settings.BudgetSeconds = [math]::Min([double]$script:HhBudgetSeconds, [double](Get-SnapshotBudgetSeconds))
        }
    }
    catch {
        $settings.ConfigState = 'invalid'
        $settings.ConfigError = $_.Exception.Message
    }
    return [pscustomobject]$settings
}

function Get-TempGrowthOrigin {
    param([string]$Name, [object[]]$Table = $script:HhTempOrigins)
    foreach ($entry in @($Table)) {
        if ($Name -like $entry.Pattern) { return [string]$entry.Origin }
    }
    return 'sem entrada na tabela de origens; identifique o processo que cria esse padrão'
}

function Get-TempGrowthVerdict {
    param(
        [int]$Count,
        [long]$Bytes,
        [bool]$Truncated = $false,
        [int]$CountThreshold = $script:HhCountThreshold,
        [long]$BytesThreshold = $script:HhBytesThreshold
    )
    if ($Count -le 0) { return 'none' }
    if ($Count -ge $CountThreshold -or $Bytes -ge $BytesThreshold) { return 'candidate' }
    if ($Truncated) { return 'unknown' }
    return 'keep'
}

function Resolve-HhTempRoots {
    param(
        [string]$HkcuTemp,
        [string]$ProcessTemp,
        [string]$LocalAppData,
        [string]$ScratchRoot
    )
    $candidates = New-Object 'System.Collections.Generic.List[object]'
    if (-not [string]::IsNullOrWhiteSpace($HkcuTemp)) {
        $candidates.Add([pscustomobject]@{ Path = [System.Environment]::ExpandEnvironmentVariables($HkcuTemp); Label = 'TEMP efetivo (HKCU\Environment)' })
        $candidates.Add([pscustomobject]@{ Path = $ProcessTemp; Label = 'TEMP do processo' })
    }
    else {
        $candidates.Add([pscustomobject]@{ Path = $ProcessTemp; Label = 'TEMP efetivo (variável do processo)' })
    }
    if (-not [string]::IsNullOrWhiteSpace($LocalAppData)) {
        $candidates.Add([pscustomobject]@{ Path = ($LocalAppData.TrimEnd('\', '/') + '\Temp'); Label = '%LOCALAPPDATA%\Temp' })
    }
    $candidates.Add([pscustomobject]@{ Path = $ScratchRoot; Label = 'scratch_root' })
    $roots = New-Object 'System.Collections.Generic.List[object]'
    foreach ($candidate in $candidates) {
        if ([string]::IsNullOrWhiteSpace($candidate.Path)) { continue }
        $normalized = ([string]$candidate.Path).Replace('/', '\').TrimEnd('\')
        if ($normalized.Length -eq 0) { continue }
        $existing = $null
        foreach ($root in $roots) {
            if ($root.Path.Equals($normalized, [System.StringComparison]::OrdinalIgnoreCase)) { $existing = $root; break }
        }
        if ($null -ne $existing) { $existing.Label = $existing.Label + ' = ' + $candidate.Label }
        else { $roots.Add([pscustomobject]@{ Path = $normalized; Label = [string]$candidate.Label }) }
    }
    return $roots.ToArray()
}

function Measure-HhTree {
    param(
        [Parameter(Mandatory)][string]$Path,
        [int]$MaxEntries = 200000,
        [double]$BudgetSeconds = 120
    )
    $result = [ordered]@{
        Root           = $Path
        Bytes          = [long]0
        Files          = 0
        Dirs           = 0
        Entries        = 0
        Links          = 0
        Errors         = 0
        NewestWriteUtc = $null
        Truncated      = $false
        Reason         = ''
    }
    $probe = ConvertTo-ProbePath -Path $Path
    if ($null -eq $probe) {
        $result.Errors = 1
        $result.Reason = 'invalid-path'
        return [pscustomobject]$result
    }
    $clock = [System.Diagnostics.Stopwatch]::StartNew()
    $stack = New-Object 'System.Collections.Generic.Stack[string]'
    $stack.Push($probe)
    $newest = $null
    while ($stack.Count -gt 0 -and -not $result.Truncated) {
        if ($clock.Elapsed.TotalSeconds -gt $BudgetSeconds) {
            $result.Truncated = $true
            $result.Reason = 'time-limit'
            break
        }
        $directory = $stack.Pop()
        try {
            $info = New-Object System.IO.DirectoryInfo -ArgumentList $directory
            foreach ($child in $info.EnumerateFileSystemInfos()) {
                if ($result.Entries -ge $MaxEntries) {
                    $result.Truncated = $true
                    $result.Reason = 'entry-limit'
                    break
                }
                if (($result.Entries % 512) -eq 511 -and $clock.Elapsed.TotalSeconds -gt $BudgetSeconds) {
                    $result.Truncated = $true
                    $result.Reason = 'time-limit'
                    break
                }
                $result.Entries++
                $attributes = $child.Attributes
                $written = $child.LastWriteTimeUtc
                if ($null -eq $newest -or $written -gt $newest) { $newest = $written }
                if ($attributes -band [System.IO.FileAttributes]::ReparsePoint) { $result.Links++; continue }
                if ($attributes -band [System.IO.FileAttributes]::Directory) {
                    $result.Dirs++
                    $stack.Push($child.FullName)
                    continue
                }
                $result.Files++
                $result.Bytes += [long]([System.IO.FileInfo]$child).Length
            }
        }
        catch { $result.Errors++ }
    }
    $result.NewestWriteUtc = $newest
    return [pscustomobject]$result
}

function Get-HhTopLevelEntries {
    param([Parameter(Mandatory)][string]$Root, [int]$MaxEntries = 1000000)
    $probe = ConvertTo-ProbePath -Path $Root
    if ($null -eq $probe) { throw 'invalid-path' }
    $info = New-Object System.IO.DirectoryInfo -ArgumentList $probe
    $entries = New-Object 'System.Collections.Generic.List[object]'
    foreach ($child in $info.EnumerateFileSystemInfos()) {
        if ($entries.Count -ge $MaxEntries) { break }
        $isDirectory = [bool]($child.Attributes -band [System.IO.FileAttributes]::Directory)
        $isLink = [bool]($child.Attributes -band [System.IO.FileAttributes]::ReparsePoint)
        $entries.Add([pscustomobject]@{
                Name         = [string]$child.Name
                FullName     = $Root.TrimEnd('\') + '\' + [string]$child.Name
                IsDirectory  = $isDirectory
                IsLink       = $isLink
                LengthBytes  = if ($isDirectory -or $isLink) { [long]0 } else { [long]([System.IO.FileInfo]$child).Length }
                WrittenUtc   = $child.LastWriteTimeUtc
            })
    }
    return $entries.ToArray()
}

function Get-TempGrowthFindings {
    param(
        [object[]]$Roots = @(),
        [string[]]$Patterns = @(),
        [string[]]$ProtectedPaths = @(),
        [int]$MaxEntries = 200000,
        [double]$BudgetSeconds = 120,
        [int]$CountThreshold = $script:HhCountThreshold,
        [long]$BytesThreshold = $script:HhBytesThreshold,
        [datetime]$NowUtc = [datetime]::UtcNow
    )
    $findings = New-Object 'System.Collections.Generic.List[object]'
    $remaining = $MaxEntries
    $clock = [System.Diagnostics.Stopwatch]::StartNew()
    foreach ($root in @($Roots)) {
        $state = Get-PathState -Path $root.Path
        if ($state -eq 'absent') { continue }
        if ($state -ne 'present') {
            $findings.Add((New-HhFinding -Check $script:HhTempCheck -Verdict 'unknown' -Subject $root.Path -Detail ('A raiz (' + $root.Label + ') não pôde ser lida (estado: ' + $state + '), então os padrões não foram avaliados nela.')))
            continue
        }
        $children = $null
        try { $children = @(Get-HhTopLevelEntries -Root $root.Path) }
        catch {
            $findings.Add((New-HhFinding -Check $script:HhTempCheck -Verdict 'unknown' -Subject $root.Path -Detail ('A listagem da raiz (' + $root.Label + ') falhou: ' + $_.Exception.Message)))
            continue
        }
        foreach ($pattern in @($Patterns)) {
            if ([string]::IsNullOrWhiteSpace($pattern) -or $pattern -match '[\\/]') {
                $findings.Add((New-HhFinding -Check $script:HhTempCheck -Verdict 'unknown' -Subject ('Padrão ' + $pattern) -Detail 'O padrão é vazio ou contém separador de caminho; só nomes na raiz do TEMP são aceitos.'))
                continue
            }
            $matched = @($children | Where-Object { $_.Name -like $pattern })
            if ($matched.Count -eq 0) { continue }
            $protectedMatches = @($matched | Where-Object { Test-HhProtectedPath -Path $_.FullName -ProtectedPaths $ProtectedPaths })
            $open = @($matched | Where-Object { -not (Test-HhProtectedPath -Path $_.FullName -ProtectedPaths $ProtectedPaths) })
            $bytes = [long]0
            $dirs = 0
            $files = 0
            $newest = $null
            $truncated = $false
            foreach ($item in $open) {
                if ($null -eq $newest -or $item.WrittenUtc -gt $newest) { $newest = $item.WrittenUtc }
                if ($item.IsLink) { continue }
                if (-not $item.IsDirectory) {
                    $files++
                    $bytes += $item.LengthBytes
                    continue
                }
                $dirs++
                $left = $BudgetSeconds - $clock.Elapsed.TotalSeconds
                if ($remaining -lt 1 -or $left -le 0) { $truncated = $true; continue }
                $tree = Measure-HhTree -Path $item.FullName -MaxEntries $remaining -BudgetSeconds $left
                $remaining -= [int]$tree.Entries
                $bytes += [long]$tree.Bytes
                if ($tree.Truncated -or $tree.Errors -gt 0) { $truncated = $true }
                if ($null -ne $tree.NewestWriteUtc -and ($null -eq $newest -or $tree.NewestWriteUtc -gt $newest)) { $newest = $tree.NewestWriteUtc }
            }
            $count = $open.Count
            $verdict = Get-TempGrowthVerdict -Count $count -Bytes $bytes -Truncated $truncated -CountThreshold $CountThreshold -BytesThreshold $BytesThreshold
            $subject = $root.Path + ' :: ' + $pattern
            if ($verdict -eq 'none') {
                $findings.Add((New-HhFinding -Check $script:HhTempCheck -Verdict 'keep' -Subject $subject -Detail ($protectedMatches.Count.ToString() + ' itens correspondem ao padrão e todos estão em protected_paths; nada a avaliar.') -Evidence ''))
                continue
            }
            $origin = Get-TempGrowthOrigin -Name $open[0].Name
            $sample = @($open | Select-Object -First $script:HhSampleSize | ForEach-Object { $_.Name })
            $evidence = 'amostra: ' + ($sample -join ', ') + '; mais recente ' + (Format-HhAge -NewestUtc $newest -NowUtc $NowUtc)
            $sizeText = Format-HhBytes -Bytes $bytes
            if ($truncated) { $sizeText = 'pelo menos ' + $sizeText + ' (medição parcial: limite de entradas, de tempo ou erro de leitura)' }
            $detail = $count.ToString() + ' itens (' + $dirs + ' pastas, ' + $files + ' arquivos) correspondem a ' + $pattern + ' em ' + $root.Path + ' (' + $root.Label + '), somando ' + $sizeText + '. Limiar: ' + $CountThreshold + ' itens ou ' + (Format-HhBytes -Bytes $BytesThreshold) + '. Origem provável: ' + $origin + '.'
            if ($protectedMatches.Count -gt 0) { $detail += ' ' + $protectedMatches.Count + ' itens em protected_paths ficaram fora da conta.' }
            if ($verdict -eq 'candidate') { $detail += ' Nada foi apagado: corrija a origem e remova só por plano, depois da confirmação do dono.' }
            elseif ($verdict -eq 'unknown') { $detail += ' Sem medição completa, não dá para afirmar que está abaixo do limiar.' }
            $findings.Add((New-HhFinding -Check $script:HhTempCheck -Verdict $verdict -Subject $subject -Detail $detail -Evidence $evidence))
        }
    }
    return $findings.ToArray()
}

function Get-HhHkcuTemp {
    $key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment')
    if ($null -eq $key) { return $null }
    try { return [string]$key.GetValue('TEMP', $null, [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames) }
    finally { $key.Close() }
}

function Invoke-TempGrowthCheck {
    param([string]$ConfigPath)
    $findings = New-Object 'System.Collections.Generic.List[object]'
    $settings = Get-HhSettings -ConfigPath $ConfigPath
    if ($settings.ConfigState -eq 'invalid') {
        $findings.Add((New-HhFinding -Check $script:HhTempCheck -Verdict 'unknown' -Subject 'Configuração' -Detail ('A configuração não pôde ser lida; valem os padrões embutidos e nenhum caminho protegido adicional: ' + $settings.ConfigError)))
    }
    $hkcuTemp = $null
    try { $hkcuTemp = Get-HhHkcuTemp }
    catch {
        $findings.Add((New-HhFinding -Check $script:HhTempCheck -Verdict 'unknown' -Subject 'HKCU\Environment TEMP' -Detail ('A leitura do registro falhou; usa-se a variável do processo: ' + $_.Exception.Message)))
    }
    $roots = @(Resolve-HhTempRoots -HkcuTemp $hkcuTemp -ProcessTemp $env:TEMP -LocalAppData $env:LOCALAPPDATA -ScratchRoot ([string]$settings.ScratchRoot))
    $summary = @($roots | ForEach-Object {
            $state = Get-PathState -Path $_.Path
            $_.Path + ' [' + $_.Label + ', ' + $state + ']'
        })
    $findings.Add((New-HhFinding -Check $script:HhTempCheck -Verdict 'keep' -Subject 'Raízes de TEMP verificadas' -Detail ('Padrões: ' + (@($settings.Patterns) -join ', ') + '.') -Evidence ($summary -join '; ')))
    foreach ($finding in @(Get-TempGrowthFindings -Roots $roots -Patterns @($settings.Patterns) -ProtectedPaths @($settings.ProtectedPaths) -MaxEntries $settings.MaxEntries -BudgetSeconds $settings.BudgetSeconds)) { $findings.Add($finding) }
    return $findings.ToArray()
}

if ($MyInvocation.InvocationName -ne '.') {
    [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
    Set-StrictMode -Version Latest
    $result = @(Invoke-TempGrowthCheck -ConfigPath $script:HhTempConfigPath)
    ConvertTo-Json -InputObject $result -Depth 4
}
