param([string]$ConfigPath)

$script:HhExtraConfigPath = $ConfigPath

. (Join-Path $PSScriptRoot 'hh_tempgrowth.ps1')

$script:HhExtraCheck = 'extra-cache-root'
$script:HhCacheKinds = @{
    'pnpm-store' = [pscustomobject]@{
        Hardlinks = $true
        Advice    = 'a remoção segura do store é pnpm store prune, executado por você; apagar a pasta libera pouco espaço enquanto houver projetos com hardlinks para ela e obriga a baixar tudo de novo'
    }
}
$script:HhGenericCacheAdvice = 'confirme o programa dono e se o conteúdo se regenera; qualquer remoção é um item de plano, depois da confirmação do dono'

function ConvertTo-HhExtraCacheEntries {
    param($Value)
    $entries = New-Object 'System.Collections.Generic.List[object]'
    foreach ($item in @($Value)) {
        if ($null -eq $item) { continue }
        $path = $null
        $kind = $null
        if ($item -is [string]) { $path = $item }
        elseif ($item -is [System.Collections.IDictionary]) {
            if ($item.Contains('path')) { $path = [string]$item['path'] }
            if ($item.Contains('kind')) { $kind = [string]$item['kind'] }
        }
        else {
            $pathProperty = $item.PSObject.Properties['path']
            $kindProperty = $item.PSObject.Properties['kind']
            if ($null -ne $pathProperty) { $path = [string]$pathProperty.Value }
            if ($null -ne $kindProperty) { $kind = [string]$kindProperty.Value }
        }
        if ([string]::IsNullOrWhiteSpace($kind)) { $kind = 'unknown' }
        $expanded = $null
        if (-not [string]::IsNullOrWhiteSpace($path)) { $expanded = [System.Environment]::ExpandEnvironmentVariables($path.Trim()) }
        $entries.Add([pscustomobject]@{ Path = $expanded; Kind = $kind.Trim() })
    }
    return $entries.ToArray()
}

function Get-ExtraCacheFinding {
    param(
        [Parameter(Mandatory)]$Entry,
        [Parameter(Mandatory)][string]$State,
        $Tree,
        [bool]$Protected = $false,
        [string[]]$ProtectedInside = @(),
        [datetime]$NowUtc = [datetime]::UtcNow
    )
    $subject = [string]$Entry.Path + ' (' + $Entry.Kind + ')'
    if ($State -eq 'absent') {
        return New-HhFinding -Check $script:HhExtraCheck -Verdict 'keep' -Subject $subject -Detail 'A raiz não existe nesta máquina e foi ignorada; se ela saiu de uso, remova a entrada de extra_cache_roots.'
    }
    if ($State -ne 'present') {
        return New-HhFinding -Check $script:HhExtraCheck -Verdict 'unknown' -Subject $subject -Detail ('A raiz não pôde ser lida (estado: ' + $State + '), então não foi medida.')
    }
    if ($null -eq $Tree -or [string]$Tree.Reason -eq 'root-is-link' -or [string]$Tree.Reason -eq 'not-a-directory') {
        $reason = if ($null -eq $Tree) { 'sem medição' } else { [string]$Tree.Reason }
        return New-HhFinding -Check $script:HhExtraCheck -Verdict 'unknown' -Subject $subject -Detail ('A raiz não pôde ser medida (' + $reason + '); links não são seguidos, então informe o destino real em extra_cache_roots.')
    }
    $kindInfo = $script:HhCacheKinds[[string]$Entry.Kind]
    $sizeText = Format-HhBytes -Bytes ([long]$Tree.Bytes)
    $partial = ($Tree.Truncated -or [int]$Tree.Errors -gt 0)
    $detail = 'Tamanho aparente: ' + $sizeText + ' (' + $Tree.Files + ' arquivos, ' + $Tree.Dirs + ' pastas); arquivo mais recente: ' + (Format-HhAge -NewestUtc $Tree.NewestWriteUtc -NowUtc $NowUtc) + '.'
    if ($null -ne $kindInfo -and $kindInfo.Hardlinks) {
        $detail += ' Os hardlinks podem inflar o total: o mesmo arquivo aparece uma vez por link e o espaço liberável tende a ser menor.'
    }
    $advice = if ($null -ne $kindInfo) { [string]$kindInfo.Advice } else { $script:HhGenericCacheAdvice }
    $evidence = 'entradas visitadas: ' + $Tree.Entries + '; links não seguidos: ' + $Tree.Links + '; erros de leitura: ' + $Tree.Errors
    if ($Protected) {
        $detail += ' A raiz está dentro de protected_paths: a skill nunca planeja a remoção dela.'
        return New-HhFinding -Check $script:HhExtraCheck -Verdict 'keep' -Subject $subject -Detail $detail -Evidence $evidence
    }
    if (@($ProtectedInside).Count -gt 0) { $detail += ' A raiz contém caminhos protegidos: ' + (@($ProtectedInside) -join ', ') + '.' }
    if ($partial) {
        $detail += ' A medição é parcial (limite de entradas, de tempo ou erro de leitura), então o tamanho é um mínimo.'
        return New-HhFinding -Check $script:HhExtraCheck -Verdict 'unknown' -Subject $subject -Detail ($detail + ' Orientação: ' + $advice + '.') -Evidence $evidence
    }
    $detail += ' Revisão do dono, nunca candidato automático: ' + $advice + '.'
    return New-HhFinding -Check $script:HhExtraCheck -Verdict 'review' -Subject $subject -Detail $detail -Evidence $evidence
}

function Get-ExtraCacheFindings {
    param(
        [object[]]$Entries = @(),
        [string[]]$ProtectedPaths = @(),
        [int]$MaxEntries = 200000,
        [double]$BudgetSeconds = 120,
        [datetime]$NowUtc = [datetime]::UtcNow
    )
    $findings = New-Object 'System.Collections.Generic.List[object]'
    foreach ($entry in @($Entries)) {
        if ([string]::IsNullOrWhiteSpace([string]$entry.Path)) {
            $findings.Add((New-HhFinding -Check $script:HhExtraCheck -Verdict 'unknown' -Subject ('(sem path) (' + $entry.Kind + ')') -Detail 'A entrada de extra_cache_roots não tem o campo path e foi ignorada.'))
            continue
        }
        $state = Get-PathState -Path $entry.Path
        $tree = $null
        $protected = $false
        $inside = @()
        if ($state -eq 'present') {
            $protected = Test-HhProtectedPath -Path $entry.Path -ProtectedPaths $ProtectedPaths
            $inside = @(Get-HhProtectedInside -Root $entry.Path -ProtectedPaths $ProtectedPaths)
            $probe = ConvertTo-ProbePath -Path $entry.Path
            $attributes = [System.IO.File]::GetAttributes($probe)
            if ($attributes -band [System.IO.FileAttributes]::ReparsePoint) {
                $tree = [pscustomobject]@{ Reason = 'root-is-link' }
            }
            elseif (-not ($attributes -band [System.IO.FileAttributes]::Directory)) {
                $tree = [pscustomobject]@{ Reason = 'not-a-directory' }
            }
            else {
                $tree = Measure-HhTree -Path $entry.Path -MaxEntries $MaxEntries -BudgetSeconds $BudgetSeconds
            }
        }
        $findings.Add((Get-ExtraCacheFinding -Entry $entry -State $state -Tree $tree -Protected $protected -ProtectedInside $inside -NowUtc $NowUtc))
    }
    return $findings.ToArray()
}

function Invoke-ExtraCacheCheck {
    param([string]$ConfigPath)
    $findings = New-Object 'System.Collections.Generic.List[object]'
    $settings = Get-HhSettings -ConfigPath $ConfigPath
    if ($settings.ConfigState -eq 'invalid') {
        $findings.Add((New-HhFinding -Check $script:HhExtraCheck -Verdict 'unknown' -Subject 'Configuração' -Detail ('A configuração não pôde ser lida; nenhuma raiz extra foi avaliada: ' + $settings.ConfigError)))
        return $findings.ToArray()
    }
    $entries = @(ConvertTo-HhExtraCacheEntries -Value $settings.ExtraCacheRoots)
    if ($entries.Count -eq 0) {
        $findings.Add((New-HhFinding -Check $script:HhExtraCheck -Verdict 'keep' -Subject 'extra_cache_roots' -Detail 'Nenhuma raiz de cache fora do perfil está configurada.'))
        return $findings.ToArray()
    }
    foreach ($finding in @(Get-ExtraCacheFindings -Entries $entries -ProtectedPaths @($settings.ProtectedPaths) -MaxEntries $settings.MaxEntries -BudgetSeconds $settings.BudgetSeconds)) { $findings.Add($finding) }
    return $findings.ToArray()
}

if ($MyInvocation.InvocationName -ne '.') {
    [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
    Set-StrictMode -Version Latest
    $result = @(Invoke-ExtraCacheCheck -ConfigPath $script:HhExtraConfigPath)
    ConvertTo-Json -InputObject $result -Depth 4
}
