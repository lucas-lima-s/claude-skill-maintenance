# ruff: noqa: E501
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import uuid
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

SECRET_PATHS = [".env", ".ssh", ".ssh\\known_hosts"]
DEV_PATHS = [
    "node_modules",
    "node_modules\\pkg",
    "node_modules\\pkg\\index.js",
    "node_modules\\pkg\\package.json",
    ".venv",
    ".venv\\Lib",
    ".venv\\Lib\\site-packages",
    ".venv\\Lib\\site-packages\\mod",
    ".venv\\Lib\\site-packages\\mod\\__init__.py",
    ".venv\\Lib\\site-packages\\mod-1.0.dist-info",
    ".venv\\Lib\\site-packages\\mod-1.0.dist-info\\METADATA",
]

PRELUDE = """$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$data = Get-Content -Raw -LiteralPath $env:ACCEPT_DATA -Encoding UTF8 | ConvertFrom-Json
. (Join-Path $env:ACCEPT_SCRIPTS 'cleanup_helpers.ps1')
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
        decided_by     = 'owner'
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
function Try-Build($Rule, $Name, $Path = $data.victim) {
    $item = @{ id = 'a'; path = $Path; action = 'delete'; recovery = 'regenerable' }
    if ($null -ne $Rule) { $item.rule = $Rule }
    try { New-TestPlan -Items @($item) -Name $Name | Out-Null; 'created' }
    catch { $_.Exception.Message }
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
function Get-Token($Evidence, $Prefix) {
    @($Evidence.Tokens | Where-Object { $_.StartsWith($Prefix + ':') })[0]
}
"""


def resolve_shell(shell: str) -> str:
    if shell == "powershell" and SYSNATIVE_POWERSHELL.exists():
        return str(SYSNATIVE_POWERSHELL)
    return shell


def run_ps(shell: str, workdir: Path, body: str, data: dict) -> Any:
    workdir.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex
    data_file = workdir / f"data_{token}.json"
    data_file.write_text(json.dumps(data), encoding="utf-8")
    script = workdir / f"run_{token}.ps1"
    script.write_text("\ufeff" + PRELUDE + body, encoding="utf-8")
    env = {**os.environ, "ACCEPT_DATA": str(data_file), "ACCEPT_SCRIPTS": str(SCRIPTS)}
    env["SKILLS_REPOS_ROOT"] = data["base"]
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


def set_sha(paths: list[str]) -> str:
    digest = hashlib.sha256()
    for value in sorted(paths, key=lambda item: (item.upper(), item)):
        encoded = value.encode("utf-8")
        digest.update(len(encoded).to_bytes(4, "big"))
        digest.update(encoded)
    return digest.hexdigest()


def write(path: Path, content: bytes = b"x") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


def build_project(root: Path) -> Path:
    write(root / "src" / "main.py", b"print(1)")
    write(root / ".env", b"SECRET=1")
    write(root / ".ssh" / "known_hosts", b"host")
    write(root / "node_modules" / "pkg" / "index.js", b"module")
    write(root / "node_modules" / "pkg" / "package.json", b"{}")
    write(root / ".venv" / "Lib" / "site-packages" / "mod" / "__init__.py", b"")
    write(root / ".venv" / "Lib" / "site-packages" / "mod-1.0.dist-info" / "METADATA", b"meta")
    return root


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


def make_junction(link: Path, target: Path) -> None:
    created = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, text=True, check=False
    )
    if created.returncode != 0:
        pytest.skip("cannot create a junction here")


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
    layout["catalog_file"].write_text(json.dumps({"schemaVersion": 1, "entries": []}), encoding="utf-8")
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


def run(arena: dict, body: str, shell: str = "pwsh", **extra) -> Any:
    data = {key: str(value) for key, value in arena.items()}
    data.update({key: str(value) if isinstance(value, Path) else value for key, value in extra.items()})
    return run_ps(shell, arena["scratch"], body, data)


EVIDENCE_SCRIPT = """
$e = Get-OwnerAcceptanceEvidence -Path $data.victim
$s = Get-PathSnapshot -Path $data.victim
Write-Result ([ordered]@{
    secret_paths = @($e.SecretPaths); dev_paths = @($e.DevTreePaths)
    secret = $e.SecretSetSha256; dev = $e.DevTreeSetSha256; hard = $e.ProtectedHardCount
    acceptable = $e.Acceptable; complete = $e.Complete; tokens = @($e.Tokens)
    snapshot_secret = $s.SecretSetSha256; snapshot_dev = $s.DevTreeSetSha256
    snapshot_hard = $s.ProtectedHardCount; snapshot_soft = $s.DevTreeCount; snapshot_protected = $s.ProtectedCount
    refusal_none = [string](Get-DescendantRefusal -Snapshot $s -Rule '')
    refusal_both = [string](Get-DescendantRefusal -Snapshot $s -Rule ($e.Tokens -join ' '))
})
"""


@pytest.mark.parametrize("shell", SHELLS)
def test_the_skill_computes_the_same_bound_sets_in_both_shells(shell, arena):
    victim = build_project(arena["work"] / "proj")
    out = run(arena, EVIDENCE_SCRIPT, shell=shell, victim=victim)
    assert sorted(out["secret_paths"]) == sorted(SECRET_PATHS)
    assert sorted(out["dev_paths"]) == sorted(DEV_PATHS)
    assert out["secret"] == set_sha(SECRET_PATHS)
    assert out["dev"] == set_sha(DEV_PATHS)
    assert out["hard"] == 0
    assert out["acceptable"] is True
    assert out["complete"] is True
    assert out["tokens"] == ["secrets-accepted:" + set_sha(SECRET_PATHS), "devtree-accepted:" + set_sha(DEV_PATHS)]
    assert (out["snapshot_secret"], out["snapshot_dev"]) == (out["secret"], out["dev"])
    assert (out["snapshot_hard"], out["snapshot_soft"], out["snapshot_protected"]) == (
        0,
        len(DEV_PATHS),
        len(DEV_PATHS) + len(SECRET_PATHS),
    )
    assert out["refusal_none"] == "secret-named-descendants"
    assert out["refusal_both"] == ""


def test_set_hash_order_is_case_insensitive_with_an_ordinal_tie_break():
    framed = b"".join(len(name).to_bytes(4, "big") + name for name in (b"A", b"a", b"b"))
    assert set_sha(["b", "A", "a"]) == hashlib.sha256(framed).hexdigest()
    assert set_sha(["a\nb"]) != set_sha(["a", "b"])


@needs_windows
def test_hashed_tokens_must_match_the_live_tree_to_build_and_delete(arena):
    victim = build_project(arena["work"] / "proj")
    body = """
$e = Get-OwnerAcceptanceEvidence -Path $data.victim
$secretToken = Get-Token $e 'secrets-accepted'
$devToken = Get-Token $e 'devtree-accepted'
$zero = '0' * 64
$r = [ordered]@{}
$r.none = Try-Build $null 'p0'
$r.secret_only = Try-Build $secretToken 'p1'
$r.dev_only = Try-Build $devToken 'p2'
$r.bare = Try-Build ('secrets-accepted ' + $devToken) 'p3'
$r.upper = Try-Build ('secrets-accepted:' + $e.SecretSetSha256.ToUpperInvariant() + ' ' + $devToken) 'p4'
$r.wrong_secret = Try-Build ('secrets-accepted:' + $zero + ' ' + $devToken) 'p5'
$r.conflict = Try-Build ($secretToken + ' secrets-accepted:' + $zero + ' ' + $devToken) 'p6'
$r.duplicate = Try-Build ($secretToken + ',' + $secretToken + ';' + $devToken) 'p7'
$r.wrong_dev = Try-Build ($secretToken + ' devtree-accepted:' + $zero) 'p8'
$r.short_dev = Try-Build ($secretToken + ' devtree-accepted:abc') 'p9'
$r.prefix_case = Try-Build ($secretToken.Replace('secrets-', 'Secrets-') + ' ' + $devToken) 'p10'
$r.good = Try-Build ($secretToken + '; ' + $devToken) 'good'
$planFile = Join-Path $data.scratch 'good.json'
$verdict = Test-PlanItemExecutable -Plan $planFile -ItemId 'a' -SyncRoots @()
$r.verdict = [ordered]@{ ok = $verdict.Ok; reason = $verdict.Reason }
$stored = Get-Content -Raw -LiteralPath $planFile | ConvertFrom-Json
$r.stored_rule = $stored.items[0].rule
$log = New-ExecutionLog -Root $data.logroot -RunId 'run1' -SyncRoots @()
$r.delete = Get-Outcome (Invoke-SafeDelete -Path $data.victim -Plan $planFile -ItemId 'a' -ExecutionLog $log -Lot 'lot1')
Write-Result $r
"""
    out = run(arena, body, victim=victim)
    secret = set_sha(SECRET_PATHS)
    dev = set_sha(DEV_PATHS)
    assert out["none"].startswith("secret-named-descendants:")
    assert out["secret_only"].startswith("protected-descendants:")
    assert out["dev_only"].startswith("secret-named-descendants:")
    assert out["bare"].startswith("secret-named-descendants:")
    assert out["upper"].startswith("secrets-set-changed:")
    assert out["wrong_secret"].startswith("secrets-set-changed:")
    assert out["conflict"].startswith("secrets-set-changed:")
    assert out["duplicate"] == "created"
    assert out["wrong_dev"].startswith("devtree-set-changed:")
    assert out["short_dev"].startswith("devtree-set-changed:")
    assert out["prefix_case"].startswith("secret-named-descendants:")
    assert out["good"] == "created"
    assert out["verdict"]["ok"] is True
    assert out["stored_rule"] == f"secrets-accepted:{secret}; devtree-accepted:{dev}"
    assert out["delete"]["status"] == "removed"
    assert not victim.exists()


@needs_windows
def test_nested_git_and_config_protections_stay_hard(arena):
    git_tree = build_project(arena["work"] / "gitproj")
    write(git_tree / "node_modules" / "pkg" / ".git" / "HEAD", b"ref: refs/heads/main")
    top_git = build_project(arena["work"] / "topgit")
    write(top_git / ".git" / "config", b"[core]")
    configured = build_project(arena["work"] / "configured")
    body = """
$r = [ordered]@{}
foreach ($name in @($data.names -split ',')) {
    $path = Join-Path $data.work $name
    $e = Get-OwnerAcceptanceEvidence -Path $path
    $rule = ($e.Tokens -join ' ')
    $r[$name] = [ordered]@{
        hard = $e.ProtectedHardCount; soft = $e.DevTreeCount; acceptable = $e.Acceptable
        build = Try-Build $rule $name $path
    }
}
$plain = Get-TreeProfile -Path (Join-Path $data.work 'gitproj') -Matchers @(Get-AllProtectionRegexes)
$r.matchers_only = [ordered]@{ hard = $plain.ProtectedHardCount; soft = $plain.DevTreeCount; dev = $plain.DevTreeSetSha256 }
Write-Result $r
"""
    out = run(arena, body, names="gitproj,topgit")
    write_config(
        arena,
        protected_patterns=[r"[\\/]node_modules($|[\\/])", r"[\\/]\.git($|[\\/])"],
        protected_paths=[str(configured / "src")],
    )
    patterned = build_project(arena["work"] / "patterned")
    write(patterned / "lib" / ".git" / "HEAD", b"ref")
    second = run(arena, body, names="configured,patterned")
    out.update({"configured": second["configured"], "patterned": second["patterned"]})
    assert out["patterned"]["hard"] == 4 + 2
    assert out["patterned"]["soft"] == len(DEV_PATHS) - 4
    assert out["patterned"]["build"].startswith("protected-descendants:")
    assert (patterned / ".env").exists()
    assert (patterned / "lib" / ".git" / "HEAD").exists()
    assert out["gitproj"]["hard"] == 0
    assert out["gitproj"]["soft"] == len(DEV_PATHS)
    assert out["gitproj"]["acceptable"] is True
    assert out["gitproj"]["build"] == "created"
    assert out["topgit"]["hard"] == 0
    assert out["topgit"]["build"].startswith("repository-needs-backup:")
    assert out["configured"]["hard"] == 4 + 2
    assert out["configured"]["soft"] == len(DEV_PATHS) - 4
    assert out["configured"]["acceptable"] is False
    assert out["configured"]["build"].startswith("denied path (ancestor-of:extra-deny)")
    assert out["matchers_only"]["soft"] == 0
    assert out["matchers_only"]["dev"] is None
    assert out["matchers_only"]["hard"] == len(DEV_PATHS) + 2
    for tree in (git_tree, top_git, configured):
        assert (tree / "node_modules" / "pkg" / "index.js").exists()


@needs_windows
def test_a_tree_changed_after_the_plan_is_refused(arena):
    victim = build_project(arena["work"] / "proj")
    age_tree(victim, 10)
    build = """
$e = Get-OwnerAcceptanceEvidence -Path $data.victim
$rule = $e.Tokens -join ' '
Write-Result @{ build = (Try-Build $rule 'good') }
"""
    assert run(arena, build, victim=victim) == {"build": "created"}
    check = """
$planFile = Join-Path $data.scratch 'good.json'
$verdict = Test-PlanItemExecutable -Plan $planFile -ItemId 'a' -SyncRoots @()
$outcome = Invoke-SafeDelete -Path $data.victim -Plan $planFile -ItemId 'a'
Write-Result ([ordered]@{ verdict = $verdict.Reason; delete = $outcome.Reason; status = $outcome.Status })
"""
    times = snapshot_times(victim)
    old = times[str(victim / ".env")]
    results = {}

    (victim / ".env").rename(victim / ".env.bak")
    restore_times(times)
    os.utime(victim / ".env.bak", ns=(old, old))
    results["secret_renamed"] = run(arena, check, victim=victim)
    (victim / ".env.bak").rename(victim / ".env")
    restore_times(times)

    write(victim / "late.pem", b"")
    restore_times(times)
    os.utime(victim / "late.pem", ns=(old, old))
    results["secret_added"] = run(arena, check, victim=victim)
    (victim / "late.pem").unlink()
    restore_times(times)

    index = victim / "node_modules" / "pkg" / "index.js"
    index.rename(index.with_name("main.js"))
    restore_times(times)
    results["dev_renamed"] = run(arena, check, victim=victim)
    index.with_name("main.js").rename(index)
    restore_times(times)

    write(victim / "node_modules" / "pkg" / "extra.js", b"")
    restore_times(times)
    os.utime(victim / "node_modules" / "pkg" / "extra.js", ns=(old, old))
    results["dev_added"] = run(arena, check, victim=victim)

    assert results["secret_renamed"] == {
        "verdict": "secrets-set-changed",
        "delete": "secrets-set-changed",
        "status": "REFUSED",
    }
    assert results["secret_added"] == {
        "verdict": "descendants-changed",
        "delete": "descendants-changed",
        "status": "REFUSED",
    }
    assert results["dev_renamed"] == {
        "verdict": "devtree-set-changed",
        "delete": "devtree-set-changed",
        "status": "REFUSED",
    }
    assert results["dev_added"] == {
        "verdict": "descendants-changed",
        "delete": "descendants-changed",
        "status": "REFUSED",
    }
    assert (victim / ".env").read_bytes() == b"SECRET=1"
    assert index.exists()


@needs_windows
def test_links_are_never_accepted_by_a_hashed_token(arena):
    victim = build_project(arena["work"] / "proj")
    target = arena["outside"] / "target"
    write(target / "keep.txt", b"keep")
    make_junction(victim / "linked", target)
    body = """
$e = Get-OwnerAcceptanceEvidence -Path $data.victim
$rule = $e.Tokens -join ' '
$r = [ordered]@{ links = $e.LinksInside; tokens = @($e.Tokens) }
$r.tokens_only = Try-Build $rule 'p1'
$r.unlinked = Try-Build ($rule + ' links-unlinked') 'p2'
Write-Result $r
"""
    out = run(arena, body, victim=victim)
    assert out["links"] == 1
    assert not any(token == "links-unlinked" for token in out["tokens"])
    assert out["tokens_only"].startswith("links-not-unlinked:")
    assert out["unlinked"] == "created"
    assert (target / "keep.txt").read_bytes() == b"keep"


IRRECOVERABLE_SCRIPT = """
$items = @(
    @{ id = 'i_none'; path = $data.f1; action = 'delete'; recovery = 'irrecoverable' },
    @{ id = 'i_token'; path = $data.f2; action = 'delete'; recovery = 'irrecoverable'; rule = 'cache irrecoverable-accepted' },
    @{ id = 'i_empty'; path = $data.empty; action = 'empty-dir-delete'; recovery = 'irrecoverable'; rule = 'irrecoverable-accepted' },
    @{ id = 'i_move'; path = $data.f3; action = 'move'; recovery = 'irrecoverable'; rule = 'irrecoverable-accepted'; destination = $data.outside },
    @{ id = 'i_docker'; path = 'image'; action = 'docker-rmi'; recovery = 'irrecoverable'; rule = 'irrecoverable-accepted'; approved_identity = ('sha256:' + ('a' * 64)) }
)
$plan = New-TestPlan -Items $items
$planFile = Join-Path $data.scratch 'plan.json'
function Verdict($id, $confirm) {
    $call = @{ Plan = $planFile; ItemId = $id; SyncRoots = @() }
    if ($null -ne $confirm) { $call.IrrecoverableConfirmedBy = $confirm }
    $v = Test-PlanItemExecutable @call
    [ordered]@{ ok = $v.Ok; reason = $v.Reason }
}
$confirm = 'owner lucas 2026-10-20'
$r = [ordered]@{}
$r.none_confirmed = Verdict 'i_none' $confirm
$r.token_unconfirmed = Verdict 'i_token' $null
$r.token_blank = Verdict 'i_token' '   '
$r.token_confirmed = Verdict 'i_token' $confirm
$r.move_confirmed = Verdict 'i_move' $confirm
$r.docker_confirmed = Verdict 'i_docker' $confirm
try { $null = Assert-PlanItemUnchanged -Plan $planFile -ItemId 'i_token' -SyncRoots @(); $r.assert_unconfirmed = 'no throw' }
catch { $r.assert_unconfirmed = $_.Exception.Message }
$r.assert_confirmed = (Assert-PlanItemUnchanged -Plan $planFile -ItemId 'i_token' -SyncRoots @() -IrrecoverableConfirmedBy $confirm).id
$r.delete_unconfirmed = Get-Outcome (Invoke-SafeDelete -Path $data.f2 -Plan $planFile -ItemId 'i_token')
$r.delete_without_log = Get-Outcome (Invoke-SafeDelete -Path $data.f2 -Plan $planFile -ItemId 'i_token' -IrrecoverableConfirmedBy $confirm)
$log = New-ExecutionLog -Root $data.logroot -RunId 'run1' -SyncRoots @()
$r.delete_none = Get-Outcome (Invoke-SafeDelete -Path $data.f1 -Plan $planFile -ItemId 'i_none' -IrrecoverableConfirmedBy $confirm -ExecutionLog $log -Lot 'lot1')
$noisy = "owner`tlucas`n2026-10-20 "
$r.delete_confirmed = Get-Outcome (Invoke-SafeDelete -Path $data.f2 -Plan $planFile -ItemId 'i_token' -IrrecoverableConfirmedBy $noisy -ExecutionLog $log -Lot 'lot1')
$r.delete_empty = Get-Outcome (Invoke-SafeDelete -Path $data.empty -Plan $planFile -ItemId 'i_empty' -IrrecoverableConfirmedBy $confirm -ExecutionLog $log -Lot 'lot1')
$r.entries = @((Read-ExecutionLog -Log $log).Entries | ForEach-Object { [ordered]@{ item = $_.plan_item_id; phase = $_.phase; status = $_.status; reason = $_.reason } })
Write-Result $r
"""


@needs_windows
def test_irrecoverable_runs_only_with_the_token_and_the_confirmation(arena):
    files = {}
    for index in (1, 2, 3):
        files[f"f{index}"] = arena["work"] / f"f{index}.bin"
        files[f"f{index}"].write_bytes(b"z" * (index * 10))
    empty = arena["work"] / "empty"
    empty.mkdir()
    out = run(arena, IRRECOVERABLE_SCRIPT, empty=empty, **files)
    assert out["none_confirmed"] == {"ok": False, "reason": "irrecoverable-not-confirmed"}
    assert out["token_unconfirmed"] == {"ok": False, "reason": "irrecoverable-not-confirmed"}
    assert out["token_blank"] == {"ok": False, "reason": "irrecoverable-not-confirmed"}
    assert out["token_confirmed"]["ok"] is True
    assert out["move_confirmed"] == {"ok": False, "reason": "irrecoverable-not-supported"}
    assert out["docker_confirmed"] == {"ok": False, "reason": "irrecoverable-not-supported"}
    assert "irrecoverable-not-confirmed" in out["assert_unconfirmed"]
    assert out["assert_confirmed"] == "i_token"
    assert out["delete_unconfirmed"] == {"status": "REFUSED", "reason": "irrecoverable-not-confirmed"}
    assert out["delete_without_log"] == {"status": "REFUSED", "reason": "log-required"}
    assert out["delete_none"] == {"status": "REFUSED", "reason": "irrecoverable-not-confirmed"}
    assert out["delete_confirmed"]["status"] == "removed"
    assert out["delete_empty"]["status"] == "removed"
    by_item = {}
    for entry in out["entries"]:
        by_item.setdefault(entry["item"], []).append(entry)
    confirmed = by_item["i_token"]
    assert [entry["phase"] for entry in confirmed] == ["attempt", "result"]
    assert confirmed[0]["reason"] == "attempt; irrecoverable-confirmed-by: ownerlucas2026-10-20"
    assert confirmed[1]["status"] == "ok"
    assert confirmed[1]["reason"] == "irrecoverable-confirmed-by: ownerlucas2026-10-20"
    refused = by_item["i_none"]
    assert refused[-1]["status"] == "refused"
    assert refused[-1]["reason"] == "irrecoverable-not-confirmed"
    assert files["f1"].exists()
    assert not files["f2"].exists()
    assert files["f3"].exists()
    assert not empty.exists()


@needs_windows
def test_stage5_and_the_plan_hash_cover_the_irrecoverable_token(arena):
    target = arena["work"] / "final.bin"
    target.write_bytes(b"f" * 64)
    body = """
$items = @(@{ id = 'i1'; path = $data.target; action = 'delete'; recovery = 'irrecoverable'; rule = 'irrecoverable-accepted' })
$frozen = 'd' * 64
$plan = New-TestPlan -Items $items -Extra @{ FrozenListSha256 = $frozen; RequireFrozenList = $true }
$planFile = Join-Path $data.scratch 'plan.json'
$token = (Test-CleanupPlan -Plan $planFile).ComputedSha256
$confirm = 'owner 2026-10-20'
$log = New-ExecutionLog -Root $data.logroot -RunId 'run1' -SyncRoots @()
$r = [ordered]@{}
$stripped = Join-Path $data.scratch 'stripped.json'
Copy-Item -LiteralPath $planFile -Destination $stripped
Set-PlanItemFields -Path $stripped -Id 'i1' -Fields @{ rule = 'cache' }
$r.stripped_token_differs = (Test-CleanupPlan -Plan $stripped).ComputedSha256 -ne $token
$r.stripped = Get-Outcome (Invoke-SafeDelete -Path $data.target -Plan $stripped -ItemId 'i1' -Stage5 -ExpectedPlanSha256 $token -CurrentFrozenListSha256 $frozen -IrrecoverableConfirmedBy $confirm -ExecutionLog $log -Lot 's1')
$stripped_own = (Test-CleanupPlan -Plan $stripped).ComputedSha256
$r.stripped_own_token = Get-Outcome (Invoke-SafeDelete -Path $data.target -Plan $stripped -ItemId 'i1' -Stage5 -ExpectedPlanSha256 $stripped_own -CurrentFrozenListSha256 $frozen -IrrecoverableConfirmedBy $confirm -ExecutionLog $log -Lot 's2')
$edited = Join-Path $data.scratch 'edited.json'
$text = (Get-Content -Raw -LiteralPath $planFile).Replace('"irrecoverable-accepted"', '"irrecoverable-acceptex"')
[System.IO.File]::WriteAllText($edited, $text, (New-Object System.Text.UTF8Encoding($false)))
$r.edited = Get-Outcome (Invoke-SafeDelete -Path $data.target -Plan $edited -ItemId 'i1' -Stage5 -ExpectedPlanSha256 $token -CurrentFrozenListSha256 $frozen -IrrecoverableConfirmedBy $confirm -ExecutionLog $log -Lot 's3')
$r.no_token = Get-Outcome (Invoke-SafeDelete -Path $data.target -Plan $planFile -ItemId 'i1' -Stage5 -CurrentFrozenListSha256 $frozen -IrrecoverableConfirmedBy $confirm -ExecutionLog $log -Lot 's4')
$r.unconfirmed = Get-Outcome (Invoke-SafeDelete -Path $data.target -Plan $planFile -ItemId 'i1' -Stage5 -ExpectedPlanSha256 $token -CurrentFrozenListSha256 $frozen -ExecutionLog $log -Lot 's5')
$r.final = Get-Outcome (Invoke-SafeDelete -Path $data.target -Plan $planFile -ItemId 'i1' -Stage5 -ExpectedPlanSha256 $token -CurrentFrozenListSha256 $frozen -IrrecoverableConfirmedBy $confirm -ExecutionLog $log -Lot 's6')
Write-Result $r
"""
    out = run(arena, body, target=target)
    assert out["stripped_token_differs"] is True
    assert out["stripped"] == {"status": "REFUSED", "reason": "plan-sha-mismatch"}
    assert out["stripped_own_token"] == {"status": "REFUSED", "reason": "irrecoverable-not-confirmed"}
    assert out["edited"] == {"status": "REFUSED", "reason": "plan-hash-mismatch"}
    assert out["no_token"] == {"status": "REFUSED", "reason": "plan-sha-required"}
    assert out["unconfirmed"] == {"status": "REFUSED", "reason": "irrecoverable-not-confirmed"}
    assert out["final"]["status"] == "removed"
    assert not target.exists()


SNAPSHOT_LIMIT_SCRIPT = """
$cases = [ordered]@{
    unset = '{}'
    small = '{"snapshot_max_entries": 1000}'
    enough = '{"snapshot_max_entries": 2000}'
    ceiling = '{"snapshot_max_entries": 1000000}'
    old_ceiling = '{"snapshot_max_entries": 5000000}'
    text = '{"snapshot_max_entries": "1000"}'
    fraction = '{"snapshot_max_entries": 1000.5}'
    integral_double = '{"snapshot_max_entries": 1000.0}'
    flag = '{"snapshot_max_entries": true}'
    below = '{"snapshot_max_entries": 999}'
    above = '{"snapshot_max_entries": 5000001}'
    nothing = '{"snapshot_max_entries": null}'
}
$r = [ordered]@{}
foreach ($name in $cases.Keys) {
    [System.IO.File]::WriteAllText($data.config_file, $cases[$name], (New-Object System.Text.UTF8Encoding($false)))
    $null = Import-MaintenanceConfig -Path $data.config_file
    $snapshot = Get-PathSnapshot -Path $data.victim
    $r[$name] = [ordered]@{ limit = (Get-SnapshotMaxEntries); state = $snapshot.State }
}
[System.IO.File]::WriteAllText($data.config_file, '{"snapshot_max_entries": 1000}', (New-Object System.Text.UTF8Encoding($false)))
$null = Import-MaintenanceConfig -Path $data.config_file
$evidence = Get-OwnerAcceptanceEvidence -Path $data.victim
$r.evidence = [ordered]@{ complete = $evidence.Complete; truncated = $evidence.Truncated; tokens = @($evidence.Tokens).Count }
$r.build = Try-Build $null 'small'
Write-Result $r
"""


@pytest.mark.parametrize("shell", SHELLS)
def test_snapshot_max_entries_is_read_from_config_and_validated(shell, arena):
    victim = arena["work"] / "big"
    victim.mkdir()
    for index in range(1050):
        (victim / f"f{index:04d}.txt").write_bytes(b"")
    write(victim / ".env", b"s")
    out = run(arena, SNAPSHOT_LIMIT_SCRIPT, shell=shell, victim=victim)
    expected = {
        "unset": (200000, "present"),
        "small": (1000, "unknown"),
        "enough": (2000, "present"),
        "ceiling": (1000000, "present"),
        "old_ceiling": (200000, "present"),
        "text": (200000, "present"),
        "fraction": (200000, "present"),
        "integral_double": (200000, "present"),
        "flag": (200000, "present"),
        "below": (200000, "present"),
        "above": (200000, "present"),
        "nothing": (200000, "present"),
    }
    for name, (limit, state) in expected.items():
        assert (out[name]["limit"], out[name]["state"]) == (limit, state), name
    assert out["evidence"] == {"complete": False, "truncated": True, "tokens": 0}
    assert "not present or not verifiable (unknown)" in out["build"]
    assert (victim / ".env").exists()


@needs_windows
def test_the_acceptance_set_ceiling_makes_the_tree_unverifiable(arena):
    victim = build_project(arena["work"] / "proj")
    body = """
$script:AcceptanceSetCeiling = 2
$snapshot = Get-PathSnapshot -Path $data.victim
$evidence = Get-OwnerAcceptanceEvidence -Path $data.victim
$profile = Get-TreeProfile -Path $data.victim
Write-Result ([ordered]@{
    state = $snapshot.State; complete = $evidence.Complete; tokens = @($evidence.Tokens).Count
    truncated = $profile.Truncated; unverifiable = $profile.Unverifiable
})
"""
    out = run(arena, body, victim=victim)
    assert out["state"] == "unknown"
    assert out["complete"] is False
    assert out["tokens"] == 0
    assert out["truncated"] is True
    assert out["unverifiable"] >= 1


def extended(path: Path) -> str:
    return "\\\\?\\" + str(path)


@needs_windows
def test_hard_protections_under_a_secret_shaped_folder_stay_hard(arena):
    victim = arena["work"] / "proj"
    write(victim / "src" / "a.py")
    write(victim / "credentials-service" / ".git" / "HEAD", b"ref: refs/heads/main")
    write(victim / "credentials-service" / ".git" / "objects" / "ab" / "cdef", b"obj")
    write(victim / "credentials-service" / "README.md")
    write(victim / ".ssh" / "keepme" / "important.txt")
    write(victim / ".aws" / "pinned-notes" / "n.txt")
    write_config(
        arena,
        protected_patterns=[r"[\\/]keepme($|[\\/])"],
        protected_paths=[str(victim / ".aws" / "pinned*")],
    )
    body = """
$e = Get-OwnerAcceptanceEvidence -Path $data.victim
$r = [ordered]@{ hard = $e.ProtectedHardCount; acceptable = $e.Acceptable; secret_paths = @($e.SecretPaths); secret_shaped = $e.SecretShaped; git_paths = @($e.GitDirPaths) }
$r.build = Try-Build ($e.Tokens -join ' ') 'p1'
Write-Result $r
"""
    out = run(arena, body, victim=victim)
    assert out["hard"] == 4
    assert out["acceptable"] is False
    assert out["git_paths"] == ["credentials-service\\.git"]
    assert sorted(out["secret_paths"]) == sorted(
        [
            ".aws",
            ".ssh",
            "credentials-service",
            "credentials-service\\README.md",
            "credentials-service\\.git\\HEAD",
            "credentials-service\\.git\\objects",
            "credentials-service\\.git\\objects\\ab",
            "credentials-service\\.git\\objects\\ab\\cdef",
        ]
    )
    assert out["secret_shaped"] == 13
    assert out["build"].startswith("protected-descendants:")
    assert (victim / "credentials-service" / ".git" / "HEAD").exists()
    assert (victim / ".ssh" / "keepme" / "important.txt").exists()
    assert (victim / ".aws" / "pinned-notes" / "n.txt").exists()


@needs_windows
def test_unsafe_names_inside_a_secret_folder_are_hard(arena):
    victim = arena["work"] / "proj"
    write(victim / "src" / "a.py")
    write(victim / ".ssh" / "known_hosts")
    with open(extended(victim / ".env."), "wb") as handle:
        handle.write(b"trailing-dot secret")
    with open(extended(victim / ".ssh" / "id_rsa "), "wb") as handle:
        handle.write(b"trailing-space secret")
    plain = arena["work"] / "plain"
    write(plain / "src" / "a.py")
    with open(extended(plain / "src" / "plain."), "wb") as handle:
        handle.write(b"trailing-dot")
    body = """
$e = Get-OwnerAcceptanceEvidence -Path $data.victim
$p = Get-OwnerAcceptanceEvidence -Path $data.plain
Write-Result ([ordered]@{
    secret_paths = @($e.SecretPaths); hard = $e.ProtectedHardCount; acceptable = $e.Acceptable
    build = (Try-Build ($e.Tokens -join ' ') 'p1')
    plain_hard = $p.ProtectedHardCount; plain_acceptable = $p.Acceptable
})
"""
    out = run(arena, body, victim=victim, plain=plain)
    assert sorted(out["secret_paths"]) == [".ssh", ".ssh\\known_hosts"]
    assert out["hard"] == 2
    assert out["acceptable"] is False
    assert out["build"].startswith("protected-descendants:")
    assert (out["plain_hard"], out["plain_acceptable"]) == (1, False)
    assert os.path.exists(extended(victim / ".env."))
    assert os.path.exists(extended(victim / ".ssh" / "id_rsa "))


TOCTOU_SCRIPT = """
$e = Get-OwnerAcceptanceEvidence -Path $data.victim
$null = Try-Build ($e.Tokens -join ' ') 'good'
$planFile = Join-Path $data.scratch 'good.json'
$global:InjectDir = $data.victim
$global:InjectKind = $data.kind
$global:Outside = $data.outside
function Write-ExecutionIntent {
    param([Parameter(Mandatory)]$Intent)
    Add-ExecutionLogEntry -Log $Intent.Log -Lot $Intent.Lot -Action $Intent.Action -Path $Intent.Path -Bytes $Intent.Bytes -Backup $Intent.Backup -Status unknown -Reason ([string]$Intent.Reason) -PlanItemId $Intent.PlanItemId -AttemptId $Intent.AttemptId -Phase attempt -PlanSha256 ([string]$Intent.PlanSha256) | Out-Null
    $Intent.Written = $true
    switch ($global:InjectKind) {
        'secret' { [System.IO.File]::WriteAllText((Join-Path $global:InjectDir 'zz\\id_rsa.pem'), 'late key') }
        'git' { [void][System.IO.Directory]::CreateDirectory((Join-Path $global:InjectDir 'zz\\newrepo\\.git')) }
        'dev' { [System.IO.File]::WriteAllText((Join-Path $global:InjectDir 'node_modules\\pkg\\late.js'), 'late') }
        'link' { $null = cmd /c mklink /J (Join-Path $global:InjectDir 'zz\\linked') $global:Outside }
        default { }
    }
}
$log = New-ExecutionLog -Root $data.logroot -RunId 'run1' -SyncRoots @()
Write-Result (Get-Outcome (Invoke-SafeDelete -Path $data.victim -Plan $planFile -ItemId 'a' -ExecutionLog $log -Lot 'lot1'))
"""


@needs_windows
@pytest.mark.parametrize("kind", ["secret", "git", "dev", "link", "none"])
def test_a_tree_changed_after_the_last_check_is_not_deleted(arena, kind):
    victim = build_project(arena["work"] / "proj")
    (victim / "zz").mkdir()
    target = arena["outside"] / "target"
    write(target / "keep.txt", b"keep")
    out = run(arena, TOCTOU_SCRIPT, victim=victim, kind=kind)
    assert (target / "keep.txt").read_bytes() == b"keep"
    if kind == "none":
        assert out["status"] == "removed"
        assert not victim.exists()
        return
    assert out == {"status": "LEFT", "reason": "tree-changed"}
    assert (victim / ".env").read_bytes() == b"SECRET=1"
    assert (victim / "node_modules" / "pkg" / "index.js").exists()
    assert (victim / "src" / "main.py").exists()
    if kind == "link":
        os.rmdir(victim / "zz" / "linked")


CONFIRMER_SCRIPT = """
$cases = [ordered]@{
    ctrl = [string][char]1
    zwsp = [string][char]0x200B
    two = ' a' + [char]0x200B + 'b '
    long = ('A' * 121)
    max = ('B' * 120)
    json = "owner`n{""status"":""ok""}"
}
$items = @()
foreach ($k in $cases.Keys) { $items += @{ id = $k; path = (Join-Path $data.work $k); action = 'delete'; recovery = 'irrecoverable'; rule = 'irrecoverable-accepted' } }
$null = New-TestPlan -Items $items
$planFile = Join-Path $data.scratch 'plan.json'
$log = New-ExecutionLog -Root $data.logroot -RunId 'run1' -SyncRoots @()
$r = [ordered]@{}
foreach ($k in $cases.Keys) {
    $r[$k] = Get-Outcome (Invoke-SafeDelete -Path (Join-Path $data.work $k) -Plan $planFile -ItemId $k -ExecutionLog $log -Lot ('lot-' + $k) -IrrecoverableConfirmedBy $cases[$k])
}
$r.entries = @((Read-ExecutionLog -Log $log).Entries | ForEach-Object { [ordered]@{ item = $_.plan_item_id; phase = $_.phase; reason = $_.reason } })
Write-Result $r
"""


@needs_windows
def test_the_confirmation_is_sanitized_bounded_and_logged_only_when_it_runs(arena):
    names = ["ctrl", "zwsp", "two", "long", "max", "json"]
    for name in names:
        write(arena["work"] / name / "f.txt")
    out = run(arena, CONFIRMER_SCRIPT)
    assert out["ctrl"] == {"status": "REFUSED", "reason": "irrecoverable-not-confirmed"}
    assert out["zwsp"] == {"status": "REFUSED", "reason": "irrecoverable-not-confirmed"}
    assert out["two"] == {"status": "REFUSED", "reason": "irrecoverable-confirmer-invalid"}
    assert out["long"] == {"status": "REFUSED", "reason": "irrecoverable-confirmer-invalid"}
    assert out["max"]["status"] == "removed"
    assert out["json"]["status"] == "removed"
    by_item: dict[str, list[dict]] = {}
    for entry in out["entries"]:
        by_item.setdefault(entry["item"], []).append(entry)
    for name in ("ctrl", "zwsp", "two", "long"):
        assert all("confirmed-by" not in (entry["reason"] or "") for entry in by_item[name]), name
        assert (arena["work"] / name / "f.txt").exists()
    assert by_item["json"][0]["reason"] == 'attempt; irrecoverable-confirmed-by: owner{"status":"ok"}'
    assert by_item["max"][1]["reason"] == "irrecoverable-confirmed-by: " + "B" * 120


BUDGET_SCRIPT = """
$cases = [ordered]@{
    unset = '{}'
    low = '{"snapshot_budget_seconds": 10}'
    high = '{"snapshot_budget_seconds": 7200}'
    fraction = '{"snapshot_budget_seconds": 30.5}'
    below = '{"snapshot_budget_seconds": 9}'
    above = '{"snapshot_budget_seconds": 7201}'
    text = '{"snapshot_budget_seconds": "60"}'
    flag = '{"snapshot_budget_seconds": true}'
}
$r = [ordered]@{}
foreach ($name in $cases.Keys) {
    [System.IO.File]::WriteAllText($data.config_file, $cases[$name], (New-Object System.Text.UTF8Encoding($false)))
    $null = Import-MaintenanceConfig -Path $data.config_file
    $r[$name] = Get-SnapshotBudgetSeconds
}
$profile = Get-TreeProfile -Path $data.victim -BudgetSeconds 0.000001
$r.profile = [ordered]@{ reason = $profile.Reason; truncated = $profile.Truncated; unverifiable = $profile.Unverifiable }
$script:SnapshotBudgetFloor = 0
[System.IO.File]::WriteAllText($data.config_file, '{"snapshot_budget_seconds": 0.000001}', (New-Object System.Text.UTF8Encoding($false)))
$null = Import-MaintenanceConfig -Path $data.config_file
$r.snapshot = (Get-PathSnapshot -Path $data.victim).State
$r.evidence_complete = (Get-OwnerAcceptanceEvidence -Path $data.victim).Complete
Write-Result $r
"""


@pytest.mark.parametrize("shell", SHELLS)
def test_the_snapshot_walk_has_a_wall_clock_budget(shell, arena):
    victim = build_project(arena["work"] / "proj")
    out = run(arena, BUDGET_SCRIPT, shell=shell, victim=victim)
    assert (out["unset"], out["low"], out["high"], out["fraction"]) == (600, 10, 7200, 30.5)
    assert (out["below"], out["above"], out["text"], out["flag"]) == (600, 600, 600, 600)
    assert out["profile"]["reason"] == "budget-exceeded"
    assert out["profile"]["truncated"] is True
    assert out["profile"]["unverifiable"] >= 1
    assert out["snapshot"] == "unknown"
    assert out["evidence_complete"] is False


@needs_windows
def test_soft_classification_fails_closed(arena):
    victim = arena["work"] / "proj"
    write(victim / "src" / "a.py")
    write(victim / "node_modules" / "pkg" / "index.js")
    write(victim / "node_modules" / "dep" / ".git" / "HEAD")
    write(victim / "node_modules" / ".bin" / ".env")
    body = """
$e = Get-OwnerAcceptanceEvidence -Path $data.victim
$r = [ordered]@{ hard = $e.ProtectedHardCount; dev = $e.DevTreeCount; git = @($e.GitDirPaths); secret = @($e.SecretPaths); acceptable = $e.Acceptable }
$script:GitDescendantMatcherProvider = { throw 'boom' }
$t = Get-TreeProfile -Path $data.victim
$r.git_matcher_failure = [ordered]@{ reason = $t.Reason; unverifiable = $t.Unverifiable }
$script:GitDescendantMatcherProvider = { @() }
$t = Get-TreeProfile -Path $data.victim
$r.git_matcher_missing = [ordered]@{ hard = $t.ProtectedHardCount; git = $t.GitDirCount }
$script:SoftDescendantMatcherProvider = { throw 'boom' }
$t = Get-TreeProfile -Path $data.victim
$r.matcher_failure = [ordered]@{ reason = $t.Reason; unverifiable = $t.Unverifiable }
Write-Result $r
"""
    out = run(arena, body, victim=victim)
    assert out["hard"] == 0
    assert out["dev"] == 5
    assert sorted(out["git"]) == ["node_modules\\dep\\.git", "node_modules\\dep\\.git\\HEAD"]
    assert out["secret"] == ["node_modules\\.bin\\.env"]
    assert out["acceptable"] is True
    assert out["git_matcher_failure"] == {"reason": "matchers-unavailable", "unverifiable": 1}
    assert out["git_matcher_missing"] == {"hard": 2, "git": 0}
    assert out["matcher_failure"] == {"reason": "matchers-unavailable", "unverifiable": 1}


@needs_windows
def test_the_in_use_probe_walks_as_far_as_the_snapshot(arena):
    victim = arena["work"] / "big"
    victim.mkdir()
    for index in range(1100):
        (victim / f"f{index:04d}.txt").write_bytes(b"")
    body = """
$script:InUseProbeMaxEntries = 10
$r = [ordered]@{}
foreach ($limit in 1000, 2000) {
    [System.IO.File]::WriteAllText($data.config_file, ('{"snapshot_max_entries": ' + $limit + '}'), (New-Object System.Text.UTF8Encoding($false)))
    $null = Import-MaintenanceConfig -Path $data.config_file
    $p = Get-PathFileProbe -Path $data.victim -MaxFiles 5000 -BudgetSeconds 120
    $r[[string]$limit] = [ordered]@{ complete = $p.Complete; reason = $p.Reason }
}
Write-Result $r
"""
    out = run(arena, body, victim=victim)
    assert out["1000"] == {"complete": False, "reason": "probe-entries-limit"}
    assert out["2000"] == {"complete": True, "reason": None}


GIT_PATHS = [
    "clone1\\.git",
    "clone1\\.git\\HEAD",
    "clone1\\.git\\objects",
    "clone1\\.git\\objects\\x",
    "wt\\.git",
]


def build_cache(root: Path) -> Path:
    write(root / "src" / "a.py")
    write(root / "clone1" / ".git" / "HEAD", b"ref: refs/heads/main")
    write(root / "clone1" / ".git" / "objects" / "x", b"obj")
    write(root / "clone1" / "src.py")
    write(root / "wt" / ".git", b"gitdir: C:/elsewhere/.git/worktrees/wt")
    write(root / "wt" / "file.txt")
    return root


@needs_windows
def test_nested_git_entries_need_their_own_bound_token(arena):
    victim = build_cache(arena["work"] / "cache")
    body = """
$e = Get-OwnerAcceptanceEvidence -Path $data.victim
$gitToken = Get-Token $e 'gitdirs-accepted'
$r = [ordered]@{
    git_paths = @($e.GitDirPaths); git_count = $e.GitDirCount; git = $e.GitDirSetSha256; hard = $e.ProtectedHardCount
    acceptable = $e.Acceptable; root_repo = $e.RootIsRepository; tokens = @($e.Tokens)
}
$r.none = Try-Build $null 'p0'
$r.wrong = Try-Build ('gitdirs-accepted:' + ('0' * 64)) 'p1'
$r.other_token = Try-Build ('devtree-accepted:' + $e.GitDirSetSha256) 'p2'
$r.good = Try-Build $gitToken 'good'
$log = New-ExecutionLog -Root $data.logroot -RunId 'run1' -SyncRoots @()
$r.delete = Get-Outcome (Invoke-SafeDelete -Path $data.victim -Plan (Join-Path $data.scratch 'good.json') -ItemId 'a' -ExecutionLog $log -Lot 'lot1')
Write-Result $r
"""
    out = run(arena, body, victim=victim)
    assert sorted(out["git_paths"]) == sorted(GIT_PATHS)
    assert out["git_count"] == len(GIT_PATHS)
    assert out["git"] == set_sha(GIT_PATHS)
    assert out["hard"] == 0
    assert out["acceptable"] is True
    assert out["root_repo"] is False
    assert out["tokens"] == ["gitdirs-accepted:" + set_sha(GIT_PATHS)]
    assert out["none"].startswith("protected-descendants:")
    assert out["wrong"].startswith("gitdirs-set-changed:")
    assert out["other_token"].startswith("devtree-set-changed:")
    assert out["good"] == "created"
    assert out["delete"]["status"] == "removed"
    assert not victim.exists()


@needs_windows
@pytest.mark.parametrize("pointer", [False, True])
def test_a_repository_root_needs_a_backup_value(arena, pointer):
    victim = arena["work"] / "repo"
    if pointer:
        write(victim / ".git", b"gitdir: C:/elsewhere/.git/worktrees/repo")
    else:
        write(victim / ".git" / "HEAD", b"ref: refs/heads/main")
    write(victim / "a.txt")
    body = """
$e = Get-OwnerAcceptanceEvidence -Path $data.victim
$rule = $e.Tokens -join ' '
function Build-WithBackup($Backup, $Name) {
    $item = @{ id = 'a'; path = $data.victim; action = 'delete'; recovery = 'recoverable'; rule = $rule }
    if ($null -ne $Backup) { $item.backup = $Backup }
    try { New-TestPlan -Items @($item) -Name $Name | Out-Null; 'created' } catch { $_.Exception.Message }
}
$r = [ordered]@{ root_repo = $e.RootIsRepository; acceptable = $e.Acceptable }
$r.no_backup = Build-WithBackup $null 'p0'
$r.blank = Build-WithBackup '  ' 'p1'
$r.none_word = Build-WithBackup 'None' 'p2'
$r.with_backup = Build-WithBackup 'bundle: <cold-storage>/repo.bundle' 'good'
$planFile = Join-Path $data.scratch 'good.json'
$r.verdict = (Test-PlanItemExecutable -Plan $planFile -ItemId 'a' -SyncRoots @()).Ok
$forged = Join-Path $data.scratch 'forged.json'
Copy-Item -LiteralPath $planFile -Destination $forged
Set-PlanItemFields -Path $forged -Id 'a' -Fields @{ backup = $null }
$r.forged = (Test-PlanItemExecutable -Plan $forged -ItemId 'a' -SyncRoots @()).Reason
$r.forged_delete = Get-Outcome (Invoke-SafeDelete -Path $data.victim -Plan $forged -ItemId 'a')
$log = New-ExecutionLog -Root $data.logroot -RunId 'run1' -SyncRoots @()
$r.delete = Get-Outcome (Invoke-SafeDelete -Path $data.victim -Plan $planFile -ItemId 'a' -ExecutionLog $log -Lot 'lot1')
Write-Result $r
"""
    out = run(arena, body, victim=victim)
    assert out["root_repo"] is True
    assert out["acceptable"] is True
    assert out["no_backup"].startswith("repository-needs-backup:")
    assert out["blank"].startswith("repository-needs-backup:")
    assert out["none_word"].startswith("repository-needs-backup:")
    assert out["with_backup"] == "created"
    assert out["verdict"] is True
    assert out["forged"] == "repository-needs-backup"
    assert out["forged_delete"] == {"status": "REFUSED", "reason": "repository-needs-backup"}
    assert out["delete"]["status"] == "removed"
    assert not victim.exists()


@needs_windows
def test_git_entries_changed_after_the_plan_are_refused(arena):
    victim = build_cache(arena["work"] / "cache")
    age_tree(victim, 10)
    build = """
$e = Get-OwnerAcceptanceEvidence -Path $data.victim
Write-Result @{ build = (Try-Build ($e.Tokens -join ' ') 'good') }
"""
    assert run(arena, build, victim=victim) == {"build": "created"}
    check = """
$planFile = Join-Path $data.scratch 'good.json'
$verdict = Test-PlanItemExecutable -Plan $planFile -ItemId 'a' -SyncRoots @()
Write-Result ([ordered]@{ verdict = $verdict.Reason })
"""
    times = snapshot_times(victim)
    old = times[str(victim / "clone1" / ".git" / "HEAD")]
    results = {}
    obj = victim / "clone1" / ".git" / "objects" / "x"
    obj.rename(obj.with_name("y"))
    restore_times(times)
    os.utime(obj.with_name("y"), ns=(old, old))
    results["renamed"] = run(arena, check, victim=victim)
    obj.with_name("y").rename(obj)
    restore_times(times)
    results["restored"] = run(arena, check, victim=victim)
    write(victim / "clone2" / ".git", b"")
    restore_times(times)
    os.utime(victim / "clone2" / ".git", ns=(old, old))
    os.utime(victim / "clone2", ns=(old, old))
    results["added"] = run(arena, check, victim=victim)
    assert results["renamed"] == {"verdict": "gitdirs-set-changed"}
    assert results["restored"] == {"verdict": ""}
    assert results["added"] == {"verdict": "descendants-changed"}
    assert (victim / "clone1" / ".git" / "HEAD").exists()


@needs_windows
def test_a_new_git_entry_during_the_delete_stops_it(arena):
    victim = build_cache(arena["work"] / "cache")
    (victim / "zz").mkdir()
    body = """
$e = Get-OwnerAcceptanceEvidence -Path $data.victim
$null = Try-Build ($e.Tokens -join ' ') 'good'
$global:InjectDir = $data.victim
function Write-ExecutionIntent {
    param([Parameter(Mandatory)]$Intent)
    Add-ExecutionLogEntry -Log $Intent.Log -Lot $Intent.Lot -Action $Intent.Action -Path $Intent.Path -Bytes $Intent.Bytes -Backup $Intent.Backup -Status unknown -Reason ([string]$Intent.Reason) -PlanItemId $Intent.PlanItemId -AttemptId $Intent.AttemptId -Phase attempt -PlanSha256 ([string]$Intent.PlanSha256) | Out-Null
    $Intent.Written = $true
    [System.IO.File]::WriteAllText((Join-Path $global:InjectDir 'zz\\.git'), 'gitdir: late')
}
$log = New-ExecutionLog -Root $data.logroot -RunId 'run1' -SyncRoots @()
Write-Result (Get-Outcome (Invoke-SafeDelete -Path $data.victim -Plan (Join-Path $data.scratch 'good.json') -ItemId 'a' -ExecutionLog $log -Lot 'lot1'))
"""
    out = run(arena, body, victim=victim)
    assert out == {"status": "LEFT", "reason": "tree-changed"}
    assert (victim / "clone1" / ".git" / "HEAD").exists()
    assert (victim / "zz" / ".git").exists()


BACKUP_SCRIPT = """
$e = Get-OwnerAcceptanceEvidence -Path $data.victim
$rule = $e.Tokens -join ' '
function B($Backup, $Name) {
    $item = @{ id = 'a'; path = $data.victim; action = 'delete'; recovery = 'recoverable'; rule = $rule }
    if ($null -ne $Backup) { $item.backup = $Backup }
    try { New-TestPlan -Items @($item) -Name $Name | Out-Null; 'created' } catch { $_.Exception.Message }
}
$r = [ordered]@{ root_repo = $e.RootIsRepository }
$r.zwsp = B ([string][char]0x200B) 'n0'
$r.none_dot = B 'none.' 'n1'
$r.no = B 'no' 'n2'
$r.false_bool = B $false 'n3'
$r.zero = B 0 'n4'
$r.arr = B @('none', 'none') 'n5'
$r.nbsp = B ([string][char]0x00A0) 'n6'
$r.upper = B ' NONE ' 'n7'
$r.tab_none = B ("`tnone`r`n") 'n8'
$r.null_text = B 'null' 'n9'
$r.nil = B 'nil' 'n10'
$r.false_text = B 'False!' 'n11'
$r.zero_text = B '0' 'n12'
$r.na = B 'N/A' 'n13'
$r.short = B ('a' + [char]0x200B + 'b') 'n14'
$r.long = B ('x' * 201) 'n15'
$r.max = B ('x' * 200) 'n16'
$r.good = B 'bundle <cold-storage>/repo.bundle' 'n17'
Write-Result $r
"""


@needs_windows
def test_meaningless_backup_values_are_refused(arena):
    victim = arena["work"] / "repo"
    write(victim / ".git" / "HEAD", b"ref")
    write(victim / "a.txt")
    out = run(arena, BACKUP_SCRIPT, victim=victim)
    assert out.pop("root_repo") is True
    assert out.pop("max") == "created"
    assert out.pop("good") == "created"
    for name, value in out.items():
        assert value.startswith("repository-needs-backup:"), name
    assert victim.exists()


def make_layout(path: Path) -> None:
    write(path / "HEAD", b"ref: refs/heads/main")
    (path / "objects" / "pack").mkdir(parents=True)
    (path / "refs" / "heads").mkdir(parents=True)


@needs_windows
def test_bare_and_separate_git_dir_layouts_are_git_entries(arena):
    victim = arena["work"] / "barecache"
    make_layout(victim / "proj.git")
    make_layout(victim / "meta")
    write(victim / "wt" / ".git", b"gitdir: ../meta")
    write(victim / "wt" / "file.txt")
    bare_root = arena["work"] / "bareroot.git"
    make_layout(bare_root)
    body = """
$r = [ordered]@{}
foreach ($name in @('barecache', 'bareroot.git')) {
    $path = Join-Path $data.work $name
    $e = Get-OwnerAcceptanceEvidence -Path $path
    $r[$name] = [ordered]@{
        git = @($e.GitDirPaths); hard = $e.ProtectedHardCount; root_repo = $e.RootIsRepository; tokens = @($e.Tokens)
        none = Try-Build $null ($name + '-none') $path
        build = Try-Build ($e.Tokens -join ' ') ($name + '-good') $path
    }
}
$item = @{ id = 'a'; path = (Join-Path $data.work 'bareroot.git'); action = 'delete'; recovery = 'recoverable'; rule = ($r['bareroot.git'].tokens -join ' '); backup = 'zip <cold-storage>/bareroot.zip' }
$null = New-TestPlan -Items @($item) -Name 'bare-backup'
$global:InjectDir = $data.victim
function Write-ExecutionIntent {
    param([Parameter(Mandatory)]$Intent)
    Add-ExecutionLogEntry -Log $Intent.Log -Lot $Intent.Lot -Action $Intent.Action -Path $Intent.Path -Bytes $Intent.Bytes -Backup $Intent.Backup -Status unknown -Reason ([string]$Intent.Reason) -PlanItemId $Intent.PlanItemId -AttemptId $Intent.AttemptId -Phase attempt -PlanSha256 ([string]$Intent.PlanSha256) | Out-Null
    $Intent.Written = $true
    foreach ($part in 'late\\HEAD', 'late\\objects\\x', 'late\\refs\\y') {
        $target = Join-Path $global:InjectDir $part
        [void][System.IO.Directory]::CreateDirectory([System.IO.Path]::GetDirectoryName($target))
        [System.IO.File]::WriteAllText($target, 'x')
    }
}
$log = New-ExecutionLog -Root $data.logroot -RunId 'run1' -SyncRoots @()
$r.late_repo = Get-Outcome (Invoke-SafeDelete -Path $data.victim -Plan (Join-Path $data.scratch 'barecache-good.json') -ItemId 'a' -ExecutionLog $log -Lot 'lot1')
Write-Result $r
"""
    out = run(arena, body, victim=victim)
    cache = out["barecache"]
    assert sorted(cache["git"]) == sorted(
        [
            "proj.git",
            "proj.git\\HEAD",
            "proj.git\\objects",
            "proj.git\\objects\\pack",
            "proj.git\\refs",
            "proj.git\\refs\\heads",
            "meta",
            "meta\\HEAD",
            "meta\\objects",
            "meta\\objects\\pack",
            "meta\\refs",
            "meta\\refs\\heads",
            "wt\\.git",
        ]
    )
    assert cache["hard"] == 0
    assert cache["root_repo"] is False
    assert cache["none"].startswith("protected-descendants:")
    assert cache["build"] == "created"
    bare = out["bareroot.git"]
    assert bare["root_repo"] is True
    assert sorted(bare["git"]) == ["HEAD", "objects", "objects\\pack", "refs", "refs\\heads"]
    assert bare["none"].startswith("protected-descendants:")
    assert bare["build"].startswith("repository-needs-backup:")
    assert out["late_repo"] == {"status": "LEFT", "reason": "tree-changed"}
    assert (victim / "proj.git" / "HEAD").exists()
    assert (victim / "late" / "HEAD").exists()


@needs_windows
def test_a_git_junction_is_a_link_not_a_git_entry(arena):
    target = arena["outside"] / "realgit"
    make_layout(target)
    victim = arena["work"] / "junc"
    write(victim / "a.txt")
    make_junction(victim / ".git", target)
    body = """
$e = Get-OwnerAcceptanceEvidence -Path $data.victim
Write-Result ([ordered]@{
    git = @($e.GitDirPaths); links = $e.LinksInside; root_repo = $e.RootIsRepository; tokens = @($e.Tokens)
    plain = (Try-Build $null 'p0'); unlinked = (Try-Build 'links-unlinked' 'p1')
})
"""
    out = run(arena, body, victim=victim)
    assert out["git"] == []
    assert out["links"] == 1
    assert out["root_repo"] is False
    assert out["tokens"] == []
    assert out["plain"].startswith("links-not-unlinked:")
    assert out["unlinked"] == "created"
    assert (target / "HEAD").exists()
    os.rmdir(victim / ".git")
