# ruff: noqa: E501
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import time
import uuid
from datetime import date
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

PRELUDE = r"""$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$data = Get-Content -Raw -LiteralPath $env:FIX_DATA -Encoding UTF8 | ConvertFrom-Json
. (Join-Path $env:FIX_SCRIPTS 'cleanup_helpers.ps1')
$script:MaintenanceConfigPath = $data.config_file
$script:UninstallProvider = { @() }
$script:ServiceProvider = { @() }
$script:ProcessProvider = { @() }
$script:InUseProvider = { [pscustomobject]@{ Complete = $true; Reason = $null; Lockers = @(); Skipped = 0 } }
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
    env = {**os.environ, "FIX_DATA": str(data_file), "FIX_SCRIPTS": str(SCRIPTS)}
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


def drop_junction(link: Path) -> None:
    if os.path.lexists(link):
        try:
            os.rmdir(link)
        except OSError:
            pass


def age_tree(path: Path, days: int) -> None:
    stamp = time.time() - days * 86400
    for dirpath, _dirnames, filenames in os.walk(path, topdown=False):
        for name in filenames:
            os.utime(os.path.join(dirpath, name), (stamp, stamp))
        os.utime(dirpath, (stamp, stamp))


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
        "quarantine": base / "quarantine",
        "config_file": base / "scratch" / "maintenance.json",
        "catalog_file": base / "scratch" / "catalog.json",
    }
    for key in ("work", "outside", "canary_dir", "scratch", "logroot", "quarantine"):
        layout[key].mkdir()
    canary = layout["canary_dir"] / "canary.txt"
    canary.write_bytes(b"canary-content-must-never-change")
    before = (canary.read_bytes(), canary.stat().st_mtime_ns)
    layout["canary"] = canary
    write_config(layout)
    write_catalog(layout, [])
    yield layout
    assert (canary.read_bytes(), canary.stat().st_mtime_ns) == before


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


def fsutil(*arguments: str) -> bool:
    done = subprocess.run(["fsutil", *arguments], capture_output=True, text=True, check=False)
    return done.returncode == 0


EXEMPT_CALL = "$call = @{ Exempt = $true; CatalogId = 'c-ok'; CatalogPath = $data.catalog_file }\n"
CACHE_ENTRY = catalog_entry("c-ok", "%REPOS_ROOT%\\**\\cache")


@needs_windows
def test_case_variant_of_the_approved_path_is_refused_in_a_case_sensitive_directory(arena, shell):
    sensitive = arena["work"] / "cs"
    sensitive.mkdir()
    if not fsutil("file", "setCaseSensitiveInfo", str(sensitive), "enable"):
        pytest.skip("case-sensitive directories are not available here")
    approved = sensitive / "cache"
    variant = sensitive / "CACHE"
    approved.mkdir()
    variant.mkdir()
    if len({entry.name for entry in sensitive.iterdir()}) != 2:
        pytest.skip("the directory is not case sensitive")
    (approved / "keep.bin").write_bytes(b"approved")
    (variant / "other.bin").write_bytes(b"never approved")
    body = r"""
$plan = New-TestPlan -Items @(@{ id = 'a'; path = $data.approved; action = 'delete'; recovery = 'regenerable' })
$r = [ordered]@{}
$r.variant = Get-Outcome (Invoke-SafeDelete -Path $data.variant -Plan $plan -ItemId 'a')
$r.variant_survived = Test-Path -LiteralPath (Join-Path $data.variant 'other.bin')
$r.approved = Get-Outcome (Invoke-SafeDelete -Path $data.approved -Plan $plan -ItemId 'a')
Write-Result $r
"""
    out = run(arena, body, shell=shell, approved=approved, variant=variant)
    assert out["variant"] == {"status": "REFUSED", "reason": "path-differs-from-plan"}
    assert out["variant_survived"] is True
    assert out["approved"]["status"] == "removed"
    assert not approved.exists()
    assert (variant / "other.bin").read_bytes() == b"never approved"


@needs_windows
def test_a_case_variant_of_the_same_object_resolves_to_the_planned_canonical_path(arena, shell):
    target = make_cache(arena, "work/Mixed/Cache", 5)
    body = r"""
$plan = New-TestPlan -Items @(@{ id = 'a'; path = $data.target.ToLowerInvariant(); action = 'delete'; recovery = 'regenerable' })
$r = [ordered]@{ planned = $plan.items[0].path }
$r.result = Get-Outcome (Invoke-SafeDelete -Path $data.target.ToUpperInvariant() -Plan $plan -ItemId 'a')
Write-Result $r
"""
    out = run(arena, body, shell=shell, target=target)
    assert out["planned"] == str(target)
    assert out["result"]["status"] == "removed"
    assert not target.exists()


@needs_windows
def test_a_plan_that_carries_a_wrong_case_path_is_refused(arena, shell):
    target = make_cache(arena, "work/Mixed/Cache", 5)
    body = r"""
$plan = New-TestPlan -Items @(@{ id = 'a'; path = $data.target; action = 'delete'; recovery = 'regenerable' })
$file = Join-Path $data.scratch 'plan.json'
$text = (Get-Content -Raw -LiteralPath $file).Replace(($data.target.Replace('\', '\\')), ($data.target.ToUpperInvariant().Replace('\', '\\')))
$forged = $text | ConvertFrom-Json
$forged.plan_sha256 = Get-PlanHash -Plan $forged
$r = [ordered]@{}
$r.forged = Get-Outcome (Invoke-SafeDelete -Path $data.target -Plan $forged -ItemId 'a')
Write-Result $r
"""
    out = run(arena, body, shell=shell, target=target)
    assert out["forged"] == {"status": "REFUSED", "reason": "path-differs-from-plan"}
    assert target.exists()


@needs_windows
def test_protections_use_the_canonical_path_for_short_names_and_dot_dot(arena, shell):
    repo = arena["work"] / "repo"
    git = repo / ".git"
    git.mkdir(parents=True)
    (git / "HEAD").write_text("ref: refs/heads/main", encoding="utf-8")
    short = repo / "GITDIR~1"
    shortened = fsutil("file", "setShortName", str(git), "GITDIR~1") and short.exists()
    wild = arena["work"] / "wild" / "b7" / "keep"
    wild.mkdir(parents=True)
    (wild / "dado.txt").write_text("precious", encoding="utf-8")
    age_tree(arena["work"] / "wild", 90)
    write_config(arena, protected_paths=[str(arena["work"] / "wild" / "*" / "keep")])
    write_catalog(arena, [catalog_entry("c-ok", "%REPOS_ROOT%\\**")])
    traversal = str(arena["work"] / "wild" / "b7" / ".." / "b7" / "keep")
    body = (
        EXEMPT_CALL
        + r"""
$r = [ordered]@{}
$r.traversal = Get-Outcome (Invoke-SafeDelete -Path $data.traversal @call)
$r.upper = Get-Outcome (Invoke-SafeDelete -Path $data.traversal.ToUpperInvariant() @call)
if ($data.short) { $r.short = Get-Outcome (Invoke-SafeDelete -Path $data.short @call) }
Write-Result $r
"""
    )
    out = run(arena, body, shell=shell, traversal=traversal, short=str(short) if shortened else "")
    assert out["traversal"] == {"status": "PROTECTED", "reason": "protected-path"}
    assert out["upper"] == {"status": "PROTECTED", "reason": "protected-path"}
    assert (wild / "dado.txt").exists()
    if shortened:
        assert out["short"] == {"status": "PROTECTED", "reason": "protected-pattern"}
        assert (git / "HEAD").exists()


@needs_windows
def test_a_protected_descendant_blocks_the_parent_for_patterns_wildcards_and_the_baseline(arena, shell):
    write_catalog(arena, [CACHE_ENTRY])
    by_pattern = make_cache(arena, "work/p/cache")
    (by_pattern / "MyMessagingApp").mkdir()
    (by_pattern / "MyMessagingApp" / "store.db").write_bytes(b"precious")
    by_wildcard = make_cache(arena, "work/w/cache")
    (by_wildcard / "keep").mkdir()
    (by_wildcard / "keep" / "dado.txt").write_bytes(b"precious")
    by_baseline = make_cache(arena, "work/g/cache")
    (by_baseline / "repo" / ".git").mkdir(parents=True)
    (by_baseline / "repo" / ".git" / "HEAD").write_bytes(b"ref")
    clean = make_cache(arena, "work/c/cache")
    for tree in (by_pattern, by_wildcard, by_baseline):
        age_tree(tree, 90)
    write_config(
        arena,
        protected_patterns=[r"\\MyMessagingApp($|\\)"],
        protected_paths=[str(arena["work"] / "w" / "cache" / "*") + "x", str(arena["work"] / "w" / "*" / "keep")],
    )
    body = (
        EXEMPT_CALL
        + r"""
$r = [ordered]@{}
foreach ($name in 'pattern', 'wildcard', 'baseline', 'clean') { $r[$name] = Get-Outcome (Invoke-SafeDelete -Path $data[$name] @call) }
$planError = $null
try { New-TestPlan -Items @(@{ id = 'a'; path = $data.pattern; action = 'delete'; recovery = 'regenerable' }) | Out-Null }
catch { $planError = $_.Exception.Message }
$r.plan_error = $planError
Write-Result $r
"""
    )
    body = body.replace("$data[$name]", "$data.$name")
    out = run(arena, body, shell=shell, pattern=by_pattern, wildcard=by_wildcard, baseline=by_baseline, clean=clean)
    assert out["pattern"] == {"status": "REFUSED", "reason": "protected-descendants"}
    assert out["wildcard"] == {"status": "REFUSED", "reason": "protected-descendants"}
    assert out["baseline"] == {"status": "REFUSED", "reason": "protected-descendants"}
    assert out["clean"]["status"] == "removed"
    assert "protected-descendants" in out["plan_error"]
    assert (by_pattern / "MyMessagingApp" / "store.db").exists()
    assert (by_wildcard / "keep" / "dado.txt").exists()
    assert (by_baseline / "repo" / ".git" / "HEAD").exists()
    assert not clean.exists()


def build_race_tree(arena: dict) -> dict[str, Path]:
    root = arena["work"] / "root"
    (root / "a" / "b").mkdir(parents=True)
    (root / "a" / "b" / "f1.bin").write_bytes(b"f1")
    (root / "z").mkdir()
    (root / "z" / "g.bin").write_bytes(b"g")
    victim = arena["outside"] / "victim"
    victim.mkdir()
    (victim / "precious.txt").write_text("precious", encoding="utf-8")
    age_tree(root, 5)
    return {"root": root, "a": root / "a", "victim": victim}


@needs_windows
def test_a_directory_swapped_for_a_junction_mid_walk_aborts_without_touching_the_target(arena, shell):
    paths = build_race_tree(arena)
    body = r"""
$plan = New-TestPlan -Items @(@{ id = 'a'; path = $data.root; action = 'delete'; recovery = 'regenerable' })
[FsSafe]::OnDescend = [Action[string]] {
    param($p)
    if ($p -like '*\root\a') {
        Rename-Item -LiteralPath $data.a -NewName 'a_old'
        cmd /c mklink /J $data.a $data.victim | Out-Null
    }
}
$r = [ordered]@{}
$r.result = Get-Outcome (Invoke-SafeDelete -Path $data.root -Plan $plan -ItemId 'a')
[FsSafe]::OnDescend = $null
Write-Result $r
"""
    try:
        out = run(arena, body, shell=shell, **paths)
    finally:
        drop_junction(paths["a"])
    assert out["result"] == {"status": "LEFT", "reason": "tree-changed"}
    assert (paths["victim"] / "precious.txt").read_text(encoding="utf-8") == "precious"
    assert (paths["root"] / "a_old" / "b" / "f1.bin").exists()


@needs_windows
def test_the_operating_system_blocks_renaming_an_ancestor_while_the_walk_holds_handles(arena, shell):
    anchor = arena["work"] / "anc"
    root = anchor / "root"
    (root / "a").mkdir(parents=True)
    (root / "a" / "f.bin").write_bytes(b"f")
    age_tree(root, 5)
    body = r"""
$plan = New-TestPlan -Items @(@{ id = 'a'; path = $data.root; action = 'delete'; recovery = 'regenerable' })
$script:renamed = 'renamed'
[FsSafe]::OnDescend = [Action[string]] {
    param($p)
    try { Rename-Item -LiteralPath $data.anchor -NewName 'anc_old' -ErrorAction Stop }
    catch { $script:renamed = 'blocked' }
}
$r = [ordered]@{}
$r.result = Get-Outcome (Invoke-SafeDelete -Path $data.root -Plan $plan -ItemId 'a')
[FsSafe]::OnDescend = $null
$r.rename = $script:renamed
Write-Result $r
"""
    out = run(arena, body, shell=shell, anchor=anchor, root=root)
    assert out["rename"] == "blocked"
    assert out["result"]["status"] == "removed"
    assert anchor.exists()
    assert not root.exists()


@needs_windows
def test_a_root_that_moves_during_the_walk_is_reported_as_moved_with_its_destination(arena, shell):
    paths = build_race_tree(arena)
    moved = arena["work"] / "root_moved"
    body = r"""
$plan = New-TestPlan -Items @(@{ id = 'a'; path = $data.root; action = 'delete'; recovery = 'regenerable' })
[FsSafe]::ShareDeleteForTests = $true
[FsSafe]::BeforeSeal = [Action[string]] {
    param($p)
    if ($p.EndsWith('\root')) { Rename-Item -LiteralPath $data.root -NewName 'root_moved' }
}
$r = [ordered]@{}
$result = Invoke-SafeDelete -Path $data.root -Plan $plan -ItemId 'a'
[FsSafe]::BeforeSeal = $null
[FsSafe]::ShareDeleteForTests = $false
$r.result = Get-Outcome $result
$r.moved_to = $result.MovedTo
Write-Result $r
"""
    out = run(arena, body, shell=shell, **paths)
    assert out["result"] == {"status": "moved", "reason": "moved-elsewhere"}
    assert Path(out["moved_to"]).resolve() == moved.resolve()
    assert moved.is_dir()
    assert not paths["root"].exists()
    assert (paths["victim"] / "precious.txt").exists()


@needs_windows
def test_a_held_file_is_refused_by_the_probe_even_with_share_delete_and_the_scan_gap_is_reported(arena, shell):
    locked = arena["work"] / "locked.bin"
    shared = arena["work"] / "shared.bin"
    locked.write_bytes(b"locked")
    shared.write_bytes(b"shared")
    age_tree(arena["work"], 5)
    body = r"""
$plan = New-TestPlan -Items @(
    @{ id = 'l'; path = $data.locked; action = 'delete'; recovery = 'regenerable' },
    @{ id = 's'; path = $data.shared; action = 'delete'; recovery = 'regenerable' }
)
$r = [ordered]@{}
$stream = [System.IO.File]::Open($data.locked, [System.IO.FileMode]::Open, [System.IO.FileAccess]::ReadWrite, [System.IO.FileShare]::ReadWrite)
try { $result = Invoke-SafeDelete -Path $data.locked -Plan $plan -ItemId 'l' }
finally { $stream.Dispose() }
$r.locked = Get-Outcome $result
$script:InUseProvider = { [pscustomobject]@{ Complete = $true; Reason = $null; Lockers = @(); Skipped = 3 } }
$stream = [System.IO.File]::Open($data.shared, [System.IO.FileMode]::Open, [System.IO.FileAccess]::ReadWrite, ([System.IO.FileShare]'ReadWrite,Delete'))
try { $result = Invoke-SafeDelete -Path $data.shared -Plan $plan -ItemId 's' }
finally { $stream.Dispose() }
$r.shared_held = Get-Outcome $result
$result = Invoke-SafeDelete -Path $data.shared -Plan $plan -ItemId 's'
$r.shared = Get-Outcome $result
$r.skipped = $result.Skipped
$r.warning = $result.Warning
Write-Result $r
"""
    write_config(arena, in_use_guard=True)
    out = run(arena, body, shell=shell, locked=locked, shared=shared)
    assert out["locked"] == {"status": "REFUSED", "reason": "in-use"}
    assert locked.exists()
    assert out["shared_held"] == {"status": "REFUSED", "reason": "in-use"}
    assert out["shared"]["status"] == "removed"
    assert out["skipped"] == 3
    assert out["warning"] == "handle-scan-skipped:3"
    assert not shared.exists()


@needs_windows
def test_deleting_a_readonly_hardlink_does_not_change_the_attributes_of_the_external_name(arena, shell):
    write_catalog(arena, [CACHE_ENTRY])
    target = make_cache(arena, "work/h/cache", files=1)
    external = arena["outside"] / "external.bin"
    os.link(target / "f0.bin", external)
    os.chmod(external, stat.S_IREAD)
    age_tree(target, 90)
    body = (
        EXEMPT_CALL
        + r"""
Write-Result (Get-Outcome (Invoke-SafeDelete -Path $data.target @call))
"""
    )
    try:
        out = run(arena, body, shell=shell, target=target)
        assert out["status"] == "removed"
        assert not target.exists()
        assert external.read_bytes() == b"x" * 32
        assert not (external.stat().st_mode & stat.S_IWRITE)
    finally:
        if external.exists():
            os.chmod(external, stat.S_IWRITE | stat.S_IREAD)


@needs_windows
def test_exempt_uses_the_configured_catalog_when_no_catalog_path_is_given(arena, shell):
    write_catalog(arena, [CACHE_ENTRY])
    target = make_cache(arena)
    body = r"""
$r = [ordered]@{}
$r.unknown_id = Get-Outcome (Invoke-SafeDelete -Path $data.target -Exempt -CatalogId 'c-missing')
$r.documented = Get-Outcome (Invoke-SafeDelete -Path $data.target -Exempt -CatalogId 'c-ok')
Write-Result $r
"""
    out = run(arena, body, shell=shell, target=target)
    assert out["unknown_id"] == {"status": "REFUSED", "reason": "exempt-not-in-catalog"}
    assert out["documented"]["status"] == "removed"
    assert not target.exists()


@needs_windows
def test_a_pending_item_anywhere_in_the_plan_refuses_every_item(arena, shell):
    first = make_cache(arena, "work/a/cache", 5)
    second = make_cache(arena, "work/b/cache", 5)
    third = make_cache(arena, "work/c/cache", 5)
    body = r"""
$plan = New-TestPlan -Items @(
    @{ id = 'a'; path = $data.first; action = 'delete'; recovery = 'regenerable' },
    @{ id = 'b'; path = $data.second; action = 'delete'; recovery = 'regenerable' },
    @{ id = 'c'; path = $data.third; action = 'delete'; recovery = 'regenerable'; decision = 'pending' }
)
$r = [ordered]@{}
$r.a = Get-Outcome (Invoke-SafeDelete -Path $data.first -Plan $plan -ItemId 'a')
$r.b = Get-Outcome (Invoke-SafeDelete -Path $data.second -Plan $plan -ItemId 'b')
$r.c = Get-Outcome (Invoke-SafeDelete -Path $data.third -Plan $plan -ItemId 'c')
Write-Result $r
"""
    out = run(arena, body, shell=shell, first=first, second=second, third=third)
    for item in ("a", "b", "c"):
        assert out[item] == {"status": "REFUSED", "reason": "plan-has-pending"}
    assert first.exists() and second.exists() and third.exists()


@needs_windows
def test_stage_five_needs_the_expected_hash_a_fully_approved_plan_and_logs_the_token(arena, shell):
    first = make_cache(arena, "work/a/cache", 5)
    second = make_cache(arena, "work/b/cache", 5)
    third = make_cache(arena, "work/c/cache", 5)
    frozen = "f" * 64
    body = r"""
$approved = @(
    @{ id = 'a'; path = $data.first; action = 'delete'; recovery = 'regenerable' },
    @{ id = 'b'; path = $data.second; action = 'delete'; recovery = 'regenerable' }
)
$plan = New-TestPlan -Items $approved -Extra @{ FrozenListSha256 = $data.frozen } -Name 'good'
$mixed = New-TestPlan -Items ($approved + @(@{ id = 'c'; path = $data.third; action = 'delete'; recovery = 'regenerable'; decision = 'rejected' })) -Extra @{ FrozenListSha256 = $data.frozen } -Name 'mixed'
$token = $plan.plan_sha256
$log = New-ExecutionLog -Root $data.logroot -RunId 'run-1' -SyncRoots @()
$stage = @{ Plan = $plan; Stage5 = $true; CurrentFrozenListSha256 = $data.frozen }
$r = [ordered]@{}
$r.no_token = Get-Outcome (Invoke-SafeDelete -Path $data.first -ItemId 'a' @stage)
$r.wrong_token = Get-Outcome (Invoke-SafeDelete -Path $data.first -ItemId 'a' -ExpectedPlanSha256 ('0' * 64) @stage)
$r.malformed_token = Get-Outcome (Invoke-SafeDelete -Path $data.first -ItemId 'a' -ExpectedPlanSha256 'not-a-hash' @stage)
$r.rejected_sibling = Get-Outcome (Invoke-SafeDelete -Path $data.first -Plan $mixed -ItemId 'a' -ExpectedPlanSha256 $mixed.plan_sha256 -Stage5 -CurrentFrozenListSha256 $data.frozen)
$r.good = Get-Outcome (Invoke-SafeDelete -Path $data.first -ItemId 'a' -ExpectedPlanSha256 $token -ExecutionLog $log -Lot 'l1' @stage)
$r.token = $token
$r.log = $log.Path
Write-Result $r
"""
    out = run(arena, body, shell=shell, first=first, second=second, third=third, frozen=frozen)
    assert out["no_token"] == {"status": "REFUSED", "reason": "plan-sha-required"}
    assert out["wrong_token"] == {"status": "REFUSED", "reason": "plan-sha-mismatch"}
    assert out["malformed_token"] == {"status": "REFUSED", "reason": "plan-sha-mismatch"}
    assert out["rejected_sibling"] == {"status": "REFUSED", "reason": "plan-has-pending"}
    assert out["good"]["status"] == "removed"
    assert not first.exists()
    assert second.exists() and third.exists()
    records = [json.loads(line) for line in Path(out["log"]).read_text(encoding="utf-8").splitlines() if line.strip()]
    assert records
    assert {record["plan_sha256"] for record in records} == {out["token"]}
    assert {record.get("phase") for record in records} == {"attempt", "result"}


@needs_windows
def test_a_failure_in_one_lot_stops_every_lot_of_the_same_plan_only(arena, shell):
    first = make_cache(arena, "work/a/cache", 5)
    second = make_cache(arena, "work/b/cache", 5)
    other = make_cache(arena, "work/c/cache", 5)
    body = r"""
$plan = New-TestPlan -Items @(
    @{ id = 'a'; path = $data.first; action = 'delete'; recovery = 'regenerable' },
    @{ id = 'b'; path = $data.second; action = 'delete'; recovery = 'regenerable' }
) -Name 'one'
$unrelated = New-TestPlan -Items @(@{ id = 'c'; path = $data.other; action = 'delete'; recovery = 'regenerable' }) -Name 'two'
$log = New-ExecutionLog -Root $data.logroot -RunId 'run-2' -SyncRoots @()
Add-ExecutionLogEntry -Log $log -Lot 'lot-a' -Action delete -Path 'x' -Status failed -Reason 'boom' -PlanItemId 'zzz' -PlanSha256 $plan.plan_sha256 | Out-Null
$r = [ordered]@{}
$r.same_lot = Get-Outcome (Invoke-SafeDelete -Path $data.first -Plan $plan -ItemId 'a' -ExecutionLog $log -Lot 'lot-a')
$r.renamed_lot = Get-Outcome (Invoke-SafeDelete -Path $data.second -Plan $plan -ItemId 'b' -ExecutionLog $log -Lot 'lot-b')
$r.other_plan = Get-Outcome (Invoke-SafeDelete -Path $data.other -Plan $unrelated -ItemId 'c' -ExecutionLog $log -Lot 'lot-b')
Write-Result $r
"""
    out = run(arena, body, shell=shell, first=first, second=second, other=other)
    assert out["same_lot"] == {"status": "REFUSED", "reason": "batch-stopped"}
    assert out["renamed_lot"] == {"status": "REFUSED", "reason": "batch-stopped"}
    assert out["other_plan"]["status"] == "removed"
    assert first.exists() and second.exists()
    assert not other.exists()


@needs_windows
def test_without_a_plan_a_failure_stops_every_lot_of_the_run(arena, shell):
    write_catalog(arena, [CACHE_ENTRY])
    target = make_cache(arena)
    body = r"""
$log = New-ExecutionLog -Root $data.logroot -RunId 'run-5' -SyncRoots @()
Add-ExecutionLogEntry -Log $log -Lot 'lot-a' -Action delete -Path 'x' -Status failed -Reason 'boom' | Out-Null
$r = [ordered]@{}
$r.renamed_lot = Get-Outcome (Invoke-SafeDelete -Path $data.target -Exempt -CatalogId 'c-ok' -ExecutionLog $log -Lot 'lot-b')
Write-Result $r
"""
    out = run(arena, body, shell=shell, target=target)
    assert out["renamed_lot"] == {"status": "REFUSED", "reason": "batch-stopped"}
    assert target.exists()


@needs_windows
def test_a_broad_install_location_does_not_make_everything_below_it_program_owned(arena, shell):
    body = r"""
$profileRoot = [System.Environment]::GetEnvironmentVariable('USERPROFILE')
$script:UninstallProvider = { @([pscustomobject]@{ Name = 'Sloppy'; InstallLocation = $profileRoot }) }
$below = Test-ProgramOwnedPath -Path $data.work
$above = Test-ProgramOwnedPath -Path (Split-Path -Parent $profileRoot)
$script:UninstallProvider = { @([pscustomobject]@{ Name = 'Narrow'; InstallLocation = $data.work }) }
$narrow = Test-ProgramOwnedPath -Path (Join-Path $data.work 'sub\inner')
Write-Result ([ordered]@{ below = $(if ($null -eq $below) { $null } else { $below.Kind }); above = $(if ($null -eq $above) { $null } else { $above.Kind }); narrow = $narrow.Kind })
"""
    out = run(arena, body, shell=shell)
    assert out["below"] is None
    assert out["above"] == "uninstall"
    assert out["narrow"] == "uninstall"


@needs_windows
def test_a_subfolder_inside_an_installed_program_is_program_owned_unless_catalogued(arena, shell):
    app = arena["work"] / "app"
    cache = app / "bin" / "cache"
    cache.mkdir(parents=True)
    (cache / "f.bin").write_bytes(b"x")
    plain = app / "bin" / "data"
    plain.mkdir()
    (plain / "f.bin").write_bytes(b"x")
    age_tree(app, 5)
    write_catalog(arena, [catalog_entry("c-art", "%REPOS_ROOT%\\**\\cache")])
    body = r"""
$script:UninstallProvider = { @([pscustomobject]@{ Name = 'Demo'; InstallLocation = $data.app }) }
$inside = Test-ProgramOwnedPath -Path $data.plain
$plan = New-TestPlan -Items @(
    @{ id = 'plain'; path = $data.plain; action = 'delete'; recovery = 'regenerable' },
    @{ id = 'covered'; path = $data.cache; action = 'delete'; recovery = 'regenerable'; rule = 'artifact-of:c-art' }
)
$r = [ordered]@{ kind = $inside.Kind }
$r.plain = Get-Outcome (Invoke-SafeDelete -Path $data.plain -Plan $plan -ItemId 'plain')
$r.covered = Get-Outcome (Invoke-SafeDelete -Path $data.cache -Plan $plan -ItemId 'covered')
Write-Result $r
"""
    out = run(arena, body, shell=shell, app=app, plain=plain, cache=cache)
    assert out["kind"] == "uninstall"
    assert out["plain"] == {"status": "REFUSED", "reason": "program-owned"}
    assert out["covered"]["status"] == "removed"
    assert plain.exists()
    assert not cache.exists()


@needs_windows
def test_exempt_applies_the_owner_check_of_the_catalog_entry(arena, shell):
    write_catalog(
        arena,
        [
            catalog_entry("c-process", "%REPOS_ROOT%\\**\\pcache", ownerCheck="process"),
            catalog_entry("c-uninstall", "%REPOS_ROOT%\\**\\ucache", ownerCheck="uninstall"),
            catalog_entry("c-none", "%REPOS_ROOT%\\**\\ncache", ownerCheck="none"),
            catalog_entry("c-process-running", "%REPOS_ROOT%\\**\\rcache", ownerCheck="process"),
        ],
    )
    caches = {name: make_cache(arena, f"work/app/{name}") for name in ("pcache", "ucache", "ncache", "rcache")}
    body = r"""
$script:UninstallProvider = { @([pscustomobject]@{ Name = 'Demo'; InstallLocation = $data.app }) }
$running = Join-Path $data.rcache 'tool.exe'
$r = [ordered]@{}
$r.process_mode = Get-Outcome (Invoke-SafeDelete -Path $data.pcache -Exempt -CatalogId 'c-process')
$r.uninstall_mode = Get-Outcome (Invoke-SafeDelete -Path $data.ucache -Exempt -CatalogId 'c-uninstall')
$r.none_mode = Get-Outcome (Invoke-SafeDelete -Path $data.ncache -Exempt -CatalogId 'c-none')
$script:UninstallProvider = { @() }
$script:ProcessProvider = { @([pscustomobject]@{ Id = 7; Name = 'tool'; Path = $running }) }
$r.running = Get-Outcome (Invoke-SafeDelete -Path $data.rcache -Exempt -CatalogId 'c-process-running')
Write-Result $r
"""
    out = run(arena, body, shell=shell, app=arena["work"] / "app", **caches)
    assert out["process_mode"]["status"] == "removed"
    assert out["uninstall_mode"] == {"status": "REFUSED", "reason": "program-owned"}
    assert out["none_mode"]["status"] == "removed"
    assert out["running"] == {"status": "REFUSED", "reason": "program-owned"}
    assert caches["ucache"].exists() and caches["rcache"].exists()


@needs_windows
def test_more_secret_shaped_names_are_denied(arena, shell):
    names = [
        "id_ecdsa",
        "id_ecdsa.pub.bak",
        "id_dsa",
        "key.ppk",
        ".pgpass",
        ".my.cnf",
        "AuthKey.p8",
        "release.jks",
        "app.keystore",
    ]
    body = r"""
$r = [ordered]@{}
foreach ($name in $data.names) { $r[$name] = (Test-DenyPath -Path (Join-Path $data.work $name)).Reason }
Write-Result $r
"""
    out = run(arena, body, shell=shell, names=names)
    assert {name: out[name] for name in names} == {name: "secret-shape" for name in names}


def identity_cases() -> list[dict]:
    oid = "1" * 40
    return [
        {"id": "git-ok", "action": "git-update-ref-delete", "approved": oid, "current": oid, "ok": True},
        {"id": "git-64", "action": "git-push-delete", "approved": "a" * 64, "current": "a" * 64, "ok": True},
        {
            "id": "git-moved",
            "action": "git-update-ref-delete",
            "approved": oid,
            "current": "2" * 40,
            "reason": "identity-changed",
        },
        {"id": "git-dict", "action": "git-branch-delete", "approved": oid, "current": {"oid": oid}, "ok": True},
        {
            "id": "rmi-ok",
            "action": "docker-rmi",
            "approved": "sha256:" + "a" * 64,
            "current": "sha256:" + "a" * 64,
            "ok": True,
        },
        {
            "id": "rmi-other",
            "action": "docker-rmi",
            "approved": "sha256:" + "a" * 64,
            "current": "sha256:" + "b" * 64,
            "reason": "identity-changed",
        },
        {
            "id": "rmi-short",
            "action": "docker-rmi",
            "approved": "a" * 12,
            "current": "sha256:" + "a" * 64,
            "reason": "identity-invalid",
        },
        {
            "id": "vol-ok",
            "action": "docker-volume-rm",
            "approved": "data|2026-01-02T03:04:05Z",
            "current": {"name": "data", "created": "2026-01-02T03:04:05.0000000Z"},
            "ok": True,
        },
        {
            "id": "vol-recreated",
            "action": "docker-volume-rm",
            "approved": "data|2026-01-02T03:04:05Z",
            "current": {"name": "data", "created": "2026-02-02T03:04:05Z"},
            "reason": "identity-changed",
        },
        {
            "id": "vol-bare",
            "action": "docker-volume-rm",
            "approved": "data",
            "current": {"name": "data", "created": "2026-01-02T03:04:05Z"},
            "reason": "identity-not-pinned",
        },
        {
            "id": "vol-no-created",
            "action": "docker-volume-rm",
            "approved": "data|2026-01-02T03:04:05Z",
            "current": {"name": "data"},
            "reason": "identity-unavailable",
        },
        {
            "id": "reg-ok",
            "action": "registry-delete",
            "approved": "HKCU\\Software\\Demo|" + "c" * 64,
            "current": {"key": "HKEY_CURRENT_USER\\Software\\DEMO", "export_sha256": "c" * 64},
            "ok": True,
        },
        {
            "id": "reg-edited",
            "action": "registry-delete",
            "approved": "HKCU\\Software\\Demo|" + "c" * 64,
            "current": {"key": "HKCU\\Software\\Demo", "export_sha256": "d" * 64},
            "reason": "identity-changed",
        },
        {
            "id": "reg-bare",
            "action": "registry-delete",
            "approved": "HKCU\\Software\\Demo",
            "current": {"key": "HKCU\\Software\\Demo", "export_sha256": "c" * 64},
            "reason": "identity-not-pinned",
        },
        {
            "id": "prune-ok",
            "action": "docker-builder-prune",
            "approved": "2026-01-02T03:04:05Z",
            "current": "2026-01-02T03:04:05.0000000Z",
            "ok": True,
        },
        {
            "id": "prune-moved",
            "action": "docker-builder-prune",
            "approved": "2026-01-02T03:04:05Z",
            "current": "2026-01-03T03:04:05Z",
            "reason": "identity-changed",
        },
        {"id": "path-action", "action": "delete", "approved": "x", "current": "x", "reason": "identity-not-applicable"},
        {
            "id": "no-current",
            "action": "git-update-ref-delete",
            "approved": oid,
            "current": None,
            "reason": "identity-unavailable",
        },
    ]


@needs_windows
def test_plan_item_identity_compares_the_current_identity_of_non_path_actions(arena, shell):
    cases = identity_cases()
    body = r"""
function ConvertTo-Plain($value) {
    if ($value -is [pscustomobject]) { $table = @{}; foreach ($p in $value.PSObject.Properties) { $table[$p.Name] = $p.Value }; return $table }
    $value
}
$r = [ordered]@{}
foreach ($case in $data.cases) {
    $item = @{ action = $case.action; approved_identity = $case.approved }
    $verdict = Test-PlanItemIdentity -Item $item -CurrentIdentity (ConvertTo-Plain $case.current)
    $r[$case.id] = [ordered]@{ ok = $verdict.Ok; reason = $verdict.Reason }
}
$export = Get-RegistryExportSha256 -Text "a`r`nb"
$r.export = [ordered]@{ same = ($export -eq (Get-RegistryExportSha256 -Text "a`nb")); length = $export.Length }
$exportItem = @{ action = 'registry-delete'; approved_identity = ('HKCU\Software\Demo|' + $export) }
$fromText = Test-PlanItemIdentity -Item $exportItem -CurrentIdentity @{ key = 'HKCU\Software\Demo'; export = "a`r`nb" }
$r.export_text = $fromText.Ok
Write-Result $r
"""
    out = run(arena, body, shell=shell, cases=cases)
    for case in cases:
        verdict = out[case["id"]]
        if case.get("ok"):
            assert verdict == {"ok": True, "reason": None}, case["id"]
        else:
            assert verdict == {"ok": False, "reason": case["reason"]}, case["id"]
    assert out["export"] == {"same": True, "length": 64}
    assert out["export_text"] is True


@needs_windows
def test_execution_log_refuses_a_root_inside_a_sync_folder(arena, shell):
    body = r"""
$r = [ordered]@{}
try { New-ExecutionLog -Root $data.logroot -RunId 'run-3' -SyncRoots @($data.base) | Out-Null; $r.synced = 'created' }
catch { $r.synced = $_.Exception.Message }
try { New-ExecutionLog -Root $data.logroot -RunId 'run-4' -SyncRoots @($data.outside) | Out-Null; $r.elsewhere = 'created' }
catch { $r.elsewhere = $_.Exception.Message }
Write-Result $r
"""
    out = run(arena, body, shell=shell)
    assert out["synced"] == "execution log refused: root-synced"
    assert out["elsewhere"] == "created"


def make_source(arena: dict, name: str = "src") -> Path:
    source = arena["work"] / name
    source.mkdir()
    (source / "a.txt").write_bytes(b"alpha")
    (source / "sub").mkdir()
    (source / "sub" / "b.bin").write_bytes(b"beta" * 10)
    age_tree(source, 5)
    return source


QUARANTINE_CALL = r"""
$item = $plan.items[0]
$differentVolume = { param($a, $b) $false }
$base = @{ Path = $data.source; QuarantineRoot = $data.quarantine; PlanItem = $item; Plan = $plan; IsSameVolume = $differentVolume; Clock = { $fixedTime } }
"""


@needs_windows
def test_quarantine_refuses_program_owned_paths_like_the_delete_helper(arena, shell):
    source = make_source(arena)
    body = (
        r"""
$plan = New-TestPlan -Items @(@{ id = 'q1'; path = $data.source; action = 'move'; recovery = 'quarantine'; destination = $data.quarantine })
"""
        + QUARANTINE_CALL
        + r"""
$script:UninstallProvider = { @([pscustomobject]@{ Name = 'Demo'; InstallLocation = (Split-Path -Parent $data.source) }) }
Write-Result ([ordered]@{ reason = (Move-ToQuarantine @base).Reason })
"""
    )
    out = run(arena, body, shell=shell, source=source)
    assert out["reason"] == "program-owned"
    assert (source / "a.txt").exists()


@needs_windows
def test_quarantine_refuses_in_use_paths_config_protected_paths_and_a_changed_config(arena, shell):
    source = make_source(arena)
    write_config(arena, in_use_guard=True)
    body = (
        r"""
$plan = New-TestPlan -Items @(@{ id = 'q1'; path = $data.source; action = 'move'; recovery = 'quarantine'; destination = $data.quarantine })
"""
        + QUARANTINE_CALL
        + r"""
$r = [ordered]@{}
$script:InUseProvider = { [pscustomobject]@{ Complete = $true; Reason = $null; Lockers = @([pscustomobject]@{ Id = 1; ProcessName = 'x'; Path = $null }); Skipped = 0 } }
$r.in_use = (Move-ToQuarantine @base).Reason
$script:InUseProvider = { [pscustomobject]@{ Complete = $false; Reason = 'budget'; Lockers = @(); Skipped = 0 } }
$r.in_use_unknown = (Move-ToQuarantine @base).Reason
$script:InUseProvider = { [pscustomobject]@{ Complete = $true; Reason = $null; Lockers = @(); Skipped = 0 } }
$declared = @{ code = $plan.hashes.code_sha256; config = $plan.hashes.config_sha256; catalog = $plan.hashes.catalog_sha256 }
$protected = @{ require_execution_log = $false; in_use_guard = $false; catalog_path = $data.catalog_file; protected_paths = @($data.source) }
[System.IO.File]::WriteAllText($data.config_file, ($protected | ConvertTo-Json), (New-Object System.Text.UTF8Encoding($false)))
Import-MaintenanceConfig | Out-Null
$r.protected = (Move-ToQuarantine @base -CurrentHashes $declared).Reason
$edited = @{ require_execution_log = $false; in_use_guard = $false; catalog_path = $data.catalog_file; note = 'edited after approval' }
[System.IO.File]::WriteAllText($data.config_file, ($edited | ConvertTo-Json), (New-Object System.Text.UTF8Encoding($false)))
Import-MaintenanceConfig | Out-Null
$r.changed_config = (Move-ToQuarantine @base).Reason
Write-Result $r
"""
    )
    out = run(arena, body, shell=shell, source=source)
    assert out["in_use"] == "in-use"
    assert out["in_use_unknown"] == "in-use-unknown"
    assert out["protected"] == "denied:protected-path"
    assert out["changed_config"] == "plan-item-refused:config-changed"
    assert (source / "a.txt").exists()
    assert not any((arena["quarantine"] / "items").glob("*")) if (arena["quarantine"] / "items").exists() else True


@needs_windows
def test_quarantine_honours_pending_and_stage_five_and_moves_a_fully_approved_plan(arena, shell):
    source = make_source(arena)
    spare = make_source(arena, "spare")
    body = (
        r"""
$pending = New-TestPlan -Name 'pending' -Items @(
    @{ id = 'q1'; path = $data.source; action = 'move'; recovery = 'quarantine'; destination = $data.quarantine },
    @{ id = 'q2'; path = $data.spare; action = 'move'; recovery = 'quarantine'; destination = $data.quarantine; decision = 'pending' }
)
$plan = $pending
"""
        + QUARANTINE_CALL
        + r"""
$r = [ordered]@{}
$r.pending = (Move-ToQuarantine @base).Reason
$full = New-TestPlan -Name 'full' -Extra @{ FrozenListSha256 = ('f' * 64) } -Items @(@{ id = 'q1'; path = $data.source; action = 'move'; recovery = 'quarantine'; destination = $data.quarantine })
$loose = New-TestPlan -Name 'loose' -Items @(@{ id = 'q1'; path = $data.source; action = 'move'; recovery = 'quarantine'; destination = $data.quarantine })
$looseCall = $base.Clone()
$looseCall.Plan = $loose
$looseCall.PlanItem = $loose.items[0]
$r.no_frozen_list = (Move-ToQuarantine @looseCall -Stage5 -ExpectedPlanSha256 $loose.plan_sha256).Reason
$base.Plan = $full
$base.PlanItem = $full.items[0]
$r.no_token = (Move-ToQuarantine @base -Stage5).Reason
$r.wrong_token = (Move-ToQuarantine @base -Stage5 -ExpectedPlanSha256 ('0' * 64)).Reason
$result = Move-ToQuarantine @base -Stage5 -ExpectedPlanSha256 $full.plan_sha256 -CurrentFrozenListSha256 ('f' * 64)
$r.moved = $result.Status
$r.deleted = $result.OriginDeleted
Write-Result $r
"""
    )
    out = run(arena, body, shell=shell, source=source, spare=spare)
    assert out["pending"] == "plan-has-pending"
    assert out["no_token"] == "plan-sha-required"
    assert out["wrong_token"] == "plan-sha-mismatch"
    assert out["no_frozen_list"] == "plan-item-refused:frozen-list-missing"
    assert out["moved"] == "quarantined"
    assert out["deleted"] is True
    assert not source.exists()
    assert (spare / "a.txt").exists()


@needs_windows
def test_quarantine_default_hashes_allow_a_clean_move(arena, shell):
    source = make_source(arena)
    body = (
        r"""
$plan = New-TestPlan -Items @(@{ id = 'q1'; path = $data.source; action = 'move'; recovery = 'quarantine'; destination = $data.quarantine })
"""
        + QUARANTINE_CALL
        + r"""
$result = Move-ToQuarantine @base
Write-Result ([ordered]@{ status = $result.Status; reason = $result.Reason; deleted = $result.OriginDeleted })
"""
    )
    out = run(arena, body, shell=shell, source=source)
    assert out["status"] == "quarantined"
    assert out["reason"] in (None, "")
    assert out["deleted"] is True
    assert not source.exists()
