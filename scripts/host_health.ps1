[CmdletBinding()]
param(
    [string]$ConfigPath,
    [switch]$Bisect
)

$script:HostHealthChecks = @(
    'hh_tasks.ps1',
    'hh_aimemory.ps1',
    'hh_profile.ps1',
    'hh_startup.ps1',
    'hh_storebg.ps1',
    'hh_onedrive.ps1',
    'hh_driveletters.ps1',
    'hh_tempgrowth.ps1',
    'hh_extracaches.ps1'
)
$script:VerdictRank = @{ 'candidate' = 0; 'review' = 1; 'unknown' = 2; 'not covered' = 3; 'keep' = 4 }

function New-HostHealthFinding {
    param([string]$Check, [string]$Verdict, [string]$Subject, [string]$Detail, [string]$Evidence)
    [pscustomobject]@{ check = $Check; verdict = $Verdict; subject = $Subject; detail = $Detail; evidence = $Evidence }
}

function Invoke-HostHealthCheck {
    param([string]$ScriptPath, [string]$ConfigPath, [string]$HostPath, [bool]$Bisect)
    $name = [System.IO.Path]::GetFileName($ScriptPath)
    $arguments = @('-NoProfile', '-NonInteractive', '-File', $ScriptPath)
    if ($ConfigPath) { $arguments += @('-ConfigPath', $ConfigPath) }
    if ($Bisect -and $name -eq 'hh_profile.ps1') { $arguments += '-Bisect' }
    try {
        $raw = & $HostPath @arguments 2>&1 | Out-String
        $exit = $LASTEXITCODE
        if ($exit -ne 0) {
            return @(New-HostHealthFinding -Check $name -Verdict 'unknown' -Subject $name -Detail "A checagem terminou com codigo $exit." -Evidence $raw.Trim())
        }
        $parsed = $raw | ConvertFrom-Json
        return @($parsed)
    }
    catch {
        return @(New-HostHealthFinding -Check $name -Verdict 'unknown' -Subject $name -Detail 'A saida da checagem nao pode ser lida.' -Evidence $_.Exception.Message)
    }
}

function Get-HostHealthFindings {
    param([string]$ScriptsRoot, [string]$ConfigPath, [string]$HostPath, [bool]$Bisect)
    $all = New-Object System.Collections.Generic.List[object]
    foreach ($check in $script:HostHealthChecks) {
        $path = Join-Path $ScriptsRoot $check
        if (-not (Test-Path -LiteralPath $path)) {
            $all.Add((New-HostHealthFinding -Check $check -Verdict 'unknown' -Subject $check -Detail 'Script da checagem ausente.' -Evidence $path))
            continue
        }
        foreach ($finding in @(Invoke-HostHealthCheck -ScriptPath $path -ConfigPath $ConfigPath -HostPath $HostPath -Bisect $Bisect)) { $all.Add($finding) }
    }
    $ranked = @($all | Sort-Object @{ Expression = { $script:VerdictRank[[string]$_.verdict] } }, check, subject)
    return $ranked
}

if ($MyInvocation.InvocationName -ne '.') {
    $hostPath = [System.Environment]::ProcessPath
    $findings = @(Get-HostHealthFindings -ScriptsRoot $PSScriptRoot -ConfigPath $ConfigPath -HostPath $hostPath -Bisect ([bool]$Bisect))
    ConvertTo-Json -InputObject $findings -Depth 6
}
