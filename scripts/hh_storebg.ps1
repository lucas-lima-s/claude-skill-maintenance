[CmdletBinding()]
param(
    [string]$ConfigPath
)

Set-StrictMode -Version Latest

$script:StoreBgDefaults = [ordered]@{
    store_background_dependent_packages = @(
        'MSTeams_8wekyb3d8bbwe',
        '5319275A.*_cv1g1gvanyjgm',
        'Microsoft.YourPhone_8wekyb3d8bbwe',
        'Microsoft.OutlookForWindows_8wekyb3d8bbwe'
    )
}

$script:StoreBgPolicyPath = 'SOFTWARE\Policies\Microsoft\Windows\AppPrivacy'
$script:StoreBgUserPath = 'Software\Microsoft\Windows\CurrentVersion\BackgroundAccessApplications'

function New-StoreBgFinding {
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

function Get-StoreBgConfig {
    param([string]$Path)
    $config = [ordered]@{}
    foreach ($key in $script:StoreBgDefaults.Keys) { $config[$key] = @($script:StoreBgDefaults[$key]) }
    $problem = $null
    if (-not [string]::IsNullOrWhiteSpace($Path) -and (Test-Path -LiteralPath $Path -PathType Leaf)) {
        try {
            $raw = Get-Content -LiteralPath $Path -Raw -Encoding UTF8 | ConvertFrom-Json
            if ($null -eq $raw -or $raw -isnot [pscustomobject]) { throw 'o arquivo de configuração não é um objeto JSON' }
            foreach ($key in @($script:StoreBgDefaults.Keys)) {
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

function Get-StoreBgItems {
    param($Value)
    @($Value | Where-Object { $null -ne $_ })
}

function Get-StoreBgPolicyText {
    param([AllowNull()]$Value)
    if ($null -eq $Value) { return 'sem política (o usuário decide)' }
    switch ([int]$Value) {
        0 { return 'o usuário decide' }
        1 { return 'forçar permitir' }
        2 { return 'forçar negar' }
        default { return 'valor desconhecido' }
    }
}

function Test-StoreBgListed {
    param([string]$Family, [string[]]$List)
    foreach ($item in @($List)) {
        if (-not [string]::IsNullOrWhiteSpace($item) -and $Family -ieq $item.Trim()) { return $true }
    }
    $false
}

function Get-StoreBgDependentPackages {
    param([object[]]$Packages, [string[]]$Patterns)
    $found = @{}
    foreach ($package in @(Get-StoreBgItems -Value $Packages)) {
        $family = [string]$package.PackageFamilyName
        if ([string]::IsNullOrWhiteSpace($family)) { continue }
        foreach ($pattern in @($Patterns)) {
            if (-not [string]::IsNullOrWhiteSpace($pattern) -and $family -like $pattern) { $found[$family] = $true }
        }
    }
    @($found.Keys | Sort-Object)
}

function Get-StoreBgListText {
    param([string]$Label, [string[]]$List)
    $items = @(Get-StoreBgItems -Value $List)
    if ($items.Count -eq 0) { return "${Label}: nenhuma" }
    "$Label ($($items.Count)): " + ($items -join ', ')
}

function Get-StoreBgFindings {
    param(
        [Parameter(Mandatory)][hashtable]$Data,
        [Parameter(Mandatory)]$Config
    )
    $findings = New-Object System.Collections.Generic.List[object]
    $policy = $Data['Policy']
    $userSwitch = $Data['GlobalUserDisabled']
    $value = $null
    $allow = @()
    $deny = @()
    $control = @()
    if ($null -ne $policy) {
        $value = $policy.Value
        $allow = @(Get-StoreBgItems -Value $policy.ForceAllow)
        $deny = @(Get-StoreBgItems -Value $policy.ForceDeny)
        $control = @(Get-StoreBgItems -Value $policy.UserControl)
    }
    $policyDenies = ($null -ne $value -and [int]$value -eq 2)
    $userDisabled = ($null -ne $userSwitch -and [int]$userSwitch -eq 1)
    $valueText = 'ausente'
    if ($null -ne $value) { $valueText = [string]$value }
    $globalText = 'ausente'
    if ($null -ne $userSwitch) { $globalText = [string]$userSwitch }
    $evidence = "LetAppsRunInBackground=$valueText GlobalUserDisabled=$globalText ForceAllow=$($allow.Count) ForceDeny=$($deny.Count) UserInControl=$($control.Count)"
    $lists = @(
        (Get-StoreBgListText -Label 'Exceções ForceAllow' -List $allow),
        (Get-StoreBgListText -Label 'ForceDeny' -List $deny),
        (Get-StoreBgListText -Label 'UserInControl' -List $control)
    ) -join '. '
    if ($policyDenies -or $userDisabled) {
        $reasons = New-Object System.Collections.Generic.List[string]
        if ($policyDenies) { $reasons.Add('a política LetAppsRunInBackground está em 2 (forçar negar)') }
        if ($userDisabled) { $reasons.Add('GlobalUserDisabled está em 1 (segundo plano desligado para todos os apps do usuário)') }
        $findings.Add((New-StoreBgFinding -Check 'storebg-policy' -Verdict 'review' -Subject 'Segundo plano da Store' `
                    -Detail ("Apps da Store não rodam em segundo plano: " + ($reasons -join ' e ') + ". $lists.") -Evidence $evidence))
        $installed = $Data['Packages']
        if ($null -eq $installed) {
            $findings.Add((New-StoreBgFinding -Check 'storebg-packages' -Verdict 'unknown' -Subject 'Pacotes que dependem de segundo plano' `
                        -Detail 'A lista de pacotes instalados não foi coletada, então não dá para saber quais apps perdem notificações e sincronização.' `
                        -Evidence 'Get-AppxPackage indisponível'))
        }
        else {
            $dependents = @(Get-StoreBgDependentPackages -Packages @(Get-StoreBgItems -Value $installed) -Patterns @($Config.store_background_dependent_packages))
            $blocked = @($dependents | Where-Object { -not (Test-StoreBgListed -Family $_ -List $allow) })
            $allowed = @($dependents | Where-Object { Test-StoreBgListed -Family $_ -List $allow })
            if ($blocked.Count -gt 0) {
                $denied = @($blocked | Where-Object { Test-StoreBgListed -Family $_ -List $deny })
                $note = ''
                if ($denied.Count -gt 0) { $note = ' Em ForceDeny: ' + ($denied -join ', ') + '.' }
                $findings.Add((New-StoreBgFinding -Check 'storebg-packages' -Verdict 'review' -Subject 'Pacotes que dependem de segundo plano, sem exceção' `
                            -Detail ("Instalados e fora de ForceAllow, perdem notificações e sincronização com o segundo plano bloqueado: " + ($blocked -join ', ') + ".$note") `
                            -Evidence ("instalados=$($dependents.Count) sem_excecao=$($blocked.Count) com_excecao=$($allowed.Count)")))
            }
            else {
                $detail = 'Nenhum pacote instalado que dependa de segundo plano está fora de ForceAllow.'
                if ($allowed.Count -gt 0) { $detail += ' Com exceção: ' + ($allowed -join ', ') + '.' }
                $findings.Add((New-StoreBgFinding -Check 'storebg-packages' -Verdict 'keep' -Subject 'Pacotes que dependem de segundo plano' `
                            -Detail $detail -Evidence ("instalados=$($dependents.Count) sem_excecao=0 com_excecao=$($allowed.Count)")))
            }
        }
    }
    else {
        $findings.Add((New-StoreBgFinding -Check 'storebg-policy' -Verdict 'keep' -Subject 'Segundo plano da Store' `
                    -Detail ("O segundo plano dos apps da Store não está bloqueado (política: " + (Get-StoreBgPolicyText -Value $value) + "). $lists.") -Evidence $evidence))
    }
    foreach ($problem in @(Get-StoreBgItems -Value $Data['Errors'])) {
        $findings.Add((New-StoreBgFinding -Check 'storebg-collector' -Verdict 'unknown' -Subject ([string]$problem.Collector) `
                    -Detail 'Falha ao coletar esta fonte; ela não foi avaliada.' -Evidence ([string]$problem.Message)))
    }
    @($findings.ToArray())
}

function Open-StoreBgRegistryKey {
    param(
        [Parameter(Mandatory)][string]$Hive,
        [Parameter(Mandatory)][string]$SubKey
    )
    $base = [Microsoft.Win32.RegistryKey]::OpenBaseKey([Microsoft.Win32.RegistryHive]$Hive, [Microsoft.Win32.RegistryView]::Registry64)
    try { $base.OpenSubKey($SubKey, $false) }
    finally { $base.Dispose() }
}

function Get-StoreBgNullableInt {
    param($Key, [string]$Name)
    $raw = $Key.GetValue($Name)
    if ($null -eq $raw) { return $null }
    [int]$raw
}

function Get-StoreBgList {
    param($Key, [string]$Name)
    $raw = $Key.GetValue($Name)
    if ($null -eq $raw) { return @() }
    @($raw | ForEach-Object { [string]$_ } | Where-Object { -not [string]::IsNullOrWhiteSpace($_) })
}

function Get-StoreBgPolicyCollected {
    $key = Open-StoreBgRegistryKey -Hive 'LocalMachine' -SubKey $script:StoreBgPolicyPath
    if ($null -eq $key) {
        return [pscustomobject]@{ Value = $null; ForceAllow = @(); ForceDeny = @(); UserControl = @() }
    }
    try {
        [pscustomobject]@{
            Value       = (Get-StoreBgNullableInt -Key $key -Name 'LetAppsRunInBackground')
            ForceAllow  = @(Get-StoreBgList -Key $key -Name 'LetAppsRunInBackground_ForceAllowTheseApps')
            ForceDeny   = @(Get-StoreBgList -Key $key -Name 'LetAppsRunInBackground_ForceDenyTheseApps')
            UserControl = @(Get-StoreBgList -Key $key -Name 'LetAppsRunInBackground_UserInControlOfTheseApps')
        }
    }
    finally { $key.Dispose() }
}

function Get-StoreBgGlobalCollected {
    $key = Open-StoreBgRegistryKey -Hive 'CurrentUser' -SubKey $script:StoreBgUserPath
    if ($null -eq $key) { return $null }
    try { Get-StoreBgNullableInt -Key $key -Name 'GlobalUserDisabled' }
    finally { $key.Dispose() }
}

function Get-StoreBgPackagesCollected {
    @(Get-AppxPackage -ErrorAction Stop | ForEach-Object {
            [pscustomobject]@{ Name = [string]$_.Name; PackageFamilyName = [string]$_.PackageFamilyName }
        })
}

function Invoke-StoreBgAudit {
    param([string]$ConfigPath)
    $loaded = Get-StoreBgConfig -Path $ConfigPath
    $errors = New-Object System.Collections.Generic.List[object]
    if ($null -ne $loaded.Problem) {
        $errors.Add([pscustomobject]@{ Collector = 'configuração'; Message = "Configuração ilegível, valores padrão em uso: $($loaded.Problem)" })
    }
    $data = @{ Policy = $null; GlobalUserDisabled = $null; Packages = $null; Errors = @() }
    try { $data['Policy'] = Get-StoreBgPolicyCollected }
    catch { $errors.Add([pscustomobject]@{ Collector = 'Política AppPrivacy'; Message = [string]$_.Exception.Message }) }
    try { $data['GlobalUserDisabled'] = Get-StoreBgGlobalCollected }
    catch { $errors.Add([pscustomobject]@{ Collector = 'BackgroundAccessApplications'; Message = [string]$_.Exception.Message }) }
    try { $data['Packages'] = @(Get-StoreBgPackagesCollected) }
    catch { $errors.Add([pscustomobject]@{ Collector = 'Get-AppxPackage'; Message = [string]$_.Exception.Message }) }
    $data['Errors'] = @($errors.ToArray())
    @(Get-StoreBgFindings -Data $data -Config $loaded.Values)
}

if ($MyInvocation.InvocationName -ne '.') {
    [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
    if ($env:OS -ne 'Windows_NT') {
        $all = @(New-StoreBgFinding -Check 'storebg-collector' -Verdict 'not covered' -Subject 'segundo plano da Store' `
                -Detail 'A política de segundo plano da Store só existe no Windows.' -Evidence ([string]$env:OS))
    }
    else { $all = @(Invoke-StoreBgAudit -ConfigPath $ConfigPath) }
    ConvertTo-Json -InputObject $all -Depth 4
}
