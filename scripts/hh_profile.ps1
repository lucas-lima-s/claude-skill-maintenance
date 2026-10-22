[CmdletBinding()]
param(
    [string]$ConfigPath,
    [switch]$Bisect,
    [string]$PwshPath
)

$script:ProfileDefaults = [ordered]@{
    profile_exit_warn_seconds    = 5
    profile_exit_timeout_seconds = 60
    profile_bisect_slow_seconds  = 2
    profile_bisect_parallel      = 4
}
$script:ProfileInitPattern = '^\s*(Import-Module\b|Invoke-Expression\b|iex\b|\.\s+\S|.*\|\s*(Invoke-Expression|iex)\b)'

function New-ProfileFinding {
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

function Get-ProfileConfig {
    param([string]$Path)
    $config = [ordered]@{}
    foreach ($key in $script:ProfileDefaults.Keys) { $config[$key] = $script:ProfileDefaults[$key] }
    $problem = $null
    if (-not [string]::IsNullOrWhiteSpace($Path) -and (Test-Path -LiteralPath $Path -PathType Leaf)) {
        try {
            $raw = Get-Content -LiteralPath $Path -Raw -Encoding UTF8 | ConvertFrom-Json
            foreach ($key in @($script:ProfileDefaults.Keys)) {
                $property = $raw.PSObject.Properties[$key]
                if ($null -ne $property -and $null -ne $property.Value) { $config[$key] = $property.Value }
            }
        }
        catch { $problem = [string]$_.Exception.Message }
    }
    [pscustomobject]@{ Values = [pscustomobject]$config; Problem = $problem }
}

function Format-ProfileSeconds {
    param($Measurement, [int]$TimeoutSeconds)
    if ($null -eq $Measurement) { return 'sem medição' }
    if ($Measurement.TimedOut) { return ('estourou o limite de {0} s' -f $TimeoutSeconds) }
    '{0:N1} s' -f [double]$Measurement.Seconds
}

function Start-ProfileProcess {
    param(
        [Parameter(Mandatory)][string]$FilePath,
        [string]$ArgumentList = ''
    )
    $info = New-Object System.Diagnostics.ProcessStartInfo
    $info.FileName = $FilePath
    $info.Arguments = $ArgumentList
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardInput = $true
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    $info.StandardOutputEncoding = New-Object System.Text.UTF8Encoding($false)
    $info.StandardErrorEncoding = New-Object System.Text.UTF8Encoding($false)
    $clock = [System.Diagnostics.Stopwatch]::StartNew()
    $process = [System.Diagnostics.Process]::Start($info)
    $process.StandardInput.Close()
    $stdout = $process.StandardOutput.ReadToEndAsync()
    $stderr = $process.StandardError.ReadToEndAsync()
    [pscustomobject]@{ Process = $process; Clock = $clock; Stdout = $stdout; Stderr = $stderr }
}

function Wait-ProfileProcess {
    param(
        [Parameter(Mandatory)]$Handle,
        [int]$TimeoutSeconds = 60
    )
    $process = $Handle.Process
    $remaining = [int][math]::Max(0, [math]::Ceiling($TimeoutSeconds * 1000 - $Handle.Clock.ElapsedMilliseconds))
    $exited = $process.WaitForExit($remaining)
    $timedOut = -not $exited
    $seconds = [double]$TimeoutSeconds
    $exitCode = $null
    $output = ''
    if ($timedOut) {
        try { $process.Kill($true) } catch { $null = $_ }
        try { $null = $process.WaitForExit(5000) } catch { $null = $_ }
    }
    else {
        try { $seconds = [double]($process.ExitTime - $process.StartTime).TotalSeconds }
        catch { $seconds = [double]$Handle.Clock.Elapsed.TotalSeconds }
        try { $exitCode = [int]$process.ExitCode } catch { $exitCode = $null }
        try {
            if ($Handle.Stdout.Wait(5000)) { $output = [string]$Handle.Stdout.Result }
        }
        catch { $output = '' }
    }
    try { $process.Dispose() } catch { $null = $_ }
    [pscustomobject]@{ Seconds = $seconds; TimedOut = $timedOut; ExitCode = $exitCode; Output = $output }
}

function Invoke-ProfileProcess {
    param(
        [Parameter(Mandatory)][string]$FilePath,
        [string]$ArgumentList = '',
        [int]$TimeoutSeconds = 60
    )
    $handle = Start-ProfileProcess -FilePath $FilePath -ArgumentList $ArgumentList
    Wait-ProfileProcess -Handle $handle -TimeoutSeconds $TimeoutSeconds
}

function Test-ProfileExitTimes {
    param(
        $WithProfile,
        $NoProfile,
        [string]$ProfilePath = '',
        [double]$WarnSeconds = 5,
        [int]$TimeoutSeconds = 60
    )
    $subject = $ProfilePath
    if ([string]::IsNullOrEmpty($subject)) { $subject = 'pwsh' }
    if ($null -eq $WithProfile) {
        return New-ProfileFinding -Check 'profile-exit-time' -Verdict 'unknown' -Subject $subject `
            -Detail 'Não foi possível medir o pwsh com o perfil.' -Evidence 'sem medição'
    }
    $withText = Format-ProfileSeconds -Measurement $WithProfile -TimeoutSeconds $TimeoutSeconds
    $baseText = Format-ProfileSeconds -Measurement $NoProfile -TimeoutSeconds $TimeoutSeconds
    $evidence = "com_perfil=$withText sem_perfil=$baseText limite_aviso=$WarnSeconds s"
    $slow = $WithProfile.TimedOut -or ([double]$WithProfile.Seconds -ge $WarnSeconds)
    if (-not $slow) {
        return New-ProfileFinding -Check 'profile-exit-time' -Verdict 'keep' -Subject $subject `
            -Detail ("O pwsh abre e sai em $withText com o perfil (sem perfil: $baseText), abaixo do limite de $WarnSeconds s.") -Evidence $evidence
    }
    $baseSlow = $null -ne $NoProfile -and ($NoProfile.TimedOut -or ([double]$NoProfile.Seconds -ge $WarnSeconds))
    $cause = 'O perfil atrasa a saída do pwsh (módulos importados fora de contexto interativo costumam ser a causa). Rode com -Bisect para isolar a linha culpada.'
    if ($baseSlow) { $cause = 'O pwsh sem perfil também está lento, então a causa pode estar fora do perfil (antivírus, disco, rede).' }
    New-ProfileFinding -Check 'profile-exit-time' -Verdict 'review' -Subject $subject `
        -Detail ("O pwsh levou $withText para sair com o perfil (sem perfil: $baseText), no limite de $WarnSeconds s ou acima. $cause") -Evidence $evidence
}

function Get-ProfileInitLine {
    param([string[]]$Lines)
    $found = New-Object System.Collections.Generic.List[object]
    $number = 0
    foreach ($line in @($Lines)) {
        $number++
        $text = [string]$line
        if ($text.TrimStart().StartsWith('#')) { continue }
        if ($text -match $script:ProfileInitPattern) {
            $found.Add([pscustomobject]@{ LineNumber = $number; Text = $text.Trim(); Indented = [bool]($text -match '^\s+\S') })
        }
    }
    $found.ToArray()
}

function Test-ProfileBisectResult {
    param(
        $Results,
        $Baseline,
        [double]$SlowSeconds = 2,
        [int]$TimeoutSeconds = 60
    )
    $items = @($Results | Where-Object { $null -ne $_ })
    $base = 0.0
    if ($null -ne $Baseline -and -not $Baseline.TimedOut) { $base = [double]$Baseline.Seconds }
    if ($items.Count -eq 0) {
        return @(New-ProfileFinding -Check 'profile-bisect' -Verdict 'keep' -Subject 'perfil' `
                -Detail 'O perfil não tem linhas Import-Module nem de inicialização para isolar.' -Evidence 'linhas=0')
    }
    $slow = @($items | Where-Object { $_.TimedOut -or (([double]$_.Seconds - $base) -ge $SlowSeconds) } |
            Sort-Object -Property @{ Expression = { if ($_.TimedOut) { [double]::MaxValue } else { [double]$_.Seconds } }; Descending = $true })
    if ($slow.Count -eq 0) {
        return @(New-ProfileFinding -Check 'profile-bisect' -Verdict 'keep' -Subject 'perfil' `
                -Detail ("Nenhuma das $($items.Count) linhas isoladas passou de $SlowSeconds s acima do pwsh sem perfil; a lentidão pode vir da combinação delas.") `
                -Evidence ("linhas=$($items.Count) base={0:N1} s" -f $base))
    }
    foreach ($item in $slow) {
        $time = Format-ProfileSeconds -Measurement $item -TimeoutSeconds $TimeoutSeconds
        $phrase = "fez o pwsh sair em $time"
        if ($item.TimedOut) { $phrase = "impediu o pwsh de sair: $time" }
        $caveat = ''
        if ($null -ne $item.PSObject.Properties['Indented'] -and $item.Indented) {
            $caveat = ' A linha está dentro de um bloco e foi isolada sem a condição dele; confirme se o bloco já a protege no uso interativo.'
        }
        New-ProfileFinding -Check 'profile-bisect' -Verdict 'review' -Subject ("linha " + $item.LineNumber) `
            -Detail ("A linha isolada '$($item.Text)' $phrase.$caveat") `
            -Evidence ("linha=$($item.LineNumber) tempo=$time base={0:N1} s" -f $base)
    }
}

function ConvertTo-ProfileEncodedCommand {
    param([string]$Text)
    [Convert]::ToBase64String([System.Text.Encoding]::Unicode.GetBytes($Text))
}

function Invoke-ProfileBisect {
    param(
        [Parameter(Mandatory)][string]$Pwsh,
        [Parameter(Mandatory)][string]$ProfilePath,
        $Baseline,
        [double]$SlowSeconds = 2,
        [int]$TimeoutSeconds = 60,
        [int]$Parallel = 4
    )
    $lines = @(Get-Content -LiteralPath $ProfilePath -Encoding UTF8)
    $candidates = @(Get-ProfileInitLine -Lines $lines)
    $results = New-Object System.Collections.Generic.List[object]
    $width = [math]::Max(1, $Parallel)
    for ($offset = 0; $offset -lt $candidates.Count; $offset += $width) {
        $batch = @($candidates[$offset..([math]::Min($offset + $width, $candidates.Count) - 1)])
        $started = @()
        foreach ($candidate in $batch) {
            $encoded = ConvertTo-ProfileEncodedCommand -Text ($candidate.Text + "`nexit 0")
            $handle = Start-ProfileProcess -FilePath $Pwsh -ArgumentList ("-NoLogo -NoProfile -NonInteractive -EncodedCommand $encoded")
            $started += , [pscustomobject]@{ Candidate = $candidate; Handle = $handle }
        }
        foreach ($entry in $started) {
            $measure = Wait-ProfileProcess -Handle $entry.Handle -TimeoutSeconds $TimeoutSeconds
            $results.Add([pscustomobject]@{
                    LineNumber = $entry.Candidate.LineNumber
                    Text       = $entry.Candidate.Text
                    Indented   = $entry.Candidate.Indented
                    Seconds    = $measure.Seconds
                    TimedOut   = $measure.TimedOut
                })
        }
    }
    Test-ProfileBisectResult -Results $results.ToArray() -Baseline $Baseline -SlowSeconds $SlowSeconds -TimeoutSeconds $TimeoutSeconds
}

function Resolve-ProfilePwsh {
    param([string]$Override)
    if (-not [string]::IsNullOrWhiteSpace($Override)) {
        if (Test-Path -LiteralPath $Override -PathType Leaf) { return [string]$Override }
        return $null
    }
    if ($PSVersionTable.PSEdition -eq 'Core') {
        $own = [Environment]::ProcessPath
        if (-not [string]::IsNullOrEmpty($own) -and (Test-Path -LiteralPath $own -PathType Leaf)) { return [string]$own }
    }
    $command = Get-Command -Name pwsh -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($null -eq $command) { return $null }
    [string]$command.Source
}

function Get-ProfileFindings {
    param(
        [string]$ConfigPath,
        [switch]$Bisect,
        [string]$PwshPath
    )
    $findings = New-Object System.Collections.Generic.List[object]
    $loaded = Get-ProfileConfig -Path $ConfigPath
    $cfg = $loaded.Values
    if ($null -ne $loaded.Problem) {
        $findings.Add((New-ProfileFinding -Check 'profile-config' -Verdict 'unknown' -Subject $ConfigPath `
                    -Detail 'Não foi possível ler a configuração; os padrões embutidos foram usados.' -Evidence $loaded.Problem))
    }
    $warn = [double]$cfg.profile_exit_warn_seconds
    $timeout = [int]$cfg.profile_exit_timeout_seconds

    $pwsh = Resolve-ProfilePwsh -Override $PwshPath
    if ([string]::IsNullOrEmpty($pwsh)) {
        $findings.Add((New-ProfileFinding -Check 'profile-exit-time' -Verdict 'not covered' -Subject 'pwsh' `
                    -Detail 'pwsh 7 não encontrado; a checagem do perfil foi pulada.' -Evidence 'executável do pwsh não resolvido'))
        return @($findings.ToArray())
    }

    $profilePath = $null
    try {
        $probe = Invoke-ProfileProcess -FilePath $pwsh -ArgumentList '-NoLogo -NoProfile -Command [Console]::OutputEncoding=New-Object Text.UTF8Encoding($false);$PROFILE.CurrentUserCurrentHost' -TimeoutSeconds 30
        if ($probe.TimedOut -or [string]::IsNullOrWhiteSpace($probe.Output)) { throw 'o pwsh não informou o caminho do perfil' }
        $profilePath = $probe.Output.Trim().Split("`n")[0].Trim()
    }
    catch {
        $findings.Add((New-ProfileFinding -Check 'profile-exit-time' -Verdict 'unknown' -Subject 'pwsh' `
                    -Detail 'Falha ao descobrir o caminho do perfil do pwsh.' -Evidence ([string]$_.Exception.Message)))
        return @($findings.ToArray())
    }

    if (-not (Test-Path -LiteralPath $profilePath -PathType Leaf)) {
        $findings.Add((New-ProfileFinding -Check 'profile-exit-time' -Verdict 'keep' -Subject $profilePath `
                    -Detail 'O pwsh não tem arquivo de perfil do usuário; nada a medir.' -Evidence 'perfil ausente'))
        return @($findings.ToArray())
    }

    try {
        $withProfile = Invoke-ProfileProcess -FilePath $pwsh -ArgumentList '-NoLogo -Command exit 0' -TimeoutSeconds $timeout
        $noProfile = Invoke-ProfileProcess -FilePath $pwsh -ArgumentList '-NoLogo -NoProfile -Command exit 0' -TimeoutSeconds $timeout
        $findings.Add((Test-ProfileExitTimes -WithProfile $withProfile -NoProfile $noProfile -ProfilePath $profilePath -WarnSeconds $warn -TimeoutSeconds $timeout))
    }
    catch {
        $findings.Add((New-ProfileFinding -Check 'profile-exit-time' -Verdict 'unknown' -Subject $profilePath `
                    -Detail 'Falha ao medir o tempo de saída do pwsh.' -Evidence ([string]$_.Exception.Message)))
        return @($findings.ToArray())
    }

    if ($Bisect) {
        try {
            foreach ($finding in @(Invoke-ProfileBisect -Pwsh $pwsh -ProfilePath $profilePath -Baseline $noProfile `
                        -SlowSeconds ([double]$cfg.profile_bisect_slow_seconds) -TimeoutSeconds $timeout -Parallel ([int]$cfg.profile_bisect_parallel))) {
                $findings.Add($finding)
            }
        }
        catch {
            $findings.Add((New-ProfileFinding -Check 'profile-bisect' -Verdict 'unknown' -Subject $profilePath `
                        -Detail 'Falha na bisseção das linhas do perfil.' -Evidence ([string]$_.Exception.Message)))
        }
    }
    @($findings.ToArray())
}

if ($MyInvocation.InvocationName -ne '.') {
    Set-StrictMode -Version Latest
    [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
    $all = @(Get-ProfileFindings -ConfigPath $ConfigPath -Bisect:$Bisect -PwshPath $PwshPath)
    ConvertTo-Json -InputObject $all -Depth 4
}
