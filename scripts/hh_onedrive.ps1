[CmdletBinding()]
param(
    [string]$ConfigPath
)

Set-StrictMode -Version Latest

$script:OneDriveDefaults = [ordered]@{
    onedrive_ignored_accounts = @('FileCoAuth')
}

$script:OneDriveAccountsPath = 'Software\Microsoft\OneDrive\Accounts'
$script:OneDriveProvidersPath = 'Software\SyncEngines\Providers\OneDrive'
$script:OneDriveCredentialMarkers = @('OneDrive Cached Credential', 'Microsoft_OneDrive_Cookies')

function New-OneDriveFinding {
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

function Get-OneDriveConfig {
    param([string]$Path)
    $config = [ordered]@{}
    foreach ($key in $script:OneDriveDefaults.Keys) { $config[$key] = @($script:OneDriveDefaults[$key]) }
    $problem = $null
    if (-not [string]::IsNullOrWhiteSpace($Path) -and (Test-Path -LiteralPath $Path -PathType Leaf)) {
        try {
            $raw = Get-Content -LiteralPath $Path -Raw -Encoding UTF8 | ConvertFrom-Json
            if ($null -eq $raw -or $raw -isnot [pscustomobject]) { throw 'o arquivo de configuração não é um objeto JSON' }
            foreach ($key in @($script:OneDriveDefaults.Keys)) {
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

function Get-OneDriveItems {
    param($Value)
    @($Value | Where-Object { $null -ne $_ })
}

function Test-OneDriveNameIgnored {
    param([string]$Name, [string[]]$Patterns)
    foreach ($pattern in @($Patterns)) {
        if (-not [string]::IsNullOrWhiteSpace($pattern) -and $Name -like $pattern) { return $true }
    }
    $false
}

function Get-OneDriveFolderState {
    param(
        [AllowNull()][string]$Path,
        [Parameter(Mandatory)][scriptblock]$Exists
    )
    if ([string]::IsNullOrWhiteSpace($Path)) { return 'empty' }
    $expanded = [System.Environment]::ExpandEnvironmentVariables($Path.Trim())
    if ([bool](& $Exists $expanded)) { return 'ok' }
    $root = [System.IO.Path]::GetPathRoot($expanded)
    if (-not [string]::IsNullOrWhiteSpace($root) -and -not [bool](& $Exists $root)) { return 'missing-drive' }
    'missing-folder'
}

function Get-OneDriveCredentialAccount {
    param([string]$Target)
    $match = [regex]::Match($Target, 'Business(?<n>\d+)', [System.Text.RegularExpressions.RegexOptions]::IgnoreCase)
    if ($match.Success) { return ('Business' + $match.Groups['n'].Value) }
    $null
}

function Get-OneDriveCredentialTargets {
    param([string[]]$Lines)
    $targets = New-Object System.Collections.Generic.List[string]
    foreach ($line in @(Get-OneDriveItems -Value $Lines)) {
        $text = ([string]$line).Trim()
        foreach ($marker in $script:OneDriveCredentialMarkers) {
            if ($text.IndexOf($marker, [System.StringComparison]::OrdinalIgnoreCase) -ge 0) {
                $targets.Add($text)
                break
            }
        }
    }
    @($targets.ToArray())
}

function Get-OneDriveAccountFindings {
    param(
        [object[]]$Accounts,
        [string[]]$IgnoredAccounts,
        [Parameter(Mandatory)][scriptblock]$Exists
    )
    $findings = New-Object System.Collections.Generic.List[object]
    foreach ($account in @(Get-OneDriveItems -Value $Accounts)) {
        $name = [string]$account.Name
        if (Test-OneDriveNameIgnored -Name $name -Patterns $IgnoredAccounts) { continue }
        $folder = [string]$account.UserFolder
        $email = [string]$account.UserEmail
        $who = $name
        if ($email.Length -gt 0) { $who = "$name ($email)" }
        $evidence = "$($account.KeyPath) UserFolder=$folder"
        switch (Get-OneDriveFolderState -Path $folder -Exists $Exists) {
            'ok' {
                $findings.Add((New-OneDriveFinding -Check 'onedrive-account' -Verdict 'keep' -Subject $name `
                            -Detail "A conta $who aponta para uma pasta existente: $folder." -Evidence $evidence))
            }
            'empty' {
                $findings.Add((New-OneDriveFinding -Check 'onedrive-account' -Verdict 'candidate' -Subject $name `
                            -Detail "A conta $who não tem pasta sincronizada (UserFolder vazio): resíduo de uma conta removida ou nunca concluída. Remover a chave é ação manual do usuário." `
                            -Evidence $evidence))
            }
            'missing-drive' {
                $findings.Add((New-OneDriveFinding -Check 'onedrive-account' -Verdict 'candidate' -Subject $name `
                            -Detail "A pasta da conta $who ($folder) está em uma unidade que não existe agora; confirme que não é um disco apenas desconectado. Remover a chave é ação manual do usuário." `
                            -Evidence $evidence))
            }
            default {
                $findings.Add((New-OneDriveFinding -Check 'onedrive-account' -Verdict 'candidate' -Subject $name `
                            -Detail "A pasta da conta $who não existe no disco: $folder. Resíduo de uma conta removida. Remover a chave é ação manual do usuário." `
                            -Evidence $evidence))
            }
        }
    }
    @($findings.ToArray())
}

function Get-OneDriveMountFindings {
    param(
        [object[]]$Mounts,
        [Parameter(Mandatory)][scriptblock]$Exists
    )
    $findings = New-Object System.Collections.Generic.List[object]
    $valid = New-Object System.Collections.Generic.List[string]
    foreach ($mount in @(Get-OneDriveItems -Value $Mounts)) {
        $id = [string]$mount.Id
        $point = [string]$mount.MountPoint
        $evidence = "$($mount.KeyPath) MountPoint=$point"
        switch (Get-OneDriveFolderState -Path $point -Exists $Exists) {
            'ok' { $valid.Add("$id=$point") }
            'empty' {
                $findings.Add((New-OneDriveFinding -Check 'onedrive-mountpoint' -Verdict 'review' -Subject $id `
                            -Detail 'O provedor de sincronização não tem MountPoint; confirme a que conta ele pertence.' -Evidence $evidence))
            }
            'missing-drive' {
                $findings.Add((New-OneDriveFinding -Check 'onedrive-mountpoint' -Verdict 'candidate' -Subject $id `
                            -Detail "O MountPoint ($point) está em uma unidade que não existe agora; confirme que não é um disco apenas desconectado. Remover a chave é ação manual do usuário." `
                            -Evidence $evidence))
            }
            default {
                $findings.Add((New-OneDriveFinding -Check 'onedrive-mountpoint' -Verdict 'candidate' -Subject $id `
                            -Detail "O MountPoint do provedor de sincronização não existe no disco: $point. Resíduo de uma conta removida. Remover a chave é ação manual do usuário." `
                            -Evidence $evidence))
            }
        }
    }
    if ($valid.Count -gt 0) {
        $findings.Add((New-OneDriveFinding -Check 'onedrive-mountpoint' -Verdict 'keep' -Subject 'Pontos de montagem válidos' `
                    -Detail ("$($valid.Count) ponto(s) de montagem existente(s): " + ($valid -join '; ')) -Evidence ("validos=$($valid.Count)")))
    }
    @($findings.ToArray())
}

function Get-OneDriveCredentialFindings {
    param(
        [AllowNull()][object[]]$Accounts,
        [AllowNull()][string[]]$CredentialLines
    )
    if ($null -eq $Accounts -or $null -eq $CredentialLines) {
        return @(New-OneDriveFinding -Check 'onedrive-credential' -Verdict 'unknown' -Subject 'Credenciais do OneDrive' `
                -Detail 'Sem a lista de contas ou de credenciais não dá para saber quais credenciais estão órfãs.' -Evidence 'coleta incompleta')
    }
    $names = @(Get-OneDriveItems -Value $Accounts | ForEach-Object { [string]$_.Name })
    $targets = @(Get-OneDriveCredentialTargets -Lines $CredentialLines)
    $orphans = [ordered]@{}
    $matched = 0
    foreach ($target in $targets) {
        $account = Get-OneDriveCredentialAccount -Target $target
        if ($null -eq $account) { $matched++; continue }
        $registered = $false
        foreach ($name in $names) { if ($name -ieq $account) { $registered = $true } }
        if ($registered) { $matched++; continue }
        if (-not $orphans.Contains($account)) { $orphans[$account] = New-Object System.Collections.Generic.List[string] }
        $orphans[$account].Add($target)
    }
    $findings = New-Object System.Collections.Generic.List[object]
    foreach ($account in $orphans.Keys) {
        $list = @($orphans[$account].ToArray())
        $findings.Add((New-OneDriveFinding -Check 'onedrive-credential' -Verdict 'candidate' -Subject $account `
                    -Detail ("$($list.Count) credencial(is) do Gerenciador de Credenciais sem conta $account no registro do OneDrive: " + ($list -join '; ') + ". Remover é ação manual do usuário.") `
                    -Evidence ("cmdkey /list alvos=$($list.Count)")))
    }
    if ($matched -gt 0) {
        $findings.Add((New-OneDriveFinding -Check 'onedrive-credential' -Verdict 'keep' -Subject 'Credenciais do OneDrive com conta' `
                    -Detail "$matched credencial(is) do OneDrive pertencem a contas presentes no registro (ou à conta pessoal)." -Evidence ("com_conta=$matched")))
    }
    @($findings.ToArray())
}

function Get-OneDriveFindings {
    param(
        [Parameter(Mandatory)][hashtable]$Data,
        [Parameter(Mandatory)]$Config,
        [Parameter(Mandatory)][scriptblock]$Exists
    )
    $findings = New-Object System.Collections.Generic.List[object]
    $ignored = @($Config.onedrive_ignored_accounts)
    $accounts = $Data['Accounts']
    if ($null -ne $accounts) {
        foreach ($finding in @(Get-OneDriveAccountFindings -Accounts @(Get-OneDriveItems -Value $accounts) -IgnoredAccounts $ignored -Exists $Exists)) { $findings.Add($finding) }
    }
    if ($null -ne $Data['Mounts']) {
        foreach ($finding in @(Get-OneDriveMountFindings -Mounts @(Get-OneDriveItems -Value $Data['Mounts']) -Exists $Exists)) { $findings.Add($finding) }
    }
    $accountList = $null
    if ($null -ne $accounts) { $accountList = @(Get-OneDriveItems -Value $accounts) }
    $lines = $null
    if ($null -ne $Data['CredentialLines']) { $lines = @(Get-OneDriveItems -Value $Data['CredentialLines']) }
    foreach ($finding in @(Get-OneDriveCredentialFindings -Accounts $accountList -CredentialLines $lines)) { $findings.Add($finding) }
    foreach ($problem in @(Get-OneDriveItems -Value $Data['Errors'])) {
        $findings.Add((New-OneDriveFinding -Check 'onedrive-collector' -Verdict 'unknown' -Subject ([string]$problem.Collector) `
                    -Detail 'Falha ao coletar esta fonte; ela não foi avaliada.' -Evidence ([string]$problem.Message)))
    }
    @($findings.ToArray())
}

function Open-OneDriveRegistryKey {
    param([Parameter(Mandatory)][string]$SubKey)
    $base = [Microsoft.Win32.RegistryKey]::OpenBaseKey([Microsoft.Win32.RegistryHive]::CurrentUser, [Microsoft.Win32.RegistryView]::Registry64)
    try { $base.OpenSubKey($SubKey, $false) }
    finally { $base.Dispose() }
}

function Get-OneDriveStringValue {
    param($Key, [string]$Name)
    $raw = $Key.GetValue($Name, $null, [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
    if ($null -eq $raw) { return '' }
    [string]$raw
}

function Get-OneDriveAccountsCollected {
    $base = Open-OneDriveRegistryKey -SubKey $script:OneDriveAccountsPath
    if ($null -eq $base) { return @() }
    $rows = New-Object System.Collections.Generic.List[object]
    try {
        foreach ($name in $base.GetSubKeyNames()) {
            $key = $base.OpenSubKey($name, $false)
            if ($null -eq $key) { continue }
            try {
                $rows.Add([pscustomobject]@{
                        Name       = $name
                        UserFolder = (Get-OneDriveStringValue -Key $key -Name 'UserFolder')
                        UserEmail  = (Get-OneDriveStringValue -Key $key -Name 'UserEmail')
                        KeyPath    = "HKCU\$($script:OneDriveAccountsPath)\$name"
                    })
            }
            finally { $key.Dispose() }
        }
    }
    finally { $base.Dispose() }
    @($rows.ToArray())
}

function Get-OneDriveMountsCollected {
    $base = Open-OneDriveRegistryKey -SubKey $script:OneDriveProvidersPath
    if ($null -eq $base) { return @() }
    $rows = New-Object System.Collections.Generic.List[object]
    try {
        foreach ($id in $base.GetSubKeyNames()) {
            $key = $base.OpenSubKey($id, $false)
            if ($null -eq $key) { continue }
            try {
                $rows.Add([pscustomobject]@{
                        Id         = $id
                        MountPoint = (Get-OneDriveStringValue -Key $key -Name 'MountPoint')
                        KeyPath    = "HKCU\$($script:OneDriveProvidersPath)\$id"
                    })
            }
            finally { $key.Dispose() }
        }
    }
    finally { $base.Dispose() }
    @($rows.ToArray())
}

function Get-OneDriveCredentialLinesCollected {
    $output = @(& cmdkey.exe /list 2>&1 | ForEach-Object { [string]$_ })
    if ($LASTEXITCODE -ne 0) { throw "cmdkey /list terminou com código $LASTEXITCODE" }
    @(Get-OneDriveCredentialTargets -Lines $output)
}

function Invoke-OneDriveAudit {
    param([string]$ConfigPath)
    $loaded = Get-OneDriveConfig -Path $ConfigPath
    $errors = New-Object System.Collections.Generic.List[object]
    if ($null -ne $loaded.Problem) {
        $errors.Add([pscustomobject]@{ Collector = 'configuração'; Message = "Configuração ilegível, valores padrão em uso: $($loaded.Problem)" })
    }
    $data = @{ Accounts = $null; Mounts = $null; CredentialLines = $null; Errors = @() }
    try { $data['Accounts'] = @(Get-OneDriveAccountsCollected) }
    catch { $errors.Add([pscustomobject]@{ Collector = 'Contas do OneDrive'; Message = [string]$_.Exception.Message }) }
    try { $data['Mounts'] = @(Get-OneDriveMountsCollected) }
    catch { $errors.Add([pscustomobject]@{ Collector = 'Provedores de sincronização'; Message = [string]$_.Exception.Message }) }
    try { $data['CredentialLines'] = @(Get-OneDriveCredentialLinesCollected) }
    catch { $errors.Add([pscustomobject]@{ Collector = 'Gerenciador de Credenciais'; Message = [string]$_.Exception.Message }) }
    $data['Errors'] = @($errors.ToArray())
    $exists = { param($path) [System.IO.Directory]::Exists([string]$path) }
    @(Get-OneDriveFindings -Data $data -Config $loaded.Values -Exists $exists)
}

if ($MyInvocation.InvocationName -ne '.') {
    [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
    if ($env:OS -ne 'Windows_NT') {
        $all = @(New-OneDriveFinding -Check 'onedrive-collector' -Verdict 'not covered' -Subject 'resíduo do OneDrive' `
                -Detail 'A checagem de resíduo do OneDrive só existe no Windows.' -Evidence ([string]$env:OS))
    }
    else { $all = @(Invoke-OneDriveAudit -ConfigPath $ConfigPath) }
    ConvertTo-Json -InputObject $all -Depth 4
}
