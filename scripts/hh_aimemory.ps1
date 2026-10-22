[CmdletBinding()]
param(
    [string]$ConfigPath
)

$script:AiMemoryDefaults = [ordered]@{
    ai_memory_data_dir        = '%LOCALAPPDATA%\ai-memory'
    ai_memory_port            = 49374
    ai_memory_wal_warn_mb     = 512
    ai_memory_task            = 'ai-memory serve'
    ai_memory_spool_warn_files = 10
    ai_memory_spool_warn_hours = 24
}

function New-AiMemoryFinding {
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

function Get-AiMemoryConfig {
    param([string]$Path)
    $config = [ordered]@{}
    foreach ($key in $script:AiMemoryDefaults.Keys) { $config[$key] = $script:AiMemoryDefaults[$key] }
    $problem = $null
    if (-not [string]::IsNullOrWhiteSpace($Path) -and (Test-Path -LiteralPath $Path -PathType Leaf)) {
        try {
            $raw = Get-Content -LiteralPath $Path -Raw -Encoding UTF8 | ConvertFrom-Json
            foreach ($key in @($script:AiMemoryDefaults.Keys)) {
                $property = $raw.PSObject.Properties[$key]
                if ($null -ne $property -and $null -ne $property.Value) { $config[$key] = $property.Value }
            }
        }
        catch { $problem = [string]$_.Exception.Message }
    }
    $config['ai_memory_data_dir'] = [Environment]::ExpandEnvironmentVariables([string]$config['ai_memory_data_dir'])
    [pscustomobject]@{ Values = [pscustomobject]$config; Problem = $problem }
}

function Format-AiMemoryBytes {
    param([long]$Bytes)
    if ($Bytes -ge 1GB) { return ('{0:N2} GB' -f ($Bytes / 1GB)) }
    if ($Bytes -ge 1MB) { return ('{0:N1} MB' -f ($Bytes / 1MB)) }
    if ($Bytes -ge 1KB) { return ('{0:N1} KB' -f ($Bytes / 1KB)) }
    return ('{0} B' -f $Bytes)
}

function Test-AiMemoryWal {
    param(
        [Nullable[long]]$WalBytes,
        [bool]$DatabaseFound = $true,
        [int]$WarnMb = 512
    )
    $limit = [long]$WarnMb * 1MB
    if ($null -eq $WalBytes) {
        if ($DatabaseFound) {
            return New-AiMemoryFinding -Check 'ai-memory-wal' -Verdict 'keep' -Subject 'memory.sqlite-wal' `
                -Detail 'Não há arquivo WAL; o banco está sem log pendente.' -Evidence 'memory.sqlite-wal ausente'
        }
        return New-AiMemoryFinding -Check 'ai-memory-wal' -Verdict 'unknown' -Subject 'memory.sqlite' `
            -Detail 'Nem o banco memory.sqlite nem o WAL foram encontrados no diretório de dados.' -Evidence 'memory.sqlite ausente'
    }
    $size = [long]$WalBytes
    $text = Format-AiMemoryBytes -Bytes $size
    if ($size -gt $limit) {
        return New-AiMemoryFinding -Check 'ai-memory-wal' -Verdict 'review' -Subject 'memory.sqlite-wal' `
            -Detail ("O WAL tem $text e passa do limite de $WarnMb MB: o checkpoint não está acontecendo. Sugestão (não executada): com o servidor parado, abrir o banco e rodar PRAGMA wal_checkpoint(TRUNCATE).") `
            -Evidence ("wal_bytes=$size limite_bytes=$limit")
    }
    New-AiMemoryFinding -Check 'ai-memory-wal' -Verdict 'keep' -Subject 'memory.sqlite-wal' `
        -Detail ("O WAL tem $text, dentro do limite de $WarnMb MB.") -Evidence ("wal_bytes=$size limite_bytes=$limit")
}

function Test-AiMemoryListener {
    param(
        $Listeners,
        [int]$Port = 49374
    )
    $items = @($Listeners | Where-Object { $null -ne $_ })
    if ($items.Count -eq 0) {
        return New-AiMemoryFinding -Check 'ai-memory-listener' -Verdict 'review' -Subject ("tcp/$Port") `
            -Detail ("Nenhum processo escuta na porta ${Port}: o servidor do ai-memory está fora do ar e os hooks acumulam eventos na fila.") `
            -Evidence ("Get-NetTCPConnection -State Listen -LocalPort $Port sem resultado")
    }
    $first = $items[0]
    $address = [string]$first.LocalAddress
    $owner = [string]$first.OwningProcess
    $name = ''
    if ($null -ne $first.PSObject.Properties['ProcessName'] -and $first.ProcessName) { $name = ' (' + [string]$first.ProcessName + ')' }
    New-AiMemoryFinding -Check 'ai-memory-listener' -Verdict 'keep' -Subject ("tcp/$Port") `
        -Detail ("Há listener em ${address}:$Port, processo $owner$name.") -Evidence ("listeners=$($items.Count) pid=$owner")
}

function ConvertFrom-AiMemoryPortRange {
    param([string[]]$Lines)
    $ranges = New-Object System.Collections.Generic.List[object]
    foreach ($line in @($Lines)) {
        if ($line -match '^\s*(\d+)\s+(\d+)(\s+\*)?\s*$') {
            $ranges.Add([pscustomobject]@{
                    Start         = [int]$Matches[1]
                    End           = [int]$Matches[2]
                    Administered  = [bool]$Matches[3]
                })
        }
    }
    $ranges.ToArray()
}

function Test-AiMemoryPortRange {
    param(
        $Ranges,
        [int]$Port = 49374
    )
    $items = @($Ranges | Where-Object { $null -ne $_ })
    $hit = @($items | Where-Object { $Port -ge $_.Start -and $Port -le $_.End })
    if ($hit.Count -eq 0) {
        return New-AiMemoryFinding -Check 'ai-memory-port-range' -Verdict 'keep' -Subject ("tcp/$Port") `
            -Detail ("A porta $Port não está em nenhuma faixa excluída do Windows.") -Evidence ("faixas_excluidas=$($items.Count)")
    }
    $range = $hit[0]
    $span = $range.End - $range.Start + 1
    $evidence = "faixa=$($range.Start)-$($range.End) administrada=$($range.Administered)"
    if ($span -eq 1 -and $range.Administered) {
        return New-AiMemoryFinding -Check 'ai-memory-port-range' -Verdict 'keep' -Subject ("tcp/$Port") `
            -Detail ("A porta $Port tem reserva própria de 1 porta (administrada), o que a protege das faixas dinâmicas do Windows.") `
            -Evidence $evidence
    }
    $suggestion = "netsh int ipv4 add excludedportrange protocol=tcp startport=$Port numberofports=1"
    $kind = "faixa dinâmica $($range.Start)-$($range.End) ($span portas) reservada pelo Windows"
    if ($span -eq 1) { $kind = "reserva de 1 porta não administrada ($($range.Start)), feita pelo sistema e não por nós" }
    New-AiMemoryFinding -Check 'ai-memory-port-range' -Verdict 'review' -Subject ("tcp/$Port") `
        -Detail ("A porta $Port cai na $kind; o servidor pode falhar no bind (erro 10013) após um reinício. Sugestão (não executada, exige administrador; pode ser preciso parar e iniciar o winnat): $suggestion") `
        -Evidence $evidence
}

function Test-AiMemoryTask {
    param(
        $Task,
        [string]$Name = 'ai-memory serve'
    )
    if ($null -eq $Task -or -not $Task.Found) {
        return New-AiMemoryFinding -Check 'ai-memory-task' -Verdict 'review' -Subject $Name `
            -Detail ("A tarefa agendada '$Name' não existe: o servidor não sobe sozinho no logon.") -Evidence 'Get-ScheduledTask sem resultado'
    }
    $state = [string]$Task.State
    $result = [long]$Task.LastResult
    $hex = '0x{0:X8}' -f ([uint32]($result -band 0xFFFFFFFFL))
    $when = ''
    if ($null -ne $Task.LastRunTime) { $when = ([datetime]$Task.LastRunTime).ToString('yyyy-MM-dd HH:mm:ss') }
    $evidence = "estado=$state ultimo_resultado=$result ($hex) ultima_execucao=$when"
    if ($state -eq 'Disabled') {
        return New-AiMemoryFinding -Check 'ai-memory-task' -Verdict 'review' -Subject $Name `
            -Detail ("A tarefa '$Name' está desabilitada.") -Evidence $evidence
    }
    $okResults = @(0, 267009, 267014)
    if ($result -eq 267011) {
        return New-AiMemoryFinding -Check 'ai-memory-task' -Verdict 'review' -Subject $Name `
            -Detail ("A tarefa '$Name' nunca foi executada.") -Evidence $evidence
    }
    if ($result -in $okResults) {
        $note = 'último resultado sem erro'
        if ($result -eq 267009) { $note = 'em execução agora' }
        if ($result -eq 267014) { $note = 'última execução encerrada manualmente' }
        return New-AiMemoryFinding -Check 'ai-memory-task' -Verdict 'keep' -Subject $Name `
            -Detail ("A tarefa '$Name' existe e está $state ($note).") -Evidence $evidence
    }
    New-AiMemoryFinding -Check 'ai-memory-task' -Verdict 'review' -Subject $Name `
        -Detail ("A tarefa '$Name' terminou com erro na última execução ($hex).") -Evidence $evidence
}

function Test-AiMemorySpool {
    param(
        $Files,
        [Nullable[datetime]]$NowUtc,
        [bool]$DirectoryFound = $true,
        [int]$WarnFiles = 10,
        [int]$WarnHours = 24
    )
    if (-not $DirectoryFound) {
        return New-AiMemoryFinding -Check 'ai-memory-spool' -Verdict 'keep' -Subject 'hook-spool' `
            -Detail 'Não há diretório hook-spool; não existe fila pendente.' -Evidence 'hook-spool ausente'
    }
    $now = [datetime]::UtcNow
    if ($null -ne $NowUtc) { $now = [datetime]$NowUtc }
    $items = @($Files | Where-Object { $null -ne $_ })
    $total = [long]0
    foreach ($item in $items) { $total += [long]$item.Length }
    $old = @($items | Where-Object { ($now - ([datetime]$_.LastWriteTimeUtc)).TotalHours -ge $WarnHours })
    $oldest = $null
    if ($items.Count -gt 0) { $oldest = ($items | Sort-Object { [datetime]$_.LastWriteTimeUtc } | Select-Object -First 1) }
    $age = ''
    if ($null -ne $oldest) { $age = ' mais antigo há {0:N1} dias' -f (($now - ([datetime]$oldest.LastWriteTimeUtc)).TotalDays) }
    $evidence = "arquivos=$($items.Count) antigos=$($old.Count) bytes=$total limite_horas=$WarnHours"
    if ($old.Count -ge $WarnFiles) {
        return New-AiMemoryFinding -Check 'ai-memory-spool' -Verdict 'review' -Subject 'hook-spool' `
            -Detail ("A fila hook-spool tem $($old.Count) arquivos com mais de $WarnHours h ($($items.Count) no total,$age): o servidor provavelmente ficou fora do ar e os eventos não foram drenados.") `
            -Evidence $evidence
    }
    $detail = "A fila hook-spool tem $($items.Count) arquivo(s)"
    if ($old.Count -gt 0) { $detail += ", $($old.Count) com mais de $WarnHours h (abaixo do limite de $WarnFiles;$age)" }
    New-AiMemoryFinding -Check 'ai-memory-spool' -Verdict 'keep' -Subject 'hook-spool' -Detail ($detail + '.') -Evidence $evidence
}

function Find-AiMemoryDatabase {
    param([string]$DataDir)
    $result = [pscustomobject]@{ DatabaseFound = $false; WalBytes = $null; Directory = $null }
    $candidates = @((Join-Path $DataDir 'db'), $DataDir)
    foreach ($directory in $candidates) {
        if (-not (Test-Path -LiteralPath $directory -PathType Container)) { continue }
        $database = Join-Path $directory 'memory.sqlite'
        $wal = Join-Path $directory 'memory.sqlite-wal'
        $hasWal = Test-Path -LiteralPath $wal -PathType Leaf
        if ((Test-Path -LiteralPath $database -PathType Leaf) -or $hasWal) {
            $result.DatabaseFound = $true
            $result.Directory = $directory
            if ($hasWal) { $result.WalBytes = [long](Get-Item -LiteralPath $wal -Force).Length }
            return $result
        }
    }
    $result
}

function Get-AiMemorySpoolFiles {
    param([string]$SpoolDir)
    $list = New-Object System.Collections.Generic.List[object]
    foreach ($file in [System.IO.Directory]::EnumerateFiles($SpoolDir, '*', [System.IO.SearchOption]::AllDirectories)) {
        $name = [System.IO.Path]::GetFileName($file)
        if ($name -eq '.drain.lock') { continue }
        $info = New-Object System.IO.FileInfo -ArgumentList $file
        $list.Add([pscustomobject]@{ Name = $name; Length = [long]$info.Length; LastWriteTimeUtc = $info.LastWriteTimeUtc })
    }
    $list.ToArray()
}

function Get-AiMemoryFindings {
    param([string]$ConfigPath)
    $findings = New-Object System.Collections.Generic.List[object]
    $loaded = Get-AiMemoryConfig -Path $ConfigPath
    $cfg = $loaded.Values
    if ($null -ne $loaded.Problem) {
        $findings.Add((New-AiMemoryFinding -Check 'ai-memory-config' -Verdict 'unknown' -Subject $ConfigPath `
                    -Detail 'Não foi possível ler a configuração; os padrões embutidos foram usados.' -Evidence $loaded.Problem))
    }
    $dataDir = [string]$cfg.ai_memory_data_dir
    if (-not (Test-Path -LiteralPath $dataDir -PathType Container)) {
        $findings.Add((New-AiMemoryFinding -Check 'ai-memory' -Verdict 'not covered' -Subject $dataDir `
                    -Detail 'ai-memory não instalado: o diretório de dados não existe.' -Evidence ("data_dir=$dataDir")))
        return @($findings.ToArray())
    }
    $port = [int]$cfg.ai_memory_port

    try {
        $db = Find-AiMemoryDatabase -DataDir $dataDir
        $findings.Add((Test-AiMemoryWal -WalBytes $db.WalBytes -DatabaseFound $db.DatabaseFound -WarnMb ([int]$cfg.ai_memory_wal_warn_mb)))
    }
    catch {
        $findings.Add((New-AiMemoryFinding -Check 'ai-memory-wal' -Verdict 'unknown' -Subject 'memory.sqlite-wal' `
                    -Detail 'Falha ao medir o WAL.' -Evidence ([string]$_.Exception.Message)))
    }

    try {
        $listeners = @(Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue | ForEach-Object {
                $processName = ''
                try { $processName = (Get-Process -Id $_.OwningProcess -ErrorAction Stop).ProcessName } catch { $processName = '' }
                [pscustomobject]@{ LocalAddress = $_.LocalAddress; LocalPort = $_.LocalPort; OwningProcess = $_.OwningProcess; ProcessName = $processName }
            })
        $findings.Add((Test-AiMemoryListener -Listeners $listeners -Port $port))
    }
    catch {
        $findings.Add((New-AiMemoryFinding -Check 'ai-memory-listener' -Verdict 'unknown' -Subject ("tcp/$port") `
                    -Detail 'Falha ao consultar os listeners TCP.' -Evidence ([string]$_.Exception.Message)))
    }

    try {
        $lines = @(& netsh int ipv4 show excludedportrange protocol=tcp 2>&1 | ForEach-Object { [string]$_ })
        if ($LASTEXITCODE -ne 0) { throw "netsh terminou com o código $LASTEXITCODE" }
        $ranges = @(ConvertFrom-AiMemoryPortRange -Lines $lines)
        if (@($ranges).Count -eq 0) { throw 'a saída do netsh não trouxe nenhuma faixa reconhecível' }
        $findings.Add((Test-AiMemoryPortRange -Ranges $ranges -Port $port))
    }
    catch {
        $findings.Add((New-AiMemoryFinding -Check 'ai-memory-port-range' -Verdict 'unknown' -Subject ("tcp/$port") `
                    -Detail 'Falha ao ler as faixas de portas excluídas do Windows.' -Evidence ([string]$_.Exception.Message)))
    }

    $taskName = [string]$cfg.ai_memory_task
    try {
        $task = $null
        try {
            $found = Get-ScheduledTask -TaskName $taskName -ErrorAction Stop | Select-Object -First 1
            $info = Get-ScheduledTaskInfo -InputObject $found -ErrorAction Stop
            $task = [pscustomobject]@{ Found = $true; State = [string]$found.State; LastResult = [long]$info.LastTaskResult; LastRunTime = $info.LastRunTime }
        }
        catch {
            if ($_.CategoryInfo.Category -eq 'ObjectNotFound' -or $_.FullyQualifiedErrorId -like '*CmdletizationQuery_NotFound*') {
                $task = [pscustomobject]@{ Found = $false; State = ''; LastResult = [long]0; LastRunTime = $null }
            }
            else { throw }
        }
        $findings.Add((Test-AiMemoryTask -Task $task -Name $taskName))
    }
    catch {
        $findings.Add((New-AiMemoryFinding -Check 'ai-memory-task' -Verdict 'unknown' -Subject $taskName `
                    -Detail 'Falha ao consultar a tarefa agendada.' -Evidence ([string]$_.Exception.Message)))
    }

    try {
        $spool = Join-Path $dataDir 'hook-spool'
        $exists = Test-Path -LiteralPath $spool -PathType Container
        $files = @()
        if ($exists) { $files = @(Get-AiMemorySpoolFiles -SpoolDir $spool) }
        $findings.Add((Test-AiMemorySpool -Files $files -NowUtc ([datetime]::UtcNow) -DirectoryFound $exists `
                    -WarnFiles ([int]$cfg.ai_memory_spool_warn_files) -WarnHours ([int]$cfg.ai_memory_spool_warn_hours)))
    }
    catch {
        $findings.Add((New-AiMemoryFinding -Check 'ai-memory-spool' -Verdict 'unknown' -Subject 'hook-spool' `
                    -Detail 'Falha ao ler a fila de eventos.' -Evidence ([string]$_.Exception.Message)))
    }
    @($findings.ToArray())
}

if ($MyInvocation.InvocationName -ne '.') {
    Set-StrictMode -Version Latest
    [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
    $all = @(Get-AiMemoryFindings -ConfigPath $ConfigPath)
    ConvertTo-Json -InputObject $all -Depth 4
}
