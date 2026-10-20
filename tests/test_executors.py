# ruff: noqa: E501
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"

HAS_PWSH = shutil.which("pwsh") is not None
HAS_WINDOWS_POWERSHELL = shutil.which("powershell") is not None
WINDOWS = sys.platform == "win32"

SHELLS = [
    pytest.param(
        "pwsh",
        id="pwsh7",
        marks=pytest.mark.skipif(not (HAS_PWSH and WINDOWS), reason="needs pwsh on Windows"),
    ),
    pytest.param(
        "powershell",
        id="winps51",
        marks=pytest.mark.skipif(
            not (HAS_WINDOWS_POWERSHELL and WINDOWS), reason="Windows PowerShell 5.1 is not available"
        ),
    ),
]

IMG = "sha256:" + "a" * 64
OTHER_IMG = "sha256:" + "b" * 64
KINDS = ("rmi", "volume", "prune", "registry", "task")
EXPORT_LF = 'Windows Registry Editor Version 5.00\n\n[HKEY_CURRENT_USER\\Software\\TestVendor]\n"Value"="canary"\n'
EXPORT_SHA = hashlib.sha256(EXPORT_LF.encode("utf-8")).hexdigest()

PRELUDE = r"""$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$data = Get-Content -Raw -LiteralPath $env:EXEC_DATA -Encoding UTF8 | ConvertFrom-Json
. (Join-Path $env:EXEC_SCRIPTS 'executors.ps1')
$script:MaintenanceConfigPath = $data.config_file
$script:ExecutionLogRequirement = $true
$script:UninstallProvider = { @() }
$script:ServiceProvider = { @() }
$script:ProcessProvider = { @() }
$script:InUseProvider = { [pscustomobject]@{ Complete = $true; Reason = $null; Lockers = @(); Skipped = 0 } }
$fixedTime = [datetime]::SpecifyKind([datetime]'2026-10-20T10:00:00', [System.DateTimeKind]::Utc)
$clock = { $fixedTime }
$differentVolume = { param($a, $b) $false }
$hashes = Get-CurrentProvenanceHashes -ConfigPath $data.config_file -CatalogPath $data.catalog_file
$script:calls = New-Object System.Collections.Generic.List[object]
$script:rules = New-Object System.Collections.Generic.List[object]
$script:logCounter = 0
$script:currentLog = $null
$script:destructive = $null
$script:snapshot = $null
$script:exportPath = $null
$script:deleteSeen = $null
function Add-Approval([hashtable]$Item) {
    $defaults = @{
        decision       = 'approved'
        decided_by     = 'reviewer'
        decided_utc    = '2026-10-20T10:00:00.0000000Z'
        evidence_state = 'ok'
    }
    foreach ($key in $defaults.Keys) { if (-not $Item.ContainsKey($key)) { $Item[$key] = $defaults[$key] } }
    $Item
}
function New-Plan {
    param($Items, [hashtable]$Extra = @{})
    $call = @{
        Path          = (Join-Path $data.scratch 'plan.json')
        Items         = @($Items | ForEach-Object { Add-Approval $_ })
        CodeSha256    = $hashes.code
        ConfigSha256  = $hashes.config
        CatalogSha256 = $hashes.catalog
        CreatedUtc    = $fixedTime
        SyncRoots     = @()
        Force         = $true
    }
    foreach ($key in $Extra.Keys) { $call[$key] = $Extra[$key] }
    New-CleanupPlan @call
}
function New-Log {
    $script:logCounter++
    New-ExecutionLog -Root $data.log_root -RunId ('run-' + $script:logCounter) -SyncRoots @()
}
function New-Reply($Exit, $Lines = @(), $Err = $null) {
    [pscustomobject]@{ ExitCode = $Exit; Output = @($Lines); Error = $Err }
}
function Add-Rule {
    param([string]$Prefix, [object[]]$Replies)
    $script:rules.Add([pscustomobject]@{ Prefix = $Prefix; Replies = @($Replies); Used = 0 })
}
function Reset-State {
    $script:calls.Clear()
    $script:rules.Clear()
    $script:snapshot = $null
    $script:deleteSeen = $null
    $script:exportPath = $null
}
function Get-LogView {
    param($Log)
    if ($null -eq $Log) { return @() }
    @((Read-ExecutionLog -Log $Log).Entries | ForEach-Object {
            [ordered]@{
                phase  = [string](Get-EntryField -Entry $_ -Name 'phase')
                status = [string]$_.status
                action = [string]$_.action
                item   = [string]$_.plan_item_id
                reason = [string]$_.reason
                backup = [string](Get-EntryField -Entry $_ -Name 'backup')
            }
        })
}
$runner = {
    param($Command, $Arguments)
    if ($Arguments -is [System.Collections.IDictionary]) {
        $text = (@($Arguments.GetEnumerator() | Sort-Object -Property Key | ForEach-Object { [string]$_.Key + '=' + [string]$_.Value }) -join ' ')
    }
    else { $text = @($Arguments) -join ' ' }
    $key = ($Command + ' ' + $text).Trim()
    $script:calls.Add([pscustomobject]@{ Command = $Command; Key = $key; Count = @($Arguments).Count })
    if ($script:destructive -and $key.StartsWith($script:destructive)) {
        $script:snapshot = @(Get-LogView $script:currentLog | ForEach-Object { $_.phase })
    }
    foreach ($rule in $script:rules) {
        if ($key.StartsWith($rule.Prefix)) {
            $index = [math]::Min($rule.Used, $rule.Replies.Count - 1)
            $rule.Used++
            $reply = $rule.Replies[$index]
            if ($reply -is [scriptblock]) { return (& $reply $Command $Arguments) }
            return $reply
        }
    }
    [pscustomobject]@{ ExitCode = 99; Output = @('unexpected'); Error = $null }
}
$img = 'sha256:' + ('a' * 64)
$otherImg = 'sha256:' + ('b' * 64)
$exportText = "Windows Registry Editor Version 5.00`r`n`r`n[HKEY_CURRENT_USER\Software\TestVendor]`r`n`"Value`"=`"canary`"`r`n"
$otherExportText = $exportText.Replace('canary', 'changed')
$exportSha = Get-RegistryExportSha256 -Text $exportText
$script:fakeExport = $exportText
$taskXml = "<?xml version=`"1.0`" encoding=`"UTF-16`"?>`r`n<Task><Actions><Exec><Command>gone</Command></Exec></Actions></Task>"
$taskSha = Get-TaskXmlSha256 -Text $taskXml
function New-TaskObject([string]$Execute) {
    [pscustomobject]@{ Actions = @([pscustomobject]@{ Execute = $Execute }) }
}
$kinds = [ordered]@{}
$kinds.rmi = @{
    Function    = 'Invoke-PlannedDockerRmi'
    Destructive = 'docker rmi '
    Item        = { param($id) @{ id = $id; path = ('image-' + $id); action = 'docker-rmi'; recovery = 'regenerable'; approved_identity = $img; bytes = 100 } }
    Setup       = {
        param($v)
        $seen = $img
        if ($v -eq 'diverge') { $seen = $otherImg }
        $gone = New-Reply 1 @('Error response from daemon: No such image: ' + $img)
        $after = $gone
        if ($v -eq 'verify-present') { $after = New-Reply 0 @($img) }
        if ($v -eq 'absent') { Add-Rule 'docker image inspect' @($gone) }
        else { Add-Rule 'docker image inspect' @((New-Reply 0 @($seen)), $after) }
        $users = @()
        if ($v -eq 'in-use') { $users = @('0123456789ab') }
        if ($v -eq 'ps-fail') { Add-Rule 'docker ps -a -q' @((New-Reply 1 @('Cannot connect to the Docker daemon'))) }
        else { Add-Rule 'docker ps -a -q' @((New-Reply 0 $users)) }
        $removal = New-Reply 0 @('Deleted: ' + $img)
        if ($v -eq 'fail') { $removal = New-Reply 1 @('Error response from daemon: conflict: unable to delete') }
        Add-Rule 'docker rmi' @($removal)
    }
}
$kinds.volume = @{
    Function    = 'Invoke-PlannedDockerVolumeRm'
    Destructive = 'docker volume rm '
    Item        = { param($id) @{ id = $id; path = 'vol-one'; action = 'docker-volume-rm'; recovery = 'regenerable'; approved_identity = 'vol-one|2026-10-01T00:00:00Z'; bytes = 10 } }
    Setup       = {
        param($v)
        $created = '2026-10-01T00:00:00Z'
        if ($v -eq 'diverge') { $created = '2026-10-05T00:00:00Z' }
        $absent = New-Reply 1 @('Error response from daemon: get vol-one: no such volume')
        if ($v -eq 'absent') { Add-Rule 'docker volume inspect' @($absent) }
        else { Add-Rule 'docker volume inspect' @((New-Reply 0 @('vol-one|' + $created)), $absent) }
        $users = @()
        if ($v -eq 'in-use') { $users = @('0123456789ab') }
        if ($v -eq 'ps-fail') { Add-Rule 'docker ps -a -q' @((New-Reply 1 @('Cannot connect to the Docker daemon'))) }
        else { Add-Rule 'docker ps -a -q' @((New-Reply 0 $users)) }
        $removal = New-Reply 0 @('vol-one')
        if ($v -eq 'fail') { $removal = New-Reply 1 @('Error response from daemon: remove vol-one: volume is in use') }
        Add-Rule 'docker volume rm' @($removal)
    }
}
$kinds.prune = @{
    Function    = 'Invoke-PlannedDockerBuilderPrune'
    Destructive = 'docker builder prune'
    Item        = { param($id) @{ id = $id; path = ('builder-' + $id); action = 'docker-builder-prune'; recovery = 'regenerable'; approved_identity = '2026-10-01T00:00:00Z'; bytes = 0 } }
    Setup       = {
        param($v)
        $procs = @()
        if ($v -eq 'build') { $procs = @([pscustomobject]@{ CommandLine = '"C:\Tools\docker.exe" buildx build --tag x .' }) }
        if ($v -eq 'processes-fail') { Add-Rule 'Get-CimInstance' @((New-Reply 1 @() 'access denied')) }
        else { Add-Rule 'Get-CimInstance' @((New-Reply 0 $procs)) }
        Add-Rule 'docker buildx du' @((New-Reply 0 @('ID RECLAIMABLE SIZE', 'Reclaimable:  1.2GB', 'Total:  3.4GB')), (New-Reply 0 @('Reclaimable:  0B', 'Total:  2.2GB')))
        $prune = New-Reply 0 @('Total reclaimed space: 1.2GB')
        if ($v -eq 'fail') { $prune = New-Reply 1 @('Error response from daemon: prune failed') }
        Add-Rule 'docker builder prune' @($prune)
    }
}
$kinds.registry = @{
    Function    = 'Invoke-PlannedRegistryDelete'
    Destructive = 'reg delete '
    Item        = { param($id) $key = 'HKCU:\Software\TestVendor-' + $id; @{ id = $id; path = $key; action = 'registry-delete'; recovery = 'recoverable'; approved_identity = ($key + '|' + $exportSha) } }
    Setup       = {
        param($v)
        $script:fakeExport = $exportText
        if ($v -eq 'diverge') { $script:fakeExport = $otherExportText }
        $export = {
            param($c, $a)
            [System.IO.File]::WriteAllText([string]$a[2], $script:fakeExport, [System.Text.Encoding]::Unicode)
            $script:exportPath = [string]$a[2]
            New-Reply 0 @()
        }
        if ($v -eq 'absent') { Add-Rule 'reg export' @((New-Reply 1 @('ERROR: The system was unable to find the specified registry key or value.'))) }
        elseif ($v -eq 'export-fail') { Add-Rule 'reg export' @((New-Reply 1 @('ERROR: Access is denied.'))) }
        elseif ($v -eq 'export-empty') { Add-Rule 'reg export' @({ param($c, $a) [System.IO.File]::WriteAllBytes([string]$a[2], [byte[]]@()); New-Reply 0 @() }) }
        elseif ($v -eq 'export-missing') { Add-Rule 'reg export' @((New-Reply 0 @())) }
        else { Add-Rule 'reg export' @($export) }
        $delete = {
            param($c, $a)
            $script:deleteSeen = [pscustomobject]@{
                exists = (Test-Path -LiteralPath $script:exportPath)
                sha    = (Get-RegistryExportSha256 -Text ([System.IO.File]::ReadAllText($script:exportPath)))
            }
            New-Reply 0 @()
        }
        if ($v -eq 'fail') { $delete = New-Reply 1 @('ERROR: Access is denied.') }
        Add-Rule 'reg delete' @($delete)
        $query = New-Reply 1 @('ERROR: The system was unable to find the specified registry key or value.')
        if ($v -eq 'verify-present') { $query = New-Reply 0 @('HKEY_CURRENT_USER\Software\TestVendor-i1') }
        Add-Rule 'reg query' @($query)
    }
}
$kinds.task = @{
    Function    = 'Invoke-PlannedTaskDelete'
    Destructive = 'Unregister-ScheduledTask'
    Item        = { param($id) @{ id = $id; path = ('\MaintTest\Old-' + $id); action = 'task-delete'; recovery = 'recoverable'; approved_identity = $taskSha } }
    Setup       = {
        param($v)
        $exe = $data.missing_exe
        if ($v -eq 'exe-exists') { $exe = $data.present_exe }
        if ($v -eq 'exe-relative') { $exe = 'cmd.exe' }
        if ($v -eq 'exe-env') { $exe = '%MAINT_TEST_UNSET_VARIABLE%\app.exe' }
        $gone = New-Reply 0 @()
        if ($v -eq 'absent') { Add-Rule 'Get-ScheduledTask' @($gone) }
        elseif ($v -eq 'ambiguous') { Add-Rule 'Get-ScheduledTask' @((New-Reply 0 @((New-TaskObject $exe), (New-TaskObject $exe)))) }
        elseif ($v -eq 'no-actions') { Add-Rule 'Get-ScheduledTask' @((New-Reply 0 @([pscustomobject]@{ Actions = @() }))) }
        elseif ($v -eq 'verify-present') { Add-Rule 'Get-ScheduledTask' @((New-Reply 0 @((New-TaskObject $exe)))) }
        else { Add-Rule 'Get-ScheduledTask' @((New-Reply 0 @((New-TaskObject $exe))), $gone) }
        $xml = $taskXml
        if ($v -eq 'diverge') { $xml = $taskXml + '<!-- changed -->' }
        if ($v -eq 'export-fail') { Add-Rule 'Export-ScheduledTask' @((New-Reply 1 @() 'failure')) }
        else { Add-Rule 'Export-ScheduledTask' @((New-Reply 0 @($xml))) }
        $unregister = New-Reply 0 @()
        if ($v -eq 'fail') { $unregister = New-Reply 1 @() 'Access is denied' }
        Add-Rule 'Unregister-ScheduledTask' @($unregister)
    }
}
$out = [ordered]@{}
function Get-OtherKind([string]$Kind) { if ($Kind -eq 'volume') { 'rmi' } else { 'volume' } }
function Invoke-Case {
    param(
        [string]$Kind, [string]$Name, [string]$Variant = 'ok', $Items = $null, [string]$Target = 'i1',
        [hashtable]$Call = @{}, [switch]$NoLog, [hashtable]$PlanExtra = @{}, [string]$Token = 'good'
    )
    Reset-State
    $k = $kinds[$Kind]
    & $k.Setup $Variant
    if ($null -eq $Items) { $Items = @(& $k.Item 'i1') }
    $plan = New-Plan -Items $Items -Extra $PlanExtra
    $log = $null
    if (-not $NoLog) { $log = New-Log }
    $script:currentLog = $log
    $script:destructive = $k.Destructive
    $expected = $plan.plan_sha256
    if ($Token -eq 'wrong') { $expected = ('0' * 64) }
    if ($Token -eq 'missing') { $expected = '' }
    $invocation = @{
        Plan               = $plan
        ItemId             = $Target
        ExecutionLog       = $log
        ExpectedPlanSha256 = $expected
        ConfigPath         = $data.config_file
        CatalogPath        = $data.catalog_file
        Runner             = $runner
        Clock              = $clock
        Lot                = 'lot-a'
    }
    foreach ($key in @($Call.Keys)) { $invocation[$key] = $Call[$key] }
    $result = & $k.Function @invocation
    $view = [ordered]@{
        status      = $result.Status
        reason      = $result.Reason
        logged      = $result.Logged
        stopped     = $result.BatchStopped
        backup      = $result.Backup
        command     = @($result.Command)
        calls       = @($script:calls | ForEach-Object { $_.Key })
        destructive = @($script:calls | Where-Object { $_.Key.StartsWith($k.Destructive) }).Count
        argc        = @($script:calls | Where-Object { $_.Key.StartsWith($k.Destructive) } | ForEach-Object { $_.Count })
        snapshot    = $script:snapshot
        log         = @(Get-LogView $log)
        delete_seen = $script:deleteSeen
        backup_text = $null
        plan_sha    = $plan.plan_sha256
    }
    if ($result.Backup -and (Test-Path -LiteralPath $result.Backup)) { $view.backup_text = [System.IO.File]::ReadAllText($result.Backup) }
    $out[$Kind + '|' + $Name] = $view
}
function Invoke-Batch {
    param([string]$Kind)
    Reset-State
    $k = $kinds[$Kind]
    & $k.Setup 'fail'
    $plan = New-Plan -Items @((& $k.Item 'i1'), (& $k.Item 'i2'))
    $log = New-Log
    $script:currentLog = $log
    $script:destructive = $k.Destructive
    $invocation = @{ Plan = $plan; ExpectedPlanSha256 = $plan.plan_sha256; ExecutionLog = $log; ConfigPath = $data.config_file; CatalogPath = $data.catalog_file; Runner = $runner; Clock = $clock; Lot = 'lot-a' }
    $first = & $k.Function @invocation -ItemId 'i1'
    $afterFirst = $script:calls.Count
    $second = & $k.Function @invocation -ItemId 'i2'
    $out[$Kind + '|batch'] = [ordered]@{
        first = $first.Status; first_reason = $first.Reason; second = $second.Status; second_reason = $second.Reason
        second_logged = $second.Logged; calls_after_first = $afterFirst; calls_after_second = $script:calls.Count
        log = @(Get-LogView $log)
    }
}
"""

MATRIX_BODY = r"""
foreach ($kind in $kinds.Keys) {
    $k = $kinds[$kind]
    $other = Get-OtherKind $kind
    Invoke-Case -Kind $kind -Name 'ok'
    $pendingItem = & $k.Item 'i1'; $pendingItem.decision = 'pending'
    Invoke-Case -Kind $kind -Name 'pending' -Items @($pendingItem)
    $rejectedItem = & $k.Item 'i1'; $rejectedItem.decision = 'rejected'
    Invoke-Case -Kind $kind -Name 'rejected' -Items @($rejectedItem)
    $laterPending = & $k.Item 'i2'; $laterPending.decision = 'pending'
    Invoke-Case -Kind $kind -Name 'other-pending' -Items @((& $k.Item 'i1'), $laterPending)
    Invoke-Case -Kind $kind -Name 'hash-changed' -Call @{ CurrentHashes = @{ code = ('0' * 64); config = $hashes.config; catalog = $hashes.catalog } }
    Invoke-Case -Kind $kind -Name 'config-changed' -Call @{ CurrentHashes = @{ code = $hashes.code; config = ('0' * 64); catalog = $hashes.catalog } }
    Invoke-Case -Kind $kind -Name 'token-wrong' -Token 'wrong'
    Invoke-Case -Kind $kind -Name 'token-missing' -Token 'missing'
    Invoke-Case -Kind $kind -Name 'no-log' -NoLog
    Invoke-Case -Kind $kind -Name 'bad-log' -Call @{ ExecutionLog = 'not-a-log' }
    Invoke-Case -Kind $kind -Name 'bad-lot' -Call @{ Lot = 'bad lot' }
    Invoke-Case -Kind $kind -Name 'item-missing' -Target 'zz'
    Invoke-Case -Kind $kind -Name 'wrong-action' -Items @(& $kinds[$other].Item 'i1')
    Invoke-Case -Kind $kind -Name 'stage5-ok' -PlanExtra @{ FrozenListSha256 = ('f' * 64) } -Call @{ Stage5 = $true }
    Invoke-Case -Kind $kind -Name 'stage5-no-frozen' -Call @{ Stage5 = $true }
    $stageRejected = & $k.Item 'i2'; $stageRejected.decision = 'rejected'
    Invoke-Case -Kind $kind -Name 'stage5-rejected' -Items @((& $k.Item 'i1'), $stageRejected) -PlanExtra @{ FrozenListSha256 = ('f' * 64) } -Call @{ Stage5 = $true }
    Invoke-Case -Kind $kind -Name 'frozen-changed' -PlanExtra @{ FrozenListSha256 = ('f' * 64) } -Call @{ Stage5 = $true; CurrentFrozenListSha256 = ('e' * 64) }
    Invoke-Case -Kind $kind -Name 'fail' -Variant 'fail'
    Invoke-Batch -Kind $kind
}
foreach ($kind in @('rmi', 'volume')) {
    Invoke-Case -Kind $kind -Name 'diverge' -Variant 'diverge'
    Invoke-Case -Kind $kind -Name 'in-use' -Variant 'in-use'
    Invoke-Case -Kind $kind -Name 'absent' -Variant 'absent'
    Invoke-Case -Kind $kind -Name 'ps-fail' -Variant 'ps-fail'
}
Invoke-Case -Kind 'rmi' -Name 'verify-present' -Variant 'verify-present'
Invoke-Case -Kind 'prune' -Name 'build' -Variant 'build'
Invoke-Case -Kind 'prune' -Name 'processes-fail' -Variant 'processes-fail'
$futureItem = & $kinds.prune.Item 'i1'; $futureItem.approved_identity = '2027-01-01T00:00:00Z'
Invoke-Case -Kind 'prune' -Name 'future' -Items @($futureItem)
$unpinned = & $kinds.volume.Item 'i1'; $unpinned.approved_identity = 'vol-one'
Invoke-Case -Kind 'volume' -Name 'unpinned' -Items @($unpinned)
foreach ($variant in @('diverge', 'absent', 'export-fail', 'export-empty', 'export-missing', 'verify-present')) {
    Invoke-Case -Kind 'registry' -Name $variant -Variant $variant
}
$mismatch = & $kinds.registry.Item 'i1'; $mismatch.path = 'HKCU:\Software\OtherVendor'
Invoke-Case -Kind 'registry' -Name 'path-mismatch' -Items @($mismatch)
$index = 0
foreach ($keyText in @($data.registry_keys)) {
    $index++
    $item = @{ id = 'i1'; path = $keyText; action = 'registry-delete'; recovery = 'recoverable'; approved_identity = ($keyText + '|' + $exportSha) }
    Invoke-Case -Kind 'registry' -Name ('key-' + $index) -Items @($item)
}
$hklmItem = @{ id = 'i1'; path = 'HKLM:\SOFTWARE\TestVendor'; action = 'registry-delete'; recovery = 'recoverable'; approved_identity = ('HKLM:\SOFTWARE\TestVendor|' + $exportSha) }
Invoke-Case -Kind 'registry' -Name 'hklm-default' -Items @($hklmItem)
Invoke-Case -Kind 'registry' -Name 'hklm-allowed' -Items @($hklmItem) -Call @{ AllowedKeys = @('HKLM\SOFTWARE\TestVendor') }
$systemItem = @{ id = 'i1'; path = 'HKLM:\SYSTEM\Setup'; action = 'registry-delete'; recovery = 'recoverable'; approved_identity = ('HKLM:\SYSTEM\Setup|' + $exportSha) }
Invoke-Case -Kind 'registry' -Name 'system-allowed' -Items @($systemItem) -Call @{ AllowedKeys = @('HKLM\SYSTEM\*') }
Invoke-Case -Kind 'registry' -Name 'empty-allow' -Call @{ AllowedKeys = @() }
Import-MaintenanceConfig -Path $data.config_allow | Out-Null
$configItem = @{ id = 'i1'; path = 'HKCU:\Software\ConfigVendor\App'; action = 'registry-delete'; recovery = 'recoverable'; approved_identity = ('HKCU:\Software\ConfigVendor\App|' + $exportSha) }
Invoke-Case -Kind 'registry' -Name 'config-allowed' -Items @($configItem) -Call @{ CurrentHashes = $hashes }
Invoke-Case -Kind 'registry' -Name 'config-default-key' -Call @{ CurrentHashes = $hashes }
Import-MaintenanceConfig -Path $data.config_file | Out-Null
foreach ($variant in @('diverge', 'exe-exists', 'exe-relative', 'exe-env', 'absent', 'ambiguous', 'no-actions', 'export-fail', 'verify-present')) {
    Invoke-Case -Kind 'task' -Name $variant -Variant $variant
}
$systemTask = & $kinds.task.Item 'i1'; $systemTask.path = '\Microsoft\Windows\Defrag\ScheduledDefrag'
Invoke-Case -Kind 'task' -Name 'system-path' -Items @($systemTask)
$wildTask = & $kinds.task.Item 'i1'; $wildTask.path = '\MaintTest\*'
Invoke-Case -Kind 'task' -Name 'wildcard-path' -Items @($wildTask)
$rootTask = & $kinds.task.Item 'i1'; $rootTask.path = '\RootTask'
Invoke-Case -Kind 'task' -Name 'root-task' -Items @($rootTask)

$out['contract|thrown'] = (Invoke-PlannedCommand -Runner { param($c, $a) throw 'boom' } -Command 'x' -Arguments @())
$out['contract|null'] = (Invoke-PlannedCommand -Runner { param($c, $a) $null } -Command 'x' -Arguments @())
$out['contract|hashtable'] = (Invoke-PlannedCommand -Runner { param($c, $a) @{ ExitCode = 0; Output = @('one', 'two') } } -Command 'x' -Arguments @())
$out['contract|noise'] = (Invoke-PlannedCommand -Runner { param($c, $a) 'noise'; [pscustomobject]@{ ExitCode = '3'; Output = 'single'; Error = 'e' } } -Command 'x' -Arguments @())
$out['contract|default-missing'] = (Invoke-PlannedProcess -Command 'maintenance-test-no-such-command' -Arguments @())
$out | ConvertTo-Json -Depth 8 -Compress
"""

REAL_REGISTRY_BODY = r"""
$guid = [guid]::NewGuid().ToString('N')
$provider = 'HKCU:\Software\MaintenanceSkillTest-' + $guid
$native = 'HKCU\Software\MaintenanceSkillTest-' + $guid
$guid2 = [guid]::NewGuid().ToString('N')
$second = 'HKCU:\Software\MaintenanceSkillTest-' + $guid2
$secondNative = 'HKCU\Software\MaintenanceSkillTest-' + $guid2
$out = [ordered]@{}
try {
    New-Item -Path $provider | Out-Null
    New-ItemProperty -Path $provider -Name 'Canary' -Value 'x' -PropertyType String | Out-Null
    New-Item -Path ($provider + '\Child') | Out-Null
    New-Item -Path $second | Out-Null
    New-ItemProperty -Path $second -Name 'Canary' -Value 'y' -PropertyType String | Out-Null
    function Get-LiveExportSha([string]$Native) {
        $probe = Join-Path $data.scratch ('probe-' + [guid]::NewGuid().ToString('N') + '.reg')
        & reg export $Native $probe /y | Out-Null
        Get-RegistryExportSha256 -Text ([System.IO.File]::ReadAllText($probe))
    }
    $items = @(
        @{ id = 'k1'; path = $provider; action = 'registry-delete'; recovery = 'recoverable'; approved_identity = ($provider + '|' + (Get-LiveExportSha $native)) },
        @{ id = 'k2'; path = $second; action = 'registry-delete'; recovery = 'recoverable'; approved_identity = ($second + '|' + (Get-LiveExportSha $secondNative)) }
    )
    $plan = New-Plan -Items $items
    New-ItemProperty -Path $second -Name 'Late' -Value 'z' -PropertyType String | Out-Null
    $log = New-Log
    $common = @{ Plan = $plan; ExpectedPlanSha256 = $plan.plan_sha256; ExecutionLog = $log; ConfigPath = $data.config_file; CatalogPath = $data.catalog_file; Lot = 'lot-real' }
    $changed = Invoke-PlannedRegistryDelete @common -ItemId 'k2'
    $out.changed = [ordered]@{ status = $changed.Status; reason = $changed.Reason; still_there = (Test-Path -LiteralPath $second); export_exists = (Test-Path -LiteralPath $changed.Backup) }
    $out.before = (Test-Path -LiteralPath $provider)
    $removed = Invoke-PlannedRegistryDelete @common -ItemId 'k1'
    $out.removed = [ordered]@{ status = $removed.Status; reason = $removed.Reason; logged = $removed.Logged; backup = $removed.Backup; export_exists = (Test-Path -LiteralPath $removed.Backup); gone = (-not (Test-Path -LiteralPath $provider)) }
    $out.export_text = [System.IO.File]::ReadAllText($removed.Backup)
    $out.log = @((Read-ExecutionLog -Log $log).Entries | ForEach-Object { [ordered]@{ phase = [string](Get-EntryField -Entry $_ -Name 'phase'); status = [string]$_.status; action = [string]$_.action; item = [string]$_.plan_item_id } })
}
finally {
    foreach ($leftover in @($provider, $second)) {
        if (Test-Path -LiteralPath $leftover) { Remove-Item -LiteralPath $leftover -Recurse -Force }
    }
}
$out.cleanup = [ordered]@{ first = (Test-Path -LiteralPath $provider); second = (Test-Path -LiteralPath $second) }
$out | ConvertTo-Json -Depth 6 -Compress
"""

QUARANTINE_BODY = r"""
$out = [ordered]@{}
$source = Join-Path $data.origin 'bundle'
New-Item -ItemType Directory -Path $source | Out-Null
[System.IO.File]::WriteAllBytes((Join-Path $source 'a.txt'), [byte[]](1..200))
$item = @{ id = 'q1'; path = $source; action = 'move'; recovery = 'quarantine'; destination = $data.quarantine }
$plan = New-Plan -Items @($item)
$log = New-Log
$moved = Move-ToQuarantine -Path $source -QuarantineRoot $data.quarantine -PlanItem $plan.items[0] -Plan $plan -IsSameVolume $differentVolume -Clock $clock -RetentionClass operational -RetentionDays 7 -CurrentHashes $hashes -ExecutionLog $log -Lot 'lot-q' -ExpectedPlanSha256 $plan.plan_sha256
$out.moved = $moved.Status
$receipt = $moved.ReceiptPath
$payload = [string]$moved.Destination
$late = { [datetime]::SpecifyKind([datetime]'2026-10-30T10:00:00', [System.DateTimeKind]::Utc) }
$early = { [datetime]::SpecifyKind([datetime]'2026-10-21T10:00:00', [System.DateTimeKind]::Utc) }
$token = $plan.plan_sha256
function Get-RemovalView($Result) { [ordered]@{ status = $Result.Status; reason = $Result.Reason; logged = $Result.Logged } }
$out.no_plan = Get-RemovalView (Remove-Quarantine -ReceiptPath $receipt -ValidationDone -Clock $late -ExecutionLog $log -Lot 'lot-q')
$out.no_token = Get-RemovalView (Remove-Quarantine -ReceiptPath $receipt -ValidationDone -Clock $late -Plan $plan -ExecutionLog $log -Lot 'lot-q')
$out.wrong_token = Get-RemovalView (Remove-Quarantine -ReceiptPath $receipt -ValidationDone -Clock $late -Plan $plan -ExpectedPlanSha256 ('0' * 64) -ExecutionLog $log -Lot 'lot-q')
$out.no_log = Get-RemovalView (Remove-Quarantine -ReceiptPath $receipt -ValidationDone -Clock $late -Plan $plan -ExpectedPlanSha256 $token)
$out.bad_lot = Get-RemovalView (Remove-Quarantine -ReceiptPath $receipt -ValidationDone -Clock $late -Plan $plan -ExpectedPlanSha256 $token -ExecutionLog $log -Lot 'bad lot')
$otherPlan = New-Plan -Items @(@{ id = 'q1'; path = $data.present_exe; action = 'delete'; recovery = 'regenerable' })
$out.other_plan = Get-RemovalView (Remove-Quarantine -ReceiptPath $receipt -ValidationDone -Clock $late -Plan $otherPlan -ExpectedPlanSha256 $otherPlan.plan_sha256 -ExecutionLog $log -Lot 'lot-q')
$out.early = Get-RemovalView (Remove-Quarantine -ReceiptPath $receipt -ValidationDone -Clock $early -Plan $plan -ExpectedPlanSha256 $token -ExecutionLog $log -Lot 'lot-q')
$out.no_validation = Get-RemovalView (Remove-Quarantine -ReceiptPath $receipt -Clock $late -Plan $plan -ExpectedPlanSha256 $token -ExecutionLog $log -Lot 'lot-q')
$stoppedLog = New-Log
Add-ExecutionLogEntry -Log $stoppedLog -Lot 'lot-x' -Action delete -Path 'x' -Status failed -Reason 'earlier failure' | Out-Null
$out.stopped = Get-RemovalView (Remove-Quarantine -ReceiptPath $receipt -ValidationDone -Clock $late -Plan $plan -ExpectedPlanSha256 $token -ExecutionLog $stoppedLog -Lot 'lot-x')
$out.payload_before = (Test-Path -LiteralPath $payload)
$done = Remove-Quarantine -ReceiptPath $receipt -ValidationDone -Clock $late -Plan $plan -ExpectedPlanSha256 $token -ExecutionLog $log -Lot 'lot-q'
$out.removed = Get-RemovalView $done
$out.payload_after = (Test-Path -LiteralPath $payload)
$out.log = @(Get-LogView $log)
$out.stopped_log = @(Get-LogView $stoppedLog)
$out | ConvertTo-Json -Depth 6 -Compress
"""

REGISTRY_KEYS = [
    "HKLM:\\SYSTEM\\CurrentControlSet\\Services\\TestSvc",
    "HKLM:\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\ProfileList\\S-1-5-21-1",
    "HKCU:\\Software\\Microsoft",
    "HKCU:\\Software\\Classes\\TestClass",
    "HKCU:\\Software",
    "HKLM:\\SOFTWARE\\TestVendor",
    "HKCU:\\Software\\TestVendor\\Deep",
    "HKCR:\\CLSID\\{00000000-0000-0000-0000-000000000000}",
    "HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall",
    "HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\TestApp",
    "HKEY_LOCAL_MACHINE\\SYSTEM\\Setup\\Child",
    "HKCU:\\Software\\TestVendor\\Services",
    "HKCU:\\Software\\JavaSoft\\Prefs",
    "HKCU:\\Software\\Python",
    "HKCU:\\Software\\Node.js",
]
REGISTRY_EXPECTED = [
    "registry-key-denied",
    "registry-key-denied",
    "registry-key-denied",
    "registry-key-denied",
    "registry-key-too-shallow",
    "registry-key-not-allowed",
    "registry-key-not-allowed",
    "registry-hive-not-allowed",
    "registry-key-denied",
    None,
    "registry-key-denied",
    "registry-key-denied",
    "registry-key-denied",
    "registry-key-denied",
    "registry-key-denied",
]


def run_ps(shell: str, workdir: Path, body: str, data: dict) -> dict:
    workdir.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex
    data_file = workdir / f"data_{token}.json"
    data_file.write_text(json.dumps(data), encoding="utf-8")
    script = workdir / f"run_{token}.ps1"
    script.write_text(PRELUDE + body, encoding="utf-8")
    env = {**os.environ, "EXEC_DATA": str(data_file), "EXEC_SCRIPTS": str(SCRIPTS)}
    result = subprocess.run(
        [shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        cwd=str(ROOT),
        check=False,
        timeout=900,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout.strip().splitlines()[-1])


def make_arena(base: Path) -> dict:
    base = base.resolve()
    layout = {
        "base": base,
        "scratch": base / "scratch",
        "log_root": base / "logs",
        "origin": base / "origin",
        "quarantine": base / "quarantine",
        "keep": base / "keep",
    }
    for name in ("scratch", "log_root", "origin", "quarantine", "keep"):
        layout[name].mkdir()
    layout["config_file"] = layout["scratch"] / "maintenance.json"
    layout["config_allow"] = layout["scratch"] / "maintenance-allow.json"
    layout["catalog_file"] = layout["scratch"] / "catalog.json"
    layout["config_file"].write_text(json.dumps({"require_execution_log": True}), encoding="utf-8")
    layout["config_allow"].write_text(
        json.dumps({"require_execution_log": True, "registry_delete_allow": ["HKCU\\Software\\ConfigVendor\\*"]}),
        encoding="utf-8",
    )
    layout["catalog_file"].write_text(json.dumps({"schemaVersion": 1, "entries": []}), encoding="utf-8")
    layout["present_exe"] = layout["keep"] / "present-app.exe"
    layout["present_exe"].write_bytes(b"canary-executable")
    layout["missing_exe"] = layout["keep"] / "gone" / "missing-app.exe"
    return layout


def data_for(arena: dict, **extra) -> dict:
    data = {
        "scratch": str(arena["scratch"]),
        "log_root": str(arena["log_root"]),
        "origin": str(arena["origin"]),
        "quarantine": str(arena["quarantine"]),
        "config_file": str(arena["config_file"]),
        "config_allow": str(arena["config_allow"]),
        "catalog_file": str(arena["catalog_file"]),
        "present_exe": str(arena["present_exe"]),
        "missing_exe": str(arena["missing_exe"]),
        "registry_keys": REGISTRY_KEYS,
    }
    data.update(extra)
    return data


@pytest.fixture(scope="module", params=SHELLS)
def matrix(request, tmp_path_factory):
    arena = make_arena(tmp_path_factory.mktemp("exec-matrix"))
    out = run_ps(request.param, arena["scratch"], MATRIX_BODY, data_for(arena))
    assert arena["present_exe"].read_bytes() == b"canary-executable"
    return out


def case(matrix: dict, kind: str, name: str) -> dict:
    return matrix[f"{kind}|{name}"]


def phases(view: dict) -> list[tuple[str, str]]:
    return [(entry["phase"], entry["status"]) for entry in view["log"]]


HAPPY_CALLS = {
    "rmi": [
        f"docker image inspect --format {{{{.Id}}}} {IMG}",
        f"docker ps -a -q --filter ancestor={IMG}",
        f"docker rmi {IMG}",
        f"docker image inspect --format {{{{.Id}}}} {IMG}",
    ],
    "volume": [
        "docker volume inspect --format {{.Name}}|{{.CreatedAt}} vol-one",
        "docker ps -a -q --filter volume=vol-one",
        "docker volume rm vol-one",
        "docker volume inspect --format {{.Name}}|{{.CreatedAt}} vol-one",
    ],
    "prune": [
        "Get-CimInstance ClassName=Win32_Process ErrorAction=Stop Filter=Name = 'docker.exe'",
        "docker buildx du",
        "docker builder prune --filter until=1677660s --force",
        "docker buildx du",
    ],
    "task": [
        "Get-ScheduledTask ErrorAction=SilentlyContinue TaskName=Old-i1 TaskPath=\\MaintTest\\",
        "Export-ScheduledTask ErrorAction=Stop TaskName=Old-i1 TaskPath=\\MaintTest\\",
        "Unregister-ScheduledTask Confirm=False ErrorAction=Stop TaskName=Old-i1 TaskPath=\\MaintTest\\",
        "Get-ScheduledTask ErrorAction=SilentlyContinue TaskName=Old-i1 TaskPath=\\MaintTest\\",
    ],
}
LOG_ACTION = {
    "rmi": "docker-rm",
    "volume": "docker-rm",
    "prune": "docker-rm",
    "registry": "registry-remove",
    "task": "task-remove",
}


@pytest.mark.parametrize("kind", KINDS)
def test_an_approved_matching_item_runs_once_with_the_exact_argv_and_a_write_ahead_log(matrix, kind):
    view = case(matrix, kind, "ok")
    assert view["status"] == "removed", view
    assert view["reason"] in (None, "") or view["reason"].startswith("pruned")
    assert view["logged"] is True
    assert view["destructive"] == 1
    assert view["snapshot"] == ["attempt"]
    assert [(p, s) for p, s in phases(view)] == [("attempt", "unknown"), ("result", "ok")]
    assert {entry["action"] for entry in view["log"]} == {LOG_ACTION[kind]}
    assert {entry["item"] for entry in view["log"]} == {"i1"}
    if kind in HAPPY_CALLS:
        assert view["calls"] == HAPPY_CALLS[kind]
    joined = " ".join(view["calls"])
    assert "-f" not in joined.split()
    assert "&&" not in joined and ";" not in joined


def test_rmi_never_forces_and_uses_a_two_element_argv(matrix):
    view = case(matrix, "rmi", "ok")
    assert view["argc"] == [2]
    assert view["command"] == ["rmi", IMG]
    assert not any("-f" in call.split() or "--force" in call.split() for call in view["calls"])


def test_volume_rm_never_forces_and_uses_a_three_element_argv(matrix):
    view = case(matrix, "volume", "ok")
    assert view["argc"] == [3]
    assert view["command"] == ["volume", "rm", "vol-one"]
    assert not any("-f" in call.split() or "--force" in call.split() for call in view["calls"])


def test_builder_prune_is_age_filtered_by_the_approved_cutoff_and_logs_du_before_and_after(matrix):
    view = case(matrix, "prune", "ok")
    assert view["command"] == ["builder", "prune", "--filter", "until=1677660s", "--force"]
    assert view["argc"] == [5]
    assert not any("--all" in call or "system prune" in call for call in view["calls"])
    attempt, result = view["log"]
    assert attempt["reason"] == (
        "attempt; cutoff=2026-10-01T00:00:00Z; until=1677660s; du-before total=3.4GB reclaimable=1.2GB"
    )
    assert result["reason"] == "pruned; du-after total=2.2GB reclaimable=0B"


def test_registry_export_exists_and_matches_the_approved_hash_before_the_delete(matrix):
    view = case(matrix, "registry", "ok")
    assert view["calls"][0].startswith("reg export HKCU\\Software\\TestVendor-i1 ")
    assert view["calls"][0].endswith(" /y")
    assert view["calls"][1] == "reg delete HKCU\\Software\\TestVendor-i1 /f"
    assert view["calls"][2] == "reg query HKCU\\Software\\TestVendor-i1"
    assert view["argc"] == [3]
    assert view["delete_seen"]["exists"] is True
    assert view["delete_seen"]["sha"] == EXPORT_SHA
    assert view["backup"].endswith(".reg")
    assert view["backup_text"].startswith("Windows Registry Editor Version 5.00")
    assert [entry["backup"] for entry in view["log"]] == [view["backup"], view["backup"]]


def test_task_is_exported_before_it_is_unregistered(matrix):
    view = case(matrix, "task", "ok")
    assert view["backup"].endswith(".xml")
    assert view["backup_text"].startswith("<?xml")
    assert [entry["backup"] for entry in view["log"]] == [view["backup"], view["backup"]]
    export_index = view["calls"].index(HAPPY_CALLS["task"][1])
    assert export_index < view["calls"].index(HAPPY_CALLS["task"][2])


GATE_REFUSALS = [
    ("pending", "plan-has-pending", True),
    ("other-pending", "plan-has-pending", True),
    ("rejected", "item-undecided", True),
    ("hash-changed", "code-changed", True),
    ("config-changed", "config-changed", True),
    ("token-wrong", "plan-sha-mismatch", True),
    ("token-missing", "plan-sha-required", True),
    ("no-log", "log-required", False),
    ("bad-log", "log-invalid", False),
    ("bad-lot", "invalid-lot", False),
    ("item-missing", "item-not-in-plan", True),
    ("wrong-action", "plan-item-wrong-action", True),
    ("stage5-no-frozen", "frozen-list-missing", True),
    ("stage5-rejected", "plan-has-pending", True),
    ("frozen-changed", "frozen-list-changed", True),
]


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(("name", "reason", "logged"), GATE_REFUSALS)
def test_a_gate_refusal_never_calls_the_runner(matrix, kind, name, reason, logged):
    view = case(matrix, kind, name)
    assert view["status"] == "refused", view
    assert view["reason"] == reason
    assert view["calls"] == []
    assert view["destructive"] == 0
    assert view["logged"] is logged
    if logged:
        assert [(p, s) for p, s in phases(view)] == [("", "refused")]
        assert view["log"][0]["reason"] == reason
    else:
        assert view["log"] == []


@pytest.mark.parametrize("kind", KINDS)
def test_stage5_runs_when_the_whole_plan_is_approved_and_the_frozen_list_matches(matrix, kind):
    view = case(matrix, kind, "stage5-ok")
    assert view["status"] == "removed", view
    assert view["destructive"] == 1


@pytest.mark.parametrize("kind", KINDS)
def test_a_failure_in_the_middle_stops_the_batch_without_running_the_next_item(matrix, kind):
    view = case(matrix, kind, "batch")
    assert view["first"] == "failed"
    assert view["second"] == "refused"
    assert view["second_reason"] == "batch-stopped"
    assert view["second_logged"] is True
    assert view["calls_after_second"] == view["calls_after_first"]
    assert [(p, s) for p, s in phases(view)] == [("attempt", "unknown"), ("result", "failed"), ("", "refused")]


@pytest.mark.parametrize("kind", KINDS)
def test_a_failed_command_is_a_failed_result_that_keeps_the_attempt_open_to_the_result(matrix, kind):
    view = case(matrix, kind, "fail")
    assert view["status"] == "failed"
    assert view["destructive"] == 1
    assert view["stopped"] is True
    assert phases(view) == [("attempt", "unknown"), ("result", "failed")]


@pytest.mark.parametrize("kind", ["rmi", "volume"])
def test_a_changed_engine_identity_refuses_before_the_removal(matrix, kind):
    view = case(matrix, kind, "diverge")
    assert view["status"] == "refused"
    assert view["reason"] == "identity-changed"
    assert view["destructive"] == 0


@pytest.mark.parametrize(("kind", "reason"), [("rmi", "image-in-use"), ("volume", "volume-in-use")])
def test_a_container_using_the_target_blocks_the_removal_even_if_stopped(matrix, kind, reason):
    view = case(matrix, kind, "in-use")
    assert view["status"] == "refused"
    assert view["reason"] == reason
    assert view["destructive"] == 0
    assert any(call.startswith("docker ps -a -q --filter ") for call in view["calls"])


@pytest.mark.parametrize("kind", ["rmi", "volume"])
def test_an_unreadable_container_list_refuses_instead_of_guessing(matrix, kind):
    view = case(matrix, kind, "ps-fail")
    assert view["reason"] == "in-use-unknown"
    assert view["destructive"] == 0


@pytest.mark.parametrize(("kind", "reason"), [("rmi", "image-absent"), ("volume", "volume-absent")])
def test_an_absent_target_is_refused_not_removed(matrix, kind, reason):
    view = case(matrix, kind, "absent")
    assert view["status"] == "refused"
    assert view["reason"] == reason
    assert view["destructive"] == 0


def test_rmi_reports_a_failure_when_the_image_is_still_there_after_a_zero_exit(matrix):
    view = case(matrix, "rmi", "verify-present")
    assert view["status"] == "failed"
    assert view["reason"] == "image-still-present"


def test_volume_identity_must_be_pinned_with_its_creation_time(matrix):
    view = case(matrix, "volume", "unpinned")
    assert view["status"] == "refused"
    assert view["reason"] == "identity-not-pinned"
    assert view["calls"] == []


def test_builder_prune_refuses_a_running_build_or_an_unknown_process_state(matrix):
    build = case(matrix, "prune", "build")
    assert build["reason"] == "build-in-progress"
    assert build["destructive"] == 0
    unknown = case(matrix, "prune", "processes-fail")
    assert unknown["reason"] == "build-state-unknown"
    assert unknown["destructive"] == 0


def test_builder_prune_refuses_a_cutoff_in_the_future(matrix):
    view = case(matrix, "prune", "future")
    assert view["reason"] == "cutoff-in-future"
    assert view["calls"] == []


@pytest.mark.parametrize(
    ("name", "reason", "destructive_blocked"),
    [
        ("diverge", "identity-changed", True),
        ("absent", "key-absent", True),
        ("export-fail", "export-failed", True),
        ("export-empty", "export-empty", True),
        ("export-missing", "export-missing", True),
        ("path-mismatch", "path-differs-from-identity", True),
    ],
)
def test_registry_refuses_when_the_export_is_not_a_proof_of_the_approved_key(matrix, name, reason, destructive_blocked):
    view = case(matrix, "registry", name)
    assert view["status"] == "refused"
    assert view["reason"] == reason
    assert view["destructive"] == 0
    assert not any(call.startswith("reg delete") for call in view["calls"])
    assert phases(view) == [("", "refused")]


def test_registry_changed_after_approval_keeps_its_export_as_evidence(matrix):
    view = case(matrix, "registry", "diverge")
    assert view["backup"].endswith(".reg")
    assert "changed" in view["backup_text"]


def test_registry_reports_a_key_that_is_still_present_after_the_delete(matrix):
    view = case(matrix, "registry", "verify-present")
    assert view["status"] == "failed"
    assert view["reason"] == "key-still-present"


@pytest.mark.parametrize(("position", "expected"), list(enumerate(REGISTRY_EXPECTED, start=1)))
def test_registry_key_allowlist_and_hard_denials(matrix, position, expected):
    view = case(matrix, "registry", f"key-{position}")
    if expected is None:
        assert view["status"] == "removed", (REGISTRY_KEYS[position - 1], view)
        return
    assert view["status"] == "refused", (REGISTRY_KEYS[position - 1], view)
    assert view["reason"] == expected, REGISTRY_KEYS[position - 1]
    assert view["calls"] == []


def test_registry_allowlist_overrides_never_open_system_keys(matrix):
    assert case(matrix, "registry", "hklm-default")["reason"] == "registry-key-not-allowed"
    assert case(matrix, "registry", "hklm-allowed")["status"] == "removed"
    system = case(matrix, "registry", "system-allowed")
    assert system["reason"] == "registry-key-denied"
    assert system["calls"] == []
    assert case(matrix, "registry", "empty-allow")["reason"] == "registry-key-not-allowed"


def test_registry_allowlist_can_come_from_the_configuration(matrix):
    assert case(matrix, "registry", "config-allowed")["status"] == "removed"
    default_key = case(matrix, "registry", "config-default-key")
    assert default_key["reason"] == "registry-key-not-allowed"
    assert default_key["calls"] == []


@pytest.mark.parametrize(
    ("name", "reason"),
    [
        ("diverge", "identity-changed"),
        ("exe-exists", "task-executable-exists"),
        ("exe-relative", "task-executable-unresolved"),
        ("exe-env", "task-executable-unresolved"),
        ("absent", "task-absent"),
        ("ambiguous", "task-ambiguous"),
        ("no-actions", "task-action-unverifiable"),
        ("export-fail", "export-failed"),
        ("system-path", "task-path-system"),
        ("wildcard-path", "task-path-invalid"),
    ],
)
def test_task_delete_refuses_unless_the_executable_is_missing_and_the_xml_matches(matrix, name, reason):
    view = case(matrix, "task", name)
    assert view["status"] == "refused", view
    assert view["reason"] == reason
    assert view["destructive"] == 0
    assert not any(call.startswith("Unregister-ScheduledTask") for call in view["calls"])


def test_task_delete_removes_a_task_in_the_root_folder(matrix):
    view = case(matrix, "task", "root-task")
    assert view["status"] == "removed", view
    assert view["calls"][2] == "Unregister-ScheduledTask Confirm=False ErrorAction=Stop TaskName=RootTask TaskPath=\\"


def test_task_delete_reports_a_task_that_is_still_registered(matrix):
    view = case(matrix, "task", "verify-present")
    assert view["status"] == "failed"
    assert view["reason"] == "task-still-present"


def test_a_system_task_is_refused_before_any_query(matrix):
    assert case(matrix, "task", "system-path")["calls"] == []
    assert case(matrix, "task", "wildcard-path")["calls"] == []


def test_the_runner_contract_is_normalized_and_failures_become_results(matrix):
    assert matrix["contract|thrown"]["ExitCode"] is None
    assert matrix["contract|thrown"]["Error"] == "boom"
    assert matrix["contract|null"]["ExitCode"] is None
    assert matrix["contract|null"]["Error"] == "runner-returned-no-result"
    assert matrix["contract|hashtable"]["ExitCode"] == 0
    assert matrix["contract|hashtable"]["Output"] == ["one", "two"]
    assert matrix["contract|noise"]["ExitCode"] == 3
    assert matrix["contract|noise"]["Output"] == ["single"]
    assert matrix["contract|default-missing"]["ExitCode"] == 1
    assert matrix["contract|default-missing"]["Error"]


@pytest.mark.parametrize("shell", SHELLS)
def test_a_real_registry_key_is_exported_hash_checked_then_deleted(shell, tmp_path):
    arena = make_arena(tmp_path)
    out = run_ps(shell, arena["scratch"], REAL_REGISTRY_BODY, data_for(arena))
    assert out["cleanup"] == {"first": False, "second": False}
    assert out["changed"]["status"] == "refused"
    assert out["changed"]["reason"] == "identity-changed"
    assert out["changed"]["still_there"] is True
    assert out["changed"]["export_exists"] is True
    assert out["before"] is True
    assert out["removed"]["status"] == "removed", out
    assert out["removed"]["logged"] is True
    assert out["removed"]["export_exists"] is True
    assert out["removed"]["gone"] is True
    assert "MaintenanceSkillTest-" in out["export_text"]
    assert [(entry["phase"], entry["status"]) for entry in out["log"]][-2:] == [
        ("attempt", "unknown"),
        ("result", "ok"),
    ]


@pytest.mark.parametrize("shell", SHELLS)
def test_remove_quarantine_needs_the_plan_the_token_and_the_log(shell, tmp_path):
    arena = make_arena(tmp_path)
    out = run_ps(shell, arena["scratch"], QUARANTINE_BODY, data_for(arena))
    assert out["moved"] == "quarantined"
    assert out["no_plan"]["reason"] == "plan-required"
    assert out["no_token"]["reason"] == "plan-sha-required"
    assert out["wrong_token"]["reason"] == "plan-sha-mismatch"
    assert out["no_log"]["reason"] == "log-required"
    assert out["no_log"]["logged"] is None or out["no_log"]["logged"] is False
    assert out["bad_lot"]["reason"] == "invalid-lot"
    assert out["other_plan"]["reason"] == "plan-not-receipt-plan"
    assert out["early"]["reason"] == "retention-not-elapsed"
    assert out["no_validation"]["reason"] == "validation-pending"
    assert out["stopped"]["reason"] == "batch-stopped"
    assert out["payload_before"] is True
    assert out["removed"]["status"] == "removed"
    assert out["removed"]["logged"] is True
    assert out["payload_after"] is False
    deletes = [(e["phase"], e["status"]) for e in out["log"] if e["action"] == "delete"]
    assert deletes[-2:] == [("attempt", "unknown"), ("result", "ok")]
    assert [e["status"] for e in out["stopped_log"]][-1] == "refused"
