# ruff: noqa: E501
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import uuid
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"

HAS_PWSH = shutil.which("pwsh") is not None
HAS_WINDOWS_POWERSHELL = shutil.which("powershell") is not None
WINDOWS = sys.platform == "win32"

SYSNATIVE_POWERSHELL = (
    Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Sysnative" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
)


def resolve_shell(shell: str) -> str:
    if shell == "powershell" and SYSNATIVE_POWERSHELL.exists():
        return str(SYSNATIVE_POWERSHELL)
    return shell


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

needs_windows = pytest.mark.skipif(not (HAS_PWSH and WINDOWS), reason="needs pwsh on Windows")

PRELUDE = """$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$data = Get-Content -Raw -LiteralPath $env:REMED_DATA -Encoding UTF8 | ConvertFrom-Json
. (Join-Path $env:REMED_SCRIPTS 'cleanup_helpers.ps1')
$script:MaintenanceConfigPath = $data.config_file
$script:UninstallProvider = { @() }
$script:ServiceProvider = { @() }
$script:ProcessProvider = { @() }
$script:InUseProvider = { [pscustomobject]@{ Complete = $true; Reason = $null; Lockers = @() } }
$fixedTime = [datetime]::SpecifyKind([datetime]'2026-10-20T10:00:00', [System.DateTimeKind]::Utc)
function Write-Result {
    param($Value)
    ConvertTo-Json -InputObject $Value -Depth 8 -Compress
}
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
function New-TestPlan {
    param($Items, [hashtable]$Extra = @{}, [string]$Name = 'plan')
    $hashes = Get-CurrentProvenanceHashes -ConfigPath $data.config_file -CatalogPath $data.catalog_file
    $call = @{
        Path          = (Join-Path $data.scratch ($Name + '.json'))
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
function Set-PlanItemFields {
    param([string]$Path, [string]$Id, [hashtable]$Fields)
    $plan = Get-Content -Raw -LiteralPath $Path | ConvertFrom-Json
    $item = @($plan.items) | Where-Object { $_.id -eq $Id } | Select-Object -First 1
    foreach ($key in $Fields.Keys) { $item.$key = $Fields[$key] }
    $plan.plan_sha256 = Get-PlanHash -Plan $plan
    [System.IO.File]::WriteAllText($Path, ($plan | ConvertTo-Json -Depth 8), (New-Object System.Text.UTF8Encoding($false)))
}
function Get-Outcome($Result) {
    [ordered]@{ status = $Result.Status; reason = $Result.Reason }
}
"""


def run_ps(shell: str, workdir: Path, body: str, data: dict, env_extra: dict | None = None) -> Any:
    workdir.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex
    data_file = workdir / f"data_{token}.json"
    data_file.write_text(json.dumps(data), encoding="utf-8")
    script = workdir / f"run_{token}.ps1"
    script.write_text("﻿" + PRELUDE + body, encoding="utf-8")
    env = {**os.environ, "REMED_DATA": str(data_file), "REMED_SCRIPTS": str(SCRIPTS)}
    env.update(env_extra or {})
    result = subprocess.run(
        [resolve_shell(shell), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script)],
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


def make_junction(link: Path, target: Path) -> None:
    created = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, text=True, check=False
    )
    if created.returncode != 0:
        pytest.skip("cannot create a junction here")


def age_tree(path: Path, days: int) -> None:
    stamp = time.time() - days * 86400
    for dirpath, _dirnames, filenames in os.walk(path, topdown=False):
        for name in filenames:
            os.utime(os.path.join(dirpath, name), (stamp, stamp))
        os.utime(dirpath, (stamp, stamp))


def snapshot_times(path: Path) -> dict[str, int]:
    found = {str(path): path.stat().st_mtime_ns}
    for dirpath, dirnames, filenames in os.walk(path):
        for name in dirnames + filenames:
            full = os.path.join(dirpath, name)
            found[full] = os.stat(full).st_mtime_ns
    return found


def restore_times(times: dict[str, int]) -> None:
    for full, stamp in sorted(times.items(), key=lambda pair: -len(pair[0])):
        if os.path.exists(full):
            os.utime(full, ns=(stamp, stamp))


def catalog_entry(entry_id: str, pattern: str, **overrides) -> dict:
    entry = {
        "id": entry_id,
        "pattern": pattern,
        "type": "cache",
        "minAgeDays": 30,
        "exempt": True,
        "regenCost": "low",
        "ownerCheck": "process",
        "neverTouch": False,
        "lastVerified": date.today().isoformat(),
        "status": "verified",
        "notes": "test entry",
    }
    entry.update(overrides)
    return entry


@pytest.fixture
def arena(tmp_path):
    base = tmp_path.resolve()
    layout = {
        "base": base,
        "work": base / "work",
        "outside": base / "outside",
        "canary_dir": base / "canary",
        "scratch": base / "scratch",
        "logroot": base / "logroot",
        "config_file": base / "scratch" / "maintenance.json",
        "catalog_file": base / "scratch" / "catalog.json",
    }
    for key in ("work", "outside", "canary_dir", "scratch", "logroot"):
        layout[key].mkdir()
    canary = layout["canary_dir"] / "canary.txt"
    canary.write_bytes(b"canary-content-must-never-change")
    before = (canary.read_bytes(), canary.stat().st_mtime_ns)
    layout["canary"] = canary
    write_config(layout)
    write_catalog(layout, [])
    yield layout
    assert (canary.read_bytes(), canary.stat().st_mtime_ns) == before


def write_config(arena: dict, **overrides) -> None:
    config = {
        "require_execution_log": False,
        "in_use_guard": False,
        "catalog_path": str(arena["catalog_file"]),
    }
    config.update(overrides)
    arena["config_file"].write_text(json.dumps(config), encoding="utf-8")


def write_catalog(arena: dict, entries: list[dict]) -> None:
    arena["catalog_file"].write_text(json.dumps({"schemaVersion": 1, "entries": entries}), encoding="utf-8")


def arena_data(arena: dict, **extra) -> dict:
    data = {key: str(value) for key, value in arena.items()}
    data.update({key: str(value) if isinstance(value, Path) else value for key, value in extra.items()})
    return data


def run(arena: dict, body: str, shell: str = "pwsh", **extra) -> Any:
    env = {"SKILLS_REPOS_ROOT": str(arena["base"])}
    return run_ps(shell, arena["scratch"], body, arena_data(arena, **extra), env)


@pytest.fixture(params=SHELLS)
def shell(request):
    return request.param


def make_cache(arena: dict, relative: str = "work/a/cache", days: int = 90, files: int = 2) -> Path:
    target = arena["base"] / relative
    target.mkdir(parents=True)
    for index in range(files):
        (target / f"f{index}.bin").write_bytes(b"x" * 32)
    age_tree(target, days)
    return target


@needs_windows
def test_exempt_without_catalog_arguments_never_deletes(arena):
    target = make_cache(arena)
    body = """
$r = [ordered]@{}
$r.bare = Get-Outcome (Invoke-SafeDelete -Path $data.target -Exempt)
$r.id_only = Get-Outcome (Invoke-SafeDelete -Path $data.target -Exempt -CatalogId 'c-missing')
$r.path_only = Get-Outcome (Invoke-SafeDelete -Path $data.target -Exempt -CatalogPath $data.catalog_file)
$r.no_authority = Get-Outcome (Invoke-SafeDelete -Path $data.target)
Write-Result $r
"""
    write_catalog(arena, [catalog_entry("c-ok", "%REPOS_ROOT%\\work\\**\\cache")])
    out = run(arena, body, target=target)
    assert out["bare"] == {"status": "REFUSED", "reason": "exempt-not-in-catalog"}
    assert out["id_only"] == {"status": "REFUSED", "reason": "exempt-not-in-catalog"}
    assert out["path_only"] == {"status": "REFUSED", "reason": "exempt-not-in-catalog"}
    assert out["no_authority"]["status"] == "NO-PLAN"
    assert (target / "f0.bin").exists()


@needs_windows
def test_exempt_requires_a_valid_current_catalog_entry_that_matches_and_is_old_enough(arena):
    entries = [
        catalog_entry("c-ok", "%REPOS_ROOT%\\work\\**\\cache"),
        catalog_entry("c-not-exempt", "%REPOS_ROOT%\\work\\**\\cache", exempt=False),
        catalog_entry("c-never", "%REPOS_ROOT%\\other\\**\\cache", neverTouch=True),
        catalog_entry("c-draft", "%REPOS_ROOT%\\work\\**\\cache", status="draft"),
        catalog_entry(
            "c-stale", "%REPOS_ROOT%\\work\\**\\cache", lastVerified=(date.today() - timedelta(days=200)).isoformat()
        ),
        catalog_entry("c-young", "%REPOS_ROOT%\\work\\**\\cache", minAgeDays=365),
        catalog_entry("c-elsewhere", "%REPOS_ROOT%\\elsewhere\\**\\cache"),
        catalog_entry("c-case", "%REPOS_ROOT%\\WORK\\**\\CACHE"),
    ]
    write_catalog(arena, entries)
    target = make_cache(arena)
    body = """
$r = [ordered]@{}
$cases = [ordered]@{
    missing = 'c-missing'; not_exempt = 'c-not-exempt'; never = 'c-never'; draft = 'c-draft'
    stale = 'c-stale'; young = 'c-young'; elsewhere = 'c-elsewhere'
}
foreach ($name in $cases.Keys) {
    $r[$name] = Get-Outcome (Invoke-SafeDelete -Path $data.target -Exempt -CatalogId $cases[$name] -CatalogPath $data.catalog_file)
}
$r.survived = Test-Path -LiteralPath $data.target
Write-Result $r
"""
    out = run(arena, body, target=target)
    assert out["missing"]["reason"] == "exempt-not-in-catalog"
    assert out["not_exempt"]["reason"] == "exempt-entry-invalid"
    assert out["never"]["reason"] == "exempt-entry-invalid"
    assert out["draft"]["reason"] == "exempt-entry-invalid"
    assert out["stale"]["reason"] == "exempt-stale"
    assert out["young"]["reason"] == "exempt-age"
    assert out["elsewhere"]["reason"] == "exempt-not-in-catalog"
    assert all(
        out[name]["status"] == "REFUSED"
        for name in ("missing", "not_exempt", "never", "draft", "stale", "young", "elsewhere")
    )
    assert out["survived"] is True
    assert (target / "f1.bin").exists()


def test_exempt_removes_an_old_matching_tree_and_is_case_insensitive(arena, shell):
    write_catalog(
        arena,
        [
            catalog_entry("c-ok", "%REPOS_ROOT%\\work\\**\\cache"),
            catalog_entry("c-case", "%REPOS_ROOT%\\WORK\\**\\CACHE"),
        ],
    )
    first = make_cache(arena, "work/a/cache")
    second = make_cache(arena, "work/cache")
    body = """
$r = [ordered]@{}
$r.first = Get-Outcome (Invoke-SafeDelete -Path $data.first -Exempt -CatalogId 'c-ok' -CatalogPath $data.catalog_file)
$r.second = Get-Outcome (Invoke-SafeDelete -Path $data.second -Exempt -CatalogId 'c-case' -CatalogPath $data.catalog_file)
Write-Result $r
"""
    out = run(arena, body, shell=shell, first=first, second=second)
    assert out["first"]["status"] == "removed"
    assert out["second"]["status"] == "removed"
    assert not first.exists()
    assert not second.exists()
    assert (arena["work"] / "a").exists()


@needs_windows
def test_exempt_age_uses_the_newest_write_anywhere_in_the_tree(arena):
    write_catalog(arena, [catalog_entry("c-ok", "%REPOS_ROOT%\\work\\**\\cache")])
    target = make_cache(arena)
    nested = target / "deep" / "deeper"
    nested.mkdir(parents=True)
    fresh = nested / "recent.bin"
    fresh.write_bytes(b"new")
    old_stamp = time.time() - 90 * 86400
    os.utime(nested, (old_stamp, old_stamp))
    os.utime(target / "deep", (old_stamp, old_stamp))
    os.utime(target, (old_stamp, old_stamp))
    body = """
$r = Get-Outcome (Invoke-SafeDelete -Path $data.target -Exempt -CatalogId 'c-ok' -CatalogPath $data.catalog_file)
Write-Result $r
"""
    out = run(arena, body, target=target)
    assert out == {"status": "REFUSED", "reason": "exempt-age"}
    assert fresh.exists()


@needs_windows
def test_exempt_still_refuses_secret_named_links_unverifiable_and_denied_paths(arena):
    write_catalog(arena, [catalog_entry("c-ok", "%REPOS_ROOT%\\work\\**\\cache")])
    secret = make_cache(arena, "work/s/cache")
    (secret / "credentials.txt").write_text("never", encoding="utf-8")
    age_tree(secret, 90)
    linked = make_cache(arena, "work/l/cache")
    make_junction(linked / "j", arena["outside"])
    (arena["outside"] / "sentinel.txt").write_text("keep", encoding="utf-8")
    locked = make_cache(arena, "work/u/cache")
    (locked / "locked").mkdir()
    (locked / "locked" / "f.bin").write_bytes(b"x")
    age_tree(locked, 90)
    denied = arena["work"] / "x" / ".ssh"
    denied.mkdir(parents=True)
    (denied / "id_rsa").write_text("never", encoding="utf-8")
    body = """
$r = [ordered]@{}
$call = @{ Exempt = $true; CatalogId = 'c-ok'; CatalogPath = $data.catalog_file }
$r.secret = Get-Outcome (Invoke-SafeDelete -Path $data.secret @call)
$r.linked = Get-Outcome (Invoke-SafeDelete -Path $data.linked @call)
$script:TreeEntryProvider = { param($p) if ($p -like '*\\locked') { throw 'denied' }; (New-Object System.IO.DirectoryInfo -ArgumentList $p).GetFileSystemInfos() }
$r.locked = Get-Outcome (Invoke-SafeDelete -Path $data.locked @call)
$r.denied = Get-Outcome (Invoke-SafeDelete -Path $data.denied @call)
Write-Result $r
"""
    try:
        out = run(arena, body, secret=secret, linked=linked, locked=locked, denied=denied)
    finally:
        if (linked / "j").exists():
            os.rmdir(linked / "j")
    assert out["secret"] == {"status": "REFUSED", "reason": "secret-named-descendants"}
    assert out["linked"] == {"status": "REFUSED", "reason": "links-not-unlinked"}
    assert out["locked"] == {"status": "REFUSED", "reason": "unverifiable-descendants"}
    assert out["denied"] == {"status": "PROTECTED", "reason": "secret-shape"}
    assert (secret / "credentials.txt").exists()
    assert (arena["outside"] / "sentinel.txt").exists()
    assert (locked / "locked" / "f.bin").exists()
    assert (denied / "id_rsa").exists()


@needs_windows
def test_plan_route_enforces_the_v2_plan_checks_with_current_provenance(arena):
    first = make_cache(arena, "work/a/cache", 5)
    second = make_cache(arena, "work/b/cache", 5)
    third = make_cache(arena, "work/c/cache", 5)
    body = """
$items = @(
    @{ id = 'a'; path = $data.first; action = 'delete'; recovery = 'regenerable' },
    @{ id = 'c'; path = $data.third; action = 'delete'; recovery = 'regenerable' }
)
$plan = New-TestPlan -Items $items -Name 'main'
$pending = New-TestPlan -Items @(
    @{ id = 'a'; path = $data.first; action = 'delete'; recovery = 'regenerable' },
    @{ id = 'b'; path = $data.second; action = 'delete'; recovery = 'regenerable'; decision = 'pending' }
) -Name 'pending'
$stale = New-TestPlan -Items @(@{ id = 'c'; path = $data.third; action = 'delete'; recovery = 'regenerable' }) -Extra @{ CodeSha256 = ('a' * 64) } -Name 'stale'
$r = [ordered]@{}
$r.no_item = Get-Outcome (Invoke-SafeDelete -Path $data.first -Plan $plan)
$r.unknown_item = Get-Outcome (Invoke-SafeDelete -Path $data.first -Plan $plan -ItemId 'zzz')
$r.undecided = Get-Outcome (Invoke-SafeDelete -Path $data.second -Plan $pending -ItemId 'b')
$r.approved_sibling = Get-Outcome (Invoke-SafeDelete -Path $data.first -Plan $pending -ItemId 'a')
$r.wrong_path = Get-Outcome (Invoke-SafeDelete -Path $data.second -Plan $plan -ItemId 'a')
$r.conflict = Get-Outcome (Invoke-SafeDelete -Path $data.first -Plan $plan -ItemId 'a' -Exempt)
$r.code_changed = Get-Outcome (Invoke-SafeDelete -Path $data.third -Plan $stale -ItemId 'c')
$r.good = Get-Outcome (Invoke-SafeDelete -Path $data.first -Plan $plan -ItemId 'a')
$r.good_by_file = Get-Outcome (Invoke-SafeDelete -Path $data.third -Plan (Join-Path $data.scratch 'main.json') -ItemId 'c')
Write-Result $r
"""
    out = run(arena, body, first=first, second=second, third=third)
    assert out["no_item"] == {"status": "REFUSED", "reason": "item-id-required"}
    assert out["unknown_item"] == {"status": "REFUSED", "reason": "item-not-in-plan"}
    assert out["undecided"] == {"status": "REFUSED", "reason": "plan-has-pending"}
    assert out["approved_sibling"] == {"status": "REFUSED", "reason": "plan-has-pending"}
    assert out["wrong_path"] == {"status": "REFUSED", "reason": "path-differs-from-plan"}
    assert out["conflict"] == {"status": "REFUSED", "reason": "plan-and-exempt-conflict"}
    assert out["code_changed"] == {"status": "REFUSED", "reason": "code-changed"}
    assert out["good"]["status"] == "removed"
    assert out["good_by_file"]["status"] == "removed"
    assert not first.exists()
    assert not third.exists()
    assert second.exists()


@needs_windows
def test_plan_route_refuses_a_tampered_plan_file(arena):
    target = make_cache(arena, "work/a/cache", 5)
    body = """
$plan = New-TestPlan -Items @(@{ id = 'a'; path = $data.target; action = 'delete'; recovery = 'regenerable' })
$file = Join-Path $data.scratch 'plan.json'
$text = (Get-Content -Raw -LiteralPath $file).Replace('regenerable', 'recoverable')
[System.IO.File]::WriteAllText($file, $text, (New-Object System.Text.UTF8Encoding($false)))
Write-Result (Get-Outcome (Invoke-SafeDelete -Path $data.target -Plan $file -ItemId 'a'))
"""
    out = run(arena, body, target=target)
    assert out == {"status": "REFUSED", "reason": "plan-hash-mismatch"}
    assert (target / "f0.bin").exists()


def test_directory_deletion_unlinks_junctions_without_following_them(arena, shell):
    victim = arena["work"] / "a"
    victim.mkdir()
    (victim / "own.txt").write_text("own", encoding="utf-8")
    (victim / "sub").mkdir()
    (victim / "sub" / "deep.txt").write_text("deep", encoding="utf-8")
    sentinel_dir = arena["outside"] / "b"
    sentinel_dir.mkdir()
    (sentinel_dir / "sentinel.txt").write_text("keep", encoding="utf-8")
    other = arena["outside"] / "c"
    other.mkdir()
    (other / "sentinel.txt").write_text("keep", encoding="utf-8")
    make_junction(victim / "j", sentinel_dir)
    make_junction(victim / "sub" / "k", other)
    body = """
$r = [ordered]@{}
try { New-TestPlan -Items @(@{ id = 'a'; path = $data.victim; action = 'delete'; recovery = 'regenerable' }) -Name 'norule' | Out-Null; $r.norule = 'created' }
catch { $r.norule = $_.Exception.Message }
$plan = New-TestPlan -Items @(@{ id = 'a'; path = $data.victim; action = 'delete'; recovery = 'regenerable'; rule = 'links-unlinked' }) -Name 'rule'
$r.links = $plan.items[0].links_inside
$r.result = Get-Outcome (Invoke-SafeDelete -Path $data.victim -Plan $plan -ItemId 'a')
Write-Result $r
"""
    out = run(arena, body, shell=shell, victim=victim)
    assert "links-not-unlinked" in out["norule"]
    assert out["links"] == 2
    assert out["result"]["status"] == "removed"
    assert not victim.exists()
    assert (sentinel_dir / "sentinel.txt").read_text(encoding="utf-8") == "keep"
    assert (other / "sentinel.txt").read_text(encoding="utf-8") == "keep"


@needs_windows
def test_a_secret_named_descendant_blocks_the_whole_deletion_even_with_a_plan(arena):
    victim = arena["work"] / "s"
    victim.mkdir()
    (victim / "data.bin").write_bytes(b"x" * 16)
    (victim / "credentials.txt").write_text("never", encoding="utf-8")
    body = """
try { New-TestPlan -Items @(@{ id = 'a'; path = $data.victim; action = 'delete'; recovery = 'regenerable'; rule = 'secrets-accepted' }) | Out-Null; $built = 'created' }
catch { $built = $_.Exception.Message }
Write-Result @{ built = $built }
"""
    out = run(arena, body, victim=victim)
    assert out["built"].startswith("secret-named-descendants:")
    assert (victim / "credentials.txt").exists()
    assert (victim / "data.bin").exists()


@needs_windows
def test_protected_descendants_block_the_whole_deletion(arena):
    victim = arena["work"] / "p"
    (victim / "keep").mkdir(parents=True)
    (victim / "keep" / "data.bin").write_bytes(b"x" * 16)
    (victim / "other.bin").write_bytes(b"y" * 16)
    age_tree(victim, 10)
    plan_body = """
$plan = New-TestPlan -Items @(@{ id = 'a'; path = $data.victim; action = 'delete'; recovery = 'regenerable' }) -Name 'loose'
Write-Result @{ created = $true }
"""
    run(arena, plan_body, victim=victim)
    times = snapshot_times(victim)
    unsafe = "\\\\?\\" + str(victim / "keep" / "bad.")
    with open(unsafe, "wb") as handle:
        handle.write(b"")
    restore_times(times)
    stamp = times[str(victim / "keep" / "data.bin")]
    os.utime(unsafe, ns=(stamp, stamp))
    body = """
$loose = Join-Path $data.scratch 'loose.json'
$r = [ordered]@{}
$r.drift = Get-Outcome (Invoke-SafeDelete -Path $data.victim -Plan $loose -ItemId 'a')
Set-PlanItemFields -Path $loose -Id 'a' -Fields @{ protected_count = 1 }
$r.forged = Get-Outcome (Invoke-SafeDelete -Path $data.victim -Plan $loose -ItemId 'a')
try { New-TestPlan -Items @(@{ id = 'a'; path = $data.victim; action = 'delete'; recovery = 'regenerable' }) -Name 'fresh' | Out-Null; $r.fresh = 'created' }
catch { $r.fresh = $_.Exception.Message }
Write-Result $r
"""
    out = run(arena, body, victim=victim)
    assert out["drift"] == {"status": "REFUSED", "reason": "descendants-changed"}
    assert out["forged"] == {"status": "REFUSED", "reason": "protected-descendants"}
    assert "protected-descendants" in out["fresh"]
    assert (victim / "keep" / "data.bin").exists()
    assert (victim / "other.bin").exists()
    assert os.path.exists(unsafe)


@needs_windows
def test_a_descendant_added_after_approval_is_caught_by_the_final_revalidation(arena):
    victim = arena["work"] / "d"
    (victim / "sub").mkdir(parents=True)
    (victim / "sub" / "a.bin").write_bytes(b"x" * 16)
    age_tree(victim, 10)
    plan_body = """
$plan = New-TestPlan -Items @(@{ id = 'a'; path = $data.victim; action = 'delete'; recovery = 'regenerable' })
Write-Result @{ file = (Join-Path $data.scratch 'plan.json') }
"""
    run(arena, plan_body, victim=victim)
    times = snapshot_times(victim)
    (victim / "sub" / "credentials.txt").write_bytes(b"")
    restore_times(times)
    file_stamp = times[str(victim / "sub" / "a.bin")]
    folder_stamp = times[str(victim / "sub")]
    os.utime(victim / "sub" / "credentials.txt", ns=(file_stamp, file_stamp))
    os.utime(victim / "sub", ns=(folder_stamp, folder_stamp))
    body = """
Write-Result (Get-Outcome (Invoke-SafeDelete -Path $data.victim -Plan (Join-Path $data.scratch 'plan.json') -ItemId 'a'))
"""
    out = run(arena, body, victim=victim)
    assert out == {"status": "REFUSED", "reason": "descendants-changed"}
    assert (victim / "sub" / "a.bin").exists()


@needs_windows
def test_a_target_that_changed_after_approval_is_refused_before_any_deletion(arena):
    victim = make_cache(arena, "work/a/cache", 5)
    body = """
$plan = New-TestPlan -Items @(@{ id = 'a'; path = $data.victim; action = 'delete'; recovery = 'regenerable' })
[System.IO.File]::WriteAllBytes((Join-Path $data.victim 'f0.bin'), [byte[]](1..200))
Write-Result (Get-Outcome (Invoke-SafeDelete -Path $data.victim -Plan $plan -ItemId 'a'))
"""
    out = run(arena, body, victim=victim)
    assert out["status"] == "REFUSED"
    assert out["reason"] in ("size-changed", "mtime-changed")
    assert (victim / "f0.bin").exists()


def test_a_new_session_loads_the_config_before_any_deletion_decision(arena, shell):
    protected = arena["work"] / "prot"
    protected.mkdir()
    (protected / "f.bin").write_bytes(b"x")
    write_config(arena, protected_paths=[str(protected)])
    write_catalog(arena, [catalog_entry("c-ok", "%REPOS_ROOT%\\work\\**")])
    age_tree(protected, 90)
    body = """
$before = $script:ConfigState
$r = [ordered]@{}
$r.state_before = $(if ($null -eq $before) { 'null' } else { [string]$before })
$r.protected = Get-Outcome (Invoke-SafeDelete -Path $data.protected -Exempt -CatalogId 'c-ok' -CatalogPath $data.catalog_file)
$r.state_after = [string]$script:ConfigState
$r.test_protected = Test-ProtectedPath $data.protected
Write-Result $r
"""
    out = run(arena, body, shell=shell, protected=protected)
    assert out["state_before"] == "null"
    assert out["protected"] == {"status": "PROTECTED", "reason": "protected-path"}
    assert out["state_after"] == "configured"
    assert out["test_protected"] is True
    assert (protected / "f.bin").exists()


@needs_windows
def test_an_unparsable_config_fails_closed_with_config_invalid(arena):
    victim = make_cache(arena)
    write_catalog(arena, [catalog_entry("c-ok", "%REPOS_ROOT%\\work\\**\\cache")])
    arena["config_file"].write_text("{ this is not json", encoding="utf-8")
    body = (
        NEW_LOG
        + """
$r = [ordered]@{}
$r.no_log = Get-Outcome (Invoke-SafeDelete -Path $data.victim -Exempt -CatalogId 'c-ok' -CatalogPath $data.catalog_file)
$r.victim = Get-Outcome (Invoke-SafeDelete -Path $data.victim -Exempt -CatalogId 'c-ok' -CatalogPath $data.catalog_file -ExecutionLog $log -Lot 'l1')
$r.state = [string]$script:ConfigState
$r.test_protected = Test-ProtectedPath (Join-Path $data.base 'anything')
$r.configured = Test-MaintenanceConfigured
Write-Result $r
"""
    )
    out = run(arena, body, victim=victim)
    assert out["no_log"] == {"status": "REFUSED", "reason": "log-required"}
    assert out["victim"] == {"status": "PROTECTED", "reason": "config-invalid"}
    assert out["state"] == "invalid"
    assert out["test_protected"] is True
    assert out["configured"] is False
    assert (victim / "f0.bin").exists()


@needs_windows
def test_execution_log_is_required_by_default_and_refusals_have_no_effect(arena):
    victim = make_cache(arena)
    write_catalog(arena, [catalog_entry("c-ok", "%REPOS_ROOT%\\work\\**\\cache")])
    write_config(arena, require_execution_log=True)
    body = """
$r = [ordered]@{}
$r.delete = Get-Outcome (Invoke-SafeDelete -Path $data.victim -Exempt -CatalogId 'c-ok' -CatalogPath $data.catalog_file)
$plan = New-TestPlan -Items @(@{ id = 'q'; path = $data.victim; action = 'move'; recovery = 'quarantine'; destination = $data.quarantine })
$move = Move-ToQuarantine -Path $plan.items[0].path -QuarantineRoot $data.quarantine -PlanItem $plan.items[0] -Plan $plan -IsSameVolume { param($a, $b) $false }
$r.move = Get-Outcome $move
$batch = @(Invoke-QuarantineBatch -Plan $plan -QuarantineRoot $data.quarantine -IsSameVolume { param($a, $b) $false })
$r.batch = @($batch | ForEach-Object { $_.Reason })
Write-Result $r
"""
    quarantine = arena["base"] / "quarantine"
    quarantine.mkdir()
    out = run(arena, body, victim=victim, quarantine=quarantine)
    assert out["delete"] == {"status": "REFUSED", "reason": "log-required"}
    assert out["move"] == {"status": "refused", "reason": "log-required"}
    assert out["batch"] == ["log-required"]
    assert (victim / "f0.bin").exists()
    assert not (quarantine / "items").exists()


@needs_windows
def test_execution_log_requirement_follows_the_config_switch(arena):
    victim = make_cache(arena)
    write_catalog(arena, [catalog_entry("c-ok", "%REPOS_ROOT%\\work\\**\\cache")])
    body = """
Write-Result (Get-Outcome (Invoke-SafeDelete -Path $data.victim -Exempt -CatalogId 'c-ok' -CatalogPath $data.catalog_file))
"""
    out = run(arena, body, victim=victim)
    assert out["status"] == "removed"


NEW_LOG = "$log = New-ExecutionLog -Root $data.logroot -RunId 'run1'\n"


def read_log(arena: dict) -> list[dict]:
    path = arena["logroot"] / "maintenance" / "run1" / "execution-log.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


@needs_windows
def test_a_durable_attempt_is_written_before_the_mutation_and_closed_by_the_result(arena):
    victim = make_cache(arena)
    other = make_cache(arena, "work/b/cache")
    write_catalog(arena, [catalog_entry("c-ok", "%REPOS_ROOT%\\work\\**\\cache")])
    write_config(arena, require_execution_log=True)
    body = (
        NEW_LOG
        + """
$call = @{ Exempt = $true; CatalogId = 'c-ok'; CatalogPath = $data.catalog_file; ExecutionLog = $log; Lot = 'l1' }
$first = Invoke-SafeDelete -Path $data.victim @call
$second = Invoke-SafeDelete -Path $data.other @call
$refused = Invoke-SafeDelete -Path (Join-Path $data.base 'work\\ghost\\cache') @call
$summary = Get-ExecutionLogSummary -Log $log
Write-Result @{ first = (Get-Outcome $first); second = (Get-Outcome $second); logged = @($first.Logged, $second.Logged); stop = (Test-BatchShouldStop -Log $log -Lot 'l1'); open = $summary.OpenAttempts; total = $summary.Total; absent = (Get-Outcome $refused) }
"""
    )
    out = run(arena, body, victim=victim, other=other)
    assert out["first"]["status"] == "removed"
    assert out["second"]["status"] == "removed"
    assert out["logged"] == [True, True]
    assert out["stop"] is False
    assert out["open"] == 0
    assert out["total"] == 3
    assert out["absent"]["status"] == "absent"
    entries = read_log(arena)
    assert [(e.get("phase"), e["status"]) for e in entries[:4]] == [
        ("attempt", "unknown"),
        ("result", "ok"),
        ("attempt", "unknown"),
        ("result", "ok"),
    ]
    assert entries[0]["attempt_id"] == entries[1]["attempt_id"]
    assert entries[2]["attempt_id"] == entries[3]["attempt_id"]
    assert entries[0]["attempt_id"] != entries[2]["attempt_id"]
    assert not victim.exists()
    assert not other.exists()


@needs_windows
def test_an_attempt_without_a_result_blocks_the_lot_until_it_is_reconciled(arena):
    victim = make_cache(arena)
    write_catalog(arena, [catalog_entry("c-ok", "%REPOS_ROOT%\\work\\**\\cache")])
    write_config(arena, require_execution_log=True)
    body = (
        NEW_LOG
        + """
$intent = New-ExecutionIntent -Log $log -Lot 'l1' -Action delete -Path $data.victim
Write-ExecutionIntent -Intent $intent
$call = @{ Exempt = $true; CatalogId = 'c-ok'; CatalogPath = $data.catalog_file; ExecutionLog = $log; Lot = 'l1' }
$r = [ordered]@{}
$r.stop_open = Test-BatchShouldStop -Log $log -Lot 'l1'
$r.stop_other_lot = Test-BatchShouldStop -Log $log -Lot 'l2'
$r.blocked = Get-Outcome (Invoke-SafeDelete -Path $data.victim @call)
$r.complete_before = (Get-ExecutionLogSummary -Log $log).OpenAttempts
$r.no_reason = try { Resolve-ExecutionLogAttempt -Log $log -AttemptId $intent.AttemptId -Outcome skipped -Reason ' ' | Out-Null; 'accepted' } catch { 'rejected' }
$r.unknown_attempt = try { Resolve-ExecutionLogAttempt -Log $log -AttemptId 'deadbeefdeadbeef' -Outcome skipped -Reason 'x' | Out-Null; 'accepted' } catch { [string]$_.Exception.Message }
Resolve-ExecutionLogAttempt -Log $log -AttemptId $intent.AttemptId -Outcome skipped -Reason 'verified the target is untouched' | Out-Null
$r.stop_after = Test-BatchShouldStop -Log $log -Lot 'l1'
$r.again = try { Resolve-ExecutionLogAttempt -Log $log -AttemptId $intent.AttemptId -Outcome ok -Reason 'again' | Out-Null; 'accepted' } catch { [string]$_.Exception.Message }
$r.after = Get-Outcome (Invoke-SafeDelete -Path $data.victim @call)
Write-Result $r
"""
    )
    out = run(arena, body, victim=victim)
    assert out["stop_open"] is True
    assert out["stop_other_lot"] is False
    assert out["blocked"] == {"status": "REFUSED", "reason": "batch-stopped"}
    assert out["complete_before"] == 1
    assert out["no_reason"] == "rejected"
    assert out["unknown_attempt"] == "attempt-not-open"
    assert out["stop_after"] is False
    assert out["again"] == "attempt-not-open"
    assert out["after"]["status"] == "removed"
    entries = read_log(arena)
    assert [(e.get("phase"), e["status"]) for e in entries] == [
        ("attempt", "unknown"),
        (None, "refused"),
        ("reconciled", "skipped"),
        ("attempt", "unknown"),
        ("result", "ok"),
    ]
    assert entries[2]["reason"].startswith("reconciled: ")


@needs_windows
def test_a_failed_intent_write_refuses_the_delete_without_any_effect(arena):
    victim = make_cache(arena)
    write_catalog(arena, [catalog_entry("c-ok", "%REPOS_ROOT%\\work\\**\\cache")])
    write_config(arena, require_execution_log=True)
    body = (
        NEW_LOG
        + """
function Write-ExecutionIntent { param($Intent) throw 'simulated disk failure' }
$call = @{ Exempt = $true; CatalogId = 'c-ok'; CatalogPath = $data.catalog_file; ExecutionLog = $log; Lot = 'l1' }
Write-Result (Get-Outcome (Invoke-SafeDelete -Path $data.victim @call))
"""
    )
    out = run(arena, body, victim=victim)
    assert out == {"status": "REFUSED", "reason": "intent-not-logged"}
    assert (victim / "f0.bin").exists()
    assert [e["status"] for e in read_log(arena)] == ["refused"]


@needs_windows
def test_quarantine_writes_an_attempt_and_an_open_attempt_blocks_the_batch(arena):
    origin = arena["base"] / "origin"
    for name in ("q1", "q2"):
        (origin / name).mkdir(parents=True)
        (origin / name / "f.bin").write_bytes(b"q" * 64)
    quarantine = arena["base"] / "quarantine"
    quarantine.mkdir()
    write_config(arena, require_execution_log=True)
    body = (
        NEW_LOG
        + """
$items = @(
    @{ id = 'q1'; path = (Join-Path $data.origin 'q1'); action = 'move'; recovery = 'quarantine'; destination = $data.quarantine },
    @{ id = 'q2'; path = (Join-Path $data.origin 'q2'); action = 'move'; recovery = 'quarantine'; destination = $data.quarantine }
)
$plan = New-TestPlan -Items $items
$diff = { param($a, $b) $false }
$m1 = Move-ToQuarantine -Path $plan.items[0].path -QuarantineRoot $data.quarantine -PlanItem $plan.items[0] -Plan $plan -IsSameVolume $diff -ExecutionLog $log -Lot 'q'
$intent = New-ExecutionIntent -Log $log -Lot 'q' -Action quarantine -Path $plan.items[1].path -PlanItemId 'q2'
Write-ExecutionIntent -Intent $intent
$m2 = Move-ToQuarantine -Path $plan.items[1].path -QuarantineRoot $data.quarantine -PlanItem $plan.items[1] -Plan $plan -IsSameVolume $diff -ExecutionLog $log -Lot 'q'
Write-Result @{ m1 = $m1.Status; m2 = @($m2.Status, $m2.Reason) }
"""
    )
    out = run(arena, body, origin=origin, quarantine=quarantine)
    assert out["m1"] == "quarantined"
    assert out["m2"] == ["refused", "batch-stopped"]
    entries = read_log(arena)
    assert [(e.get("phase"), e["status"], e["plan_item_id"]) for e in entries] == [
        ("attempt", "unknown", "q1"),
        ("result", "ok", "q1"),
        ("attempt", "unknown", "q2"),
        (None, "refused", "q2"),
    ]
    assert (origin / "q2" / "f.bin").exists()
    assert not (origin / "q1").exists()


@needs_windows
def test_program_owned_paths_are_found_through_every_source(arena):
    body = """
$install = Join-Path $data.base 'apps\\installed'
$svcdir = Join-Path $data.base 'apps\\svc'
$procdir = Join-Path $data.base 'apps\\proc'
$uninstall = { [pscustomobject]@{ Name = 'Demo'; InstallLocation = (Join-Path $data.base 'apps\\installed') } }
$service = {
    [pscustomobject]@{ Name = 'quoted'; PathName = ('"' + (Join-Path $data.base 'apps\\svc\\bin\\svc.exe') + '" --run') }
    [pscustomobject]@{ Name = 'unquoted'; PathName = ((Join-Path $data.base 'apps\\other\\svc.exe') + ' -k group') }
}
$process = { [pscustomobject]@{ Id = 7; Name = 'live'; Path = (Join-Path $data.base 'apps\\proc\\sub\\live.exe') } }
$none = { @() }
$r = [ordered]@{}
function Probe($path, $u, $s, $p) {
    $o = Test-ProgramOwnedPath -Path $path -UninstallProvider $u -ServiceProvider $s -ProcessProvider $p
    if ($null -eq $o) { return $null }
    return $o.Kind
}
$r.install_equal = Probe $install $uninstall $none $none
$r.install_ancestor = Probe (Join-Path $data.base 'apps') $uninstall $none $none
$r.install_upper = Probe ($install.ToUpperInvariant()) $uninstall $none $none
$r.install_descendant = Probe (Join-Path $install 'cache') $uninstall $none $none
$r.install_sibling = Probe ($install + '2') $uninstall $none $none
$r.service_dir = Probe (Join-Path $data.base 'apps\\svc\\bin') $none $service $none
$r.service_unquoted = Probe (Join-Path $data.base 'apps\\other') $none $service $none
$r.service_other = Probe (Join-Path $data.base 'apps\\svc\\logs') $none $service $none
$r.process_ancestor = Probe $procdir $none $none $process
$r.process_unrelated = Probe (Join-Path $data.base 'apps\\procx') $none $none $process
$r.provider_failure = Probe $install { throw 'registry unavailable' } $none $none
$r.unverifiable = Probe 'relative\\path' $none $none $none
Write-Result $r
"""
    out = run(arena, body)
    assert out == {
        "install_equal": "uninstall",
        "install_ancestor": "uninstall",
        "install_upper": "uninstall",
        "install_descendant": "uninstall",
        "install_sibling": None,
        "service_dir": "service",
        "service_unquoted": "service",
        "service_other": None,
        "process_ancestor": "process",
        "process_unrelated": None,
        "provider_failure": "provider-failed",
        "unverifiable": "unverifiable",
    }


def test_the_default_providers_see_the_running_shell_as_a_program_owner(arena, shell):
    body = """
$script:UninstallProvider = $null
$script:ServiceProvider = $null
$script:ProcessProvider = $null
$self = (Get-Process -Id $PID).Path
$owner = Test-ProgramOwnedPath -Path (Split-Path -Parent $self)
$free = Test-ProgramOwnedPath -Path $data.base
Write-Result @{ owner = $(if ($owner) { $owner.Kind } else { $null }); free = $(if ($free) { $free.Kind } else { $null }) }
"""
    out = run(arena, body, shell=shell)
    assert out["owner"] in ("process", "service", "uninstall")
    assert out["free"] is None


@needs_windows
def test_delete_refuses_program_owned_unless_the_item_is_a_catalogued_regenerable_artifact(arena):
    entries = [
        catalog_entry("c-cache", "%REPOS_ROOT%\\work\\**\\cache"),
        catalog_entry("c-config", "%REPOS_ROOT%\\work\\**\\cache", type="config"),
        catalog_entry("c-draft", "%REPOS_ROOT%\\work\\**\\cache", status="draft"),
        catalog_entry("c-elsewhere", "%REPOS_ROOT%\\elsewhere\\**\\cache"),
        catalog_entry("c-prog", "%REPOS_ROOT%\\work\\prog", type="installer"),
    ]
    write_catalog(arena, entries)
    names = ["bare", "cat_ok", "cat_config", "cat_draft", "cat_elsewhere", "artifact_ok", "artifact_config", "exempt"]
    targets = {name: make_cache(arena, f"work/{name}/cache", 90 if name == "exempt" else 5) for name in names}
    body = """
$script:UninstallProvider = { Get-ChildItem -LiteralPath (Join-Path $data.base 'work') -Directory | ForEach-Object { [pscustomobject]@{ Name = $_.Name; InstallLocation = (Join-Path $_.FullName 'cache') } } }
function Item($id, $extra) {
    $item = @{ id = $id; path = $data.$id; action = 'delete'; recovery = 'regenerable' }
    foreach ($key in $extra.Keys) { $item[$key] = $extra[$key] }
    $item
}
$plan = New-TestPlan -Items @(
    (Item 'bare' @{ }),
    (Item 'cat_ok' @{ catalog_id = 'c-cache' }),
    (Item 'cat_config' @{ catalog_id = 'c-config' }),
    (Item 'cat_draft' @{ catalog_id = 'c-draft' }),
    (Item 'cat_elsewhere' @{ catalog_id = 'c-elsewhere' }),
    (Item 'artifact_ok' @{ rule = 'artifact-of:c-cache' }),
    (Item 'artifact_config' @{ rule = 'artifact-of:c-config' })
)
$r = [ordered]@{}
foreach ($name in @('bare', 'cat_ok', 'cat_config', 'cat_draft', 'cat_elsewhere', 'artifact_ok', 'artifact_config')) {
    $r[$name] = Get-Outcome (Invoke-SafeDelete -Path $data.$name -Plan $plan -ItemId $name)
}
$r.exempt = Get-Outcome (Invoke-SafeDelete -Path $data.exempt -Exempt -CatalogId 'c-cache' -CatalogPath $data.catalog_file)
Write-Result $r
"""
    out = run(arena, body, **{name: str(path) for name, path in targets.items()})
    for refused in ("bare", "cat_config", "cat_draft", "cat_elsewhere", "artifact_config"):
        assert out[refused] == {"status": "REFUSED", "reason": "program-owned"}, refused
        assert (targets[refused] / "f0.bin").exists()
    for removed in ("cat_ok", "artifact_ok", "exempt"):
        assert out[removed]["status"] == "removed", removed
        assert not targets[removed].exists()


@needs_windows
def test_the_in_use_guard_refuses_a_busy_path_and_pends_an_inconclusive_scan(arena):
    victim = make_cache(arena)
    write_catalog(arena, [catalog_entry("c-ok", "%REPOS_ROOT%\\work\\**\\cache")])
    write_config(arena, in_use_guard=True, require_execution_log=True)
    body = (
        NEW_LOG
        + """
$call = @{ Exempt = $true; CatalogId = 'c-ok'; CatalogPath = $data.catalog_file; ExecutionLog = $log; Lot = 'l1' }
$r = [ordered]@{}
$script:InUseProvider = { [pscustomobject]@{ Complete = $true; Reason = $null; Lockers = @([pscustomobject]@{ Id = 4242; ProcessName = 'busy'; Path = 'x' }) } }
$r.busy = Get-Outcome (Invoke-SafeDelete -Path $data.victim @call)
$script:InUseProvider = { [pscustomobject]@{ Complete = $false; Reason = 'pending-limit'; Lockers = @() } }
$r.unknown = Get-Outcome (Invoke-SafeDelete -Path $data.victim @call)
$script:InUseProvider = { throw 'scan exploded' }
$r.error = Get-Outcome (Invoke-SafeDelete -Path $data.victim @call)
$script:InUseProvider = { [pscustomobject]@{ Complete = $true; Reason = $null; Lockers = @() } }
$r.free = Get-Outcome (Invoke-SafeDelete -Path $data.victim @call)
Write-Result $r
"""
    )
    out = run(arena, body, victim=victim)
    assert out["busy"] == {"status": "REFUSED", "reason": "in-use"}
    assert out["unknown"] == {"status": "REFUSED", "reason": "in-use-unknown"}
    assert out["error"] == {"status": "REFUSED", "reason": "in-use-unknown"}
    assert out["free"]["status"] == "removed"
    entries = read_log(arena)
    assert [e["reason"] for e in entries[:3]] == ["in-use", "in-use-unknown", "in-use-unknown"]
    assert [e["status"] for e in entries[:3]] == ["refused", "refused", "refused"]


def test_the_in_use_guard_can_be_disabled_by_config(arena):
    victim = make_cache(arena)
    write_catalog(arena, [catalog_entry("c-ok", "%REPOS_ROOT%\\work\\**\\cache")])
    write_config(arena, in_use_guard=False)
    body = """
$script:InUseProvider = { throw 'must not be called' }
Write-Result (Get-Outcome (Invoke-SafeDelete -Path $data.victim -Exempt -CatalogId 'c-ok' -CatalogPath $data.catalog_file))
"""
    assert run(arena, body, victim=victim)["status"] == "removed"


def test_a_real_open_handle_inside_the_target_is_detected(arena, shell):
    victim = make_cache(arena)
    write_catalog(arena, [catalog_entry("c-ok", "%REPOS_ROOT%\\work\\**\\cache")])
    write_config(arena, in_use_guard=True, in_use_max_pending=100000, in_use_budget_seconds=120)
    body = """
$script:InUseProvider = $null
$held = [System.IO.File]::Open((Join-Path $data.victim 'f0.bin'), 'Open', 'Read', 'ReadWrite, Delete')
try {
    $busy = Get-Outcome (Invoke-SafeDelete -Path $data.victim -Exempt -CatalogId 'c-ok' -CatalogPath $data.catalog_file)
    $scan = Get-PathLockScan -Path $data.victim -MaxPending 100000 -BudgetSeconds 120 -Fresh
    $ids = @($scan.Lockers | ForEach-Object { $_.Id })
}
finally { $held.Dispose() }
$free = Get-PathLockScan -Path $data.victim -MaxPending 100000 -BudgetSeconds 120 -Fresh
Write-Result @{ busy = $busy; complete = $scan.Complete; mine = ($ids -contains $PID); free_complete = $free.Complete; free_mine = (@($free.Lockers | ForEach-Object { $_.Id }) -contains $PID) }
"""
    out = run(arena, body, shell=shell, victim=victim)
    assert out["complete"] is True
    assert out["mine"] is True
    assert out["busy"] == {"status": "REFUSED", "reason": "in-use"}
    assert out["free_complete"] is True
    assert out["free_mine"] is False
    assert (victim / "f0.bin").exists()


def test_handle_scan_never_accumulates_more_than_the_pending_limit(arena, shell):
    victim = make_cache(arena)
    body = """
Initialize-HandleProbe
[HandleProbe]::Stall = $true
$first = Get-PathLockScan -Path $data.victim -MaxPending 3 -BudgetSeconds 30 -Fresh
$pending_first = [HandleProbe]::Pending
$second = Get-PathLockScan -Path $data.victim -MaxPending 3 -BudgetSeconds 30 -Fresh
$pending_second = [HandleProbe]::Pending
Write-Result @{ first = @($first.Complete, $first.Reason); second = @($second.Complete, $second.Reason); p1 = $pending_first; p2 = $pending_second; locker = (@(Get-PathLocker -Path $data.victim 3>$null).Count) }
"""
    out = run(arena, body, shell=shell, victim=victim)
    assert out["first"] == [False, "pending-limit"]
    assert out["second"] == [False, "pending-limit"]
    assert out["p1"] == 3
    assert out["p2"] == 3
    assert out["locker"] == 0


def test_handle_scan_stops_at_the_time_budget(arena, shell):
    victim = make_cache(arena)
    body = """
Initialize-HandleProbe
[HandleProbe]::Stall = $false
$scan = Get-PathLockScan -Path $data.victim -MaxPending 8 -BudgetSeconds 0.001 -Fresh
Write-Result @{ complete = $scan.Complete; reason = $scan.Reason; pending = [HandleProbe]::Pending }
"""
    out = run(arena, body, shell=shell, victim=victim)
    assert out["complete"] is False
    assert out["reason"] == "budget"
    assert out["pending"] == 0


@needs_windows
def test_empty_folder_sweep_only_lists_candidates_and_never_deletes(arena):
    root = arena["work"] / "sweep"
    (root / "a" / "b" / "c").mkdir(parents=True)
    (root / "keep" / "inner").mkdir(parents=True)
    (root / "keep" / "inner" / "f.txt").write_text("x", encoding="utf-8")
    (root / "repo" / ".git").mkdir(parents=True)
    (arena["outside"] / "emptyzone").mkdir()
    make_junction(root / "link", arena["outside"])
    body = """
$found = @(Remove-EmptyFolders -Root $data.root)
$direct = @(Get-EmptyFolderCandidates -Root $data.root)
Write-Result @{ paths = @($found | ForEach-Object { $_.Path }); direct = $direct.Count; action = $found[0].Action }
"""
    try:
        out = run(arena, body, root=root)
    finally:
        if (root / "link").exists():
            os.rmdir(root / "link")
    assert [Path(item).relative_to(root).as_posix() for item in out["paths"]] == ["a/b/c"]
    assert out["direct"] == 1
    assert out["action"] == "empty-dir-delete"
    assert (root / "a" / "b" / "c").exists()
    assert (root / "repo" / ".git").exists()
    assert (arena["outside"] / "emptyzone").exists()


def test_an_empty_dir_plan_item_removes_only_that_directory(arena, shell):
    root = arena["work"] / "sweep"
    (root / "a" / "b").mkdir(parents=True)
    (root / "stay").mkdir()
    (root / "grew").mkdir()
    age_tree(root, 5)
    body = """
$plan = New-TestPlan -Items @(
    @{ id = 'e1'; path = (Join-Path $data.root 'a\\b'); action = 'empty-dir-delete'; recovery = 'regenerable' },
    @{ id = 'e2'; path = (Join-Path $data.root 'grew'); action = 'empty-dir-delete'; recovery = 'regenerable' }
)
[System.IO.File]::WriteAllBytes((Join-Path $data.root 'grew\\late.bin'), [byte[]](1..10))
$r = [ordered]@{}
$r.e1 = Get-Outcome (Invoke-SafeDelete -Path (Join-Path $data.root 'a\\b') -Plan $plan -ItemId 'e1')
$r.e2 = Get-Outcome (Invoke-SafeDelete -Path (Join-Path $data.root 'grew') -Plan $plan -ItemId 'e2')
Write-Result $r
"""
    out = run(arena, body, shell=shell, root=root)
    assert out["e1"]["status"] == "removed"
    assert out["e2"]["status"] == "REFUSED"
    assert not (root / "a" / "b").exists()
    assert (root / "a").exists()
    assert (root / "stay").exists()
    assert (root / "grew" / "late.bin").exists()


def test_helpers_contain_no_git_worktree_removal():
    text = (SCRIPTS / "cleanup_helpers.ps1").read_text(encoding="utf-8")
    assert "worktree" not in text.lower()


HYGIENE_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$names = @('Remove-Item', 'ri', 'rm', 'del', 'erase', 'rd', 'rmdir')
$found = New-Object 'System.Collections.Generic.List[object]'
foreach ($file in Get-ChildItem -LiteralPath $env:HYGIENE_SCRIPTS -Filter '*.ps1') {
    $tokens = $null; $errors = $null
    $ast = [System.Management.Automation.Language.Parser]::ParseFile($file.FullName, [ref]$tokens, [ref]$errors)
    if ($errors.Count -gt 0) { throw "parse errors in $($file.Name)" }
    function Get-Owner($node) {
        $current = $node.Parent
        while ($null -ne $current) {
            if ($current -is [System.Management.Automation.Language.FunctionDefinitionAst]) { return $current.Name }
            $current = $current.Parent
        }
        return '<script>'
    }
    $members = $ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.InvokeMemberExpressionAst] -and $n.Member -is [System.Management.Automation.Language.StringConstantExpressionAst] -and $n.Member.Value -in @('Delete', 'DeleteTree') }, $true)
    foreach ($node in $members) { $found.Add([pscustomobject]@{ file = $file.Name; owner = (Get-Owner $node); primitive = [string]$node.Member.Value }) }
    $commands = $ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.CommandAst] -and $n.GetCommandName() -in $names }, $true)
    foreach ($node in $commands) { $found.Add([pscustomobject]@{ file = $file.Name; owner = (Get-Owner $node); primitive = [string]$node.GetCommandName() }) }
    $strings = $ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.StringConstantExpressionAst] -and $n.Value -match 'class\s+\w+' -and $n.Value -match '(\.Delete\(|DeleteTree|File\.Delete|Directory\.Delete|MarkDelete)' }, $true)
    foreach ($node in $strings) {
        $class = [regex]::Match($node.Value, 'class\s+(\w+)').Groups[1].Value
        $found.Add([pscustomobject]@{ file = $file.Name; owner = ('csharp:' + $class); primitive = 'embedded' })
    }
}
$found.ToArray() | ConvertTo-Json -Compress -AsArray
"""

ALLOWED_DESTRUCTIVE = {
    ("cleanup_helpers.ps1", "Invoke-SafeDeleteCore"),
    ("denycore.ps1", "csharp:FsSafe"),
    ("quarantine.ps1", "Remove-OwnedTree"),
    ("quarantine.ps1", "Remove-VerifiedOrigin"),
}


@pytest.mark.skipif(not HAS_PWSH, reason="pwsh is not installed")
def test_no_destructive_primitive_exists_outside_the_sanctioned_functions():
    result = subprocess.run(
        ["pwsh", "-NoProfile", "-Command", HYGIENE_SCRIPT],
        capture_output=True,
        text=True,
        env={**os.environ, "HYGIENE_SCRIPTS": str(SCRIPTS)},
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    found = json.loads(result.stdout.strip().splitlines()[-1])
    assert found, "the scan found nothing, so it is not looking at the right primitives"
    stray = sorted(
        {
            (item["file"], item["owner"], item["primitive"])
            for item in found
            if (item["file"], item["owner"]) not in ALLOWED_DESTRUCTIVE
        }
    )
    assert stray == []
    owners = {(item["file"], item["owner"]) for item in found}
    assert ("cleanup_helpers.ps1", "Invoke-SafeDeleteCore") in owners
    recursive = [
        item for item in found if item["primitive"] in ("Remove-Item", "rm", "ri", "del", "erase", "rd", "rmdir")
    ]
    assert recursive == []


@needs_windows
def test_files_and_links_are_removed_with_the_non_recursive_primitives(arena):
    write_catalog(
        arena,
        [
            catalog_entry("c-ok", "%REPOS_ROOT%\\work\\**", minAgeDays=0),
        ],
    )
    plain = arena["work"] / "plain.bin"
    plain.write_bytes(b"x" * 10)
    readonly = arena["work"] / "readonly.bin"
    readonly.write_bytes(b"y" * 10)
    os.chmod(readonly, 0o444)
    link = arena["work"] / "link"
    target = arena["outside"] / "target"
    target.mkdir()
    (target / "keep.txt").write_text("keep", encoding="utf-8")
    make_junction(link, target)
    for path in (plain, readonly):
        aged = time.time() - 5 * 86400
        os.utime(path, (aged, aged))
    body = """
$call = @{ Exempt = $true; CatalogId = 'c-ok'; CatalogPath = $data.catalog_file }
$r = [ordered]@{}
$r.plain = Get-Outcome (Invoke-SafeDelete -Path $data.plain @call)
$r.readonly = Get-Outcome (Invoke-SafeDelete -Path $data.readonly @call)
$r.link = Get-Outcome (Invoke-SafeDelete -Path $data.link @call)
Write-Result $r
"""
    try:
        out = run(arena, body, plain=plain, readonly=readonly, link=link)
    finally:
        if os.path.lexists(link):
            os.rmdir(link)
        if readonly.exists():
            os.chmod(readonly, 0o666)
    assert out["plain"]["status"] == "removed"
    assert out["readonly"]["status"] == "removed"
    assert out["link"]["status"] == "link removed"
    assert not plain.exists()
    assert not readonly.exists()
    assert (target / "keep.txt").read_text(encoding="utf-8") == "keep"


@needs_windows
def test_a_resumed_quarantine_writes_its_own_attempt_before_deleting_the_origin(arena):
    origin = arena["base"] / "origin"
    (origin / "q1").mkdir(parents=True)
    (origin / "q1" / "f.bin").write_bytes(b"q" * 64)
    quarantine = arena["base"] / "quarantine"
    quarantine.mkdir()
    write_config(arena, require_execution_log=True)
    body = (
        NEW_LOG
        + """
$plan = New-TestPlan -Items @(@{ id = 'q1'; path = (Join-Path $data.origin 'q1'); action = 'move'; recovery = 'quarantine'; destination = $data.quarantine })
$diff = { param($a, $b) $false }
$script:QuarantineFaultHook = { param($Point, $ItemId) if ($Point -eq 'after-receipt') { throw 'crash after receipt' } }
$first = Move-ToQuarantine -Path $plan.items[0].path -QuarantineRoot $data.quarantine -PlanItem $plan.items[0] -Plan $plan -IsSameVolume $diff -ExecutionLog $log -Lot 'first'
$script:QuarantineFaultHook = $null
$renamed = Move-ToQuarantine -Path $plan.items[0].path -QuarantineRoot $data.quarantine -PlanItem $plan.items[0] -Plan $plan -IsSameVolume $diff -ExecutionLog $log -Lot 'second'
$resumeLog = New-ExecutionLog -Root $data.logroot -RunId 'run2'
$second = Move-ToQuarantine -Path $plan.items[0].path -QuarantineRoot $data.quarantine -PlanItem $plan.items[0] -Plan $plan -IsSameVolume $diff -ExecutionLog $resumeLog -Lot 'second'
Write-Result @{ first = $first.Status; renamed_lot = $renamed.Reason; second = $second.Status; resumed = $second.Resumed }
"""
    )
    out = run(arena, body, origin=origin, quarantine=quarantine)
    assert out == {"first": "failed", "renamed_lot": "batch-stopped", "second": "quarantined", "resumed": True}
    entries = read_log(arena)
    assert [(e["lot"], e.get("phase"), e["status"]) for e in entries if e.get("reason") != "batch-stopped"] == [
        ("first", "attempt", "unknown"),
        ("first", "result", "failed"),
    ]
    resumed = [
        json.loads(line)
        for line in (arena["logroot"] / "maintenance" / "run2" / "execution-log.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
        if line.strip()
    ]
    assert [(e["lot"], e.get("phase"), e["status"]) for e in resumed] == [
        ("second", "attempt", "unknown"),
        ("second", "result", "ok"),
    ]
    assert not (origin / "q1").exists()


def test_repeated_full_scans_do_not_keep_stacking_stuck_queries(arena, shell):
    victim = make_cache(arena)
    body = """
Initialize-HandleProbe
[HandleProbe]::ClearHung()
$first = Get-PathLockScan -Path $data.victim -MaxPending 100000 -BudgetSeconds 120 -Fresh
$pending_first = [HandleProbe]::Pending
$second = Get-PathLockScan -Path $data.victim -MaxPending 100000 -BudgetSeconds 120 -Fresh
$pending_second = [HandleProbe]::Pending
Write-Result @{ complete = @($first.Complete, $second.Complete); p1 = $pending_first; p2 = $pending_second; known = [HandleProbe]::HungKnown }
"""
    out = run(arena, body, shell=shell, victim=victim)
    assert out["complete"] == [True, True]
    assert out["p2"] <= out["p1"] + max(5, out["p1"] // 5)
    assert out["known"] >= out["p1"] // 2


def test_a_hundred_blocked_queries_stay_inside_the_budget_and_keep_decided_paths(arena, shell):
    victim = make_cache(arena)
    other = make_cache(arena, "work/b/cache")
    body = """
Initialize-HandleProbe
$held = [System.IO.File]::Open((Join-Path $data.victim 'f0.bin'), 'Open', 'Read', 'ReadWrite, Delete')
try {
    $good = Get-PathLockScan -Path $data.victim -MaxPending 100000 -BudgetSeconds 120 -Fresh
    $baseline = [HandleProbe]::Pending
    [HandleProbe]::ClearHung()
    [HandleProbe]::StallCount = 100
    $stalled = Get-PathLockScan -Path $data.victim -MaxPending ($baseline + 64) -BudgetSeconds 60 -Fresh
    $after = [HandleProbe]::Pending
    $busy = Get-PathLockScan -Path $data.victim
    $free = Get-PathLockScan -Path $data.other
}
finally { $held.Dispose() }
Write-Result @{
    good = $good.Complete; stalled = @($stalled.Complete, $stalled.Reason); stalled_ms = $stalled.ElapsedMs
    added = ($after - $baseline); busy = @($busy.Complete, (@($busy.Lockers | ForEach-Object { $_.Id }) -contains $PID))
    free = @($free.Complete, @($free.Lockers).Count); skipped = $good.Skipped
}
"""
    out = run(arena, body, shell=shell, victim=victim, other=other)
    assert out["good"] is True
    assert out["stalled"] == [False, "pending-limit"]
    assert out["stalled_ms"] < 60000
    assert 0 < out["added"] <= 64
    assert out["busy"] == [True, True]
    assert out["free"] == [True, 0]
    assert out["skipped"] > 0


@needs_windows
def test_a_partial_scan_still_reports_the_lockers_it_found(arena):
    victim = make_cache(arena)
    write_catalog(arena, [catalog_entry("c-ok", "%REPOS_ROOT%\\work\\**\\cache")])
    write_config(arena, in_use_guard=True)
    body = """
$call = @{ Exempt = $true; CatalogId = 'c-ok'; CatalogPath = $data.catalog_file }
$script:InUseProvider = { [pscustomobject]@{ Complete = $false; Reason = 'pending-limit'; Lockers = @([pscustomobject]@{ Id = 1; ProcessName = 'busy'; Path = $null }) } }
$r = [ordered]@{}
$r.found = Get-Outcome (Invoke-SafeDelete -Path $data.victim @call)
$script:InUseProvider = { [pscustomobject]@{ Complete = $false; Reason = 'pending-limit'; Lockers = @() } }
$r.undetermined = Get-Outcome (Invoke-SafeDelete -Path $data.victim @call)
Write-Result $r
"""
    out = run(arena, body, victim=victim)
    assert out["found"] == {"status": "REFUSED", "reason": "in-use"}
    assert out["undetermined"] == {"status": "REFUSED", "reason": "in-use-unknown"}
    assert (victim / "f0.bin").exists()


def test_the_catalog_path_is_pinned_to_the_configured_catalog(arena, shell):
    write_catalog(arena, [catalog_entry("c-ok", "%REPOS_ROOT%\\work\\**\\cache")])
    alternate = arena["scratch"] / "alternate.json"
    alternate.write_text(arena["catalog_file"].read_text(encoding="utf-8"), encoding="utf-8")
    first = make_cache(arena, "work/a/cache")
    second = make_cache(arena, "work/b/cache")
    third = make_cache(arena, "work/c/cache")
    body = """
$r = [ordered]@{}
$call = @{ Exempt = $true; CatalogId = 'c-ok' }
$r.alternate = Get-Outcome (Invoke-SafeDelete -Path $data.first @call -CatalogPath $data.alternate)
$plan = New-TestPlan -Items @(@{ id = 'a'; path = $data.second; action = 'delete'; recovery = 'regenerable' })
$r.plan_alternate = Get-Outcome (Invoke-SafeDelete -Path $data.second -Plan $plan -ItemId 'a' -CatalogPath $data.alternate)
$r.same_upper = Get-Outcome (Invoke-SafeDelete -Path $data.third @call -CatalogPath $data.catalog_file.ToUpperInvariant())
$script:CatalogPathPin = $false
$r.injected = Get-Outcome (Invoke-SafeDelete -Path $data.first @call -CatalogPath $data.alternate)
Write-Result $r
"""
    out = run(arena, body, shell=shell, first=first, second=second, third=third, alternate=alternate)
    assert out["alternate"] == {"status": "REFUSED", "reason": "catalog-path-mismatch"}
    assert out["plan_alternate"] == {"status": "REFUSED", "reason": "catalog-path-mismatch"}
    assert out["same_upper"]["status"] == "removed"
    assert out["injected"]["status"] == "removed"
    assert second.exists()
    assert not first.exists()
