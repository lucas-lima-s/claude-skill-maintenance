# ruff: noqa: E501
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"

HAS_PWSH = shutil.which("pwsh") is not None
HAS_WINDOWS_POWERSHELL = shutil.which("powershell") is not None
WINDOWS = sys.platform == "win32"

needs_pwsh = pytest.mark.skipif(not HAS_PWSH, reason="pwsh is not installed")
needs_windows = pytest.mark.skipif(not (HAS_PWSH and WINDOWS), reason="needs pwsh on Windows")
needs_windows_powershell = pytest.mark.skipif(
    not (HAS_WINDOWS_POWERSHELL and WINDOWS), reason="Windows PowerShell 5.1 is not available"
)

OFFLINE_ATTRIBUTE = 0x1000

PRELUDE = """$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$data = Get-Content -Raw -LiteralPath $env:ROBUST_DATA -Encoding UTF8 | ConvertFrom-Json
. (Join-Path $env:ROBUST_SCRIPTS 'cleanup_helpers.ps1')
$script:MaintenanceConfigPath = $data.config_file
$script:UninstallProvider = { @() }
$script:ServiceProvider = { @() }
$script:ProcessProvider = { @() }
$script:InUseProvider = { [pscustomobject]@{ Complete = $true; Reason = $null; Lockers = @(); Skipped = 0 } }
$fixedTime = [datetime]::SpecifyKind([datetime]'2026-10-20T10:00:00', [System.DateTimeKind]::Utc)
$clock = { $fixedTime }
$differentVolume = { param($a, $b) $false }
$script:ExecutionLogRequirement = $false
$script:HashLog = New-Object 'System.Collections.Generic.List[string]'
$script:QuarantineHashProvider = { param($p) $script:HashLog.Add($p); [MaintNative]::Sha256($p) }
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
    param([object[]]$Items)
    $approved = @($Items | ForEach-Object { Add-Approval $_ })
    $hashes = Get-CurrentProvenanceHashes -ConfigPath $data.config_file -CatalogPath $data.catalog_file
    New-CleanupPlan -Path $data.plan_file -Items $approved -Force -CreatedUtc $fixedTime -CodeSha256 $hashes.code -ConfigSha256 $hashes.config -CatalogSha256 $hashes.catalog -SyncRoots @()
}
function Get-MoveItem {
    param([string]$Id, [string]$Path, [string]$Destination = $data.quarantine, [string]$Rule = '')
    $item = @{ id = $Id; path = $Path; action = 'move'; recovery = 'quarantine'; destination = $Destination }
    if ($Rule) { $item.rule = $Rule }
    $item
}
function Set-PlanItemFields {
    param([string]$Path, [string]$Id, [hashtable]$Fields)
    $plan = Get-Content -Raw -LiteralPath $Path | ConvertFrom-Json
    $item = @($plan.items) | Where-Object { $_.id -eq $Id } | Select-Object -First 1
    foreach ($key in $Fields.Keys) { $item.$key = $Fields[$key] }
    $plan.plan_sha256 = Get-PlanHash -Plan $plan
    [System.IO.File]::WriteAllText($Path, ($plan | ConvertTo-Json -Depth 8), (New-Object System.Text.UTF8Encoding($false)))
}
function Invoke-Move {
    param($Item, $Plan, [string]$Root = $data.quarantine, [string]$Path = $null, [hashtable]$Extra = @{})
    if (-not $Path) { $Path = $Item.path }
    $call = @{ Path = $Path; QuarantineRoot = $Root; PlanItem = $Item; Plan = $Plan; IsSameVolume = $differentVolume; Clock = $clock }
    foreach ($key in $Extra.Keys) { $call[$key] = $Extra[$key] }
    Move-ToQuarantine @call
}
function Write-Result {
    param($Value)
    ConvertTo-Json -InputObject $Value -Depth 8 -Compress
}
"""

MEASURE_PRELUDE = """$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$data = Get-Content -Raw -LiteralPath $env:ROBUST_DATA -Encoding UTF8 | ConvertFrom-Json
. (Join-Path $env:ROBUST_SCRIPTS 'measure.ps1')
function Write-Result {
    param($Value)
    ConvertTo-Json -InputObject $Value -Depth 8 -Compress
}
"""

PARSE_COMMAND = (
    "$t=$null;$e=$null;"
    "[void][System.Management.Automation.Language.Parser]::ParseFile("
    "(Resolve-Path -LiteralPath $env:PARSE_TARGET),[ref]$t,[ref]$e);"
    "if($e.Count){$e|ForEach-Object{$_.Message};exit 1}"
)


def run_script(workdir: Path, prelude: str, body: str, data: dict, shell: str = "pwsh") -> Any:
    workdir.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex
    data_file = workdir / f"data_{token}.json"
    data_file.write_text(json.dumps(data), encoding="utf-8")
    script = workdir / f"run_{token}.ps1"
    script.write_text("\ufeff" + prelude + body, encoding="utf-8")
    env = {**os.environ, "ROBUST_DATA": str(data_file), "ROBUST_SCRIPTS": str(SCRIPTS)}
    result = subprocess.run(
        [shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        cwd=str(ROOT),
        check=False,
        timeout=600,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout.strip().splitlines()[-1])


def ext(path: Path | str) -> str:
    return "\\\\?\\" + str(path)


def file_sha(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def tree_digest(root: Path) -> str:
    base = ext(root)
    lines: list[str] = []
    if os.path.isfile(base):
        lines.append(f"F||{os.path.getsize(base)}|{file_sha(base)}")
    else:
        for dirpath, dirnames, filenames in os.walk(base):
            for name in dirnames:
                lines.append("D|" + os.path.join(dirpath, name)[len(base) :].lstrip(chr(92)))
            for name in filenames:
                full = os.path.join(dirpath, name)
                lines.append(f"F|{full[len(base) :].lstrip(chr(92))}|{os.path.getsize(full)}|{file_sha(full)}")
    lines.sort(key=lambda text: text.encode("utf-16-be"))
    return hashlib.sha256(("\n".join(lines) + "\n").encode("utf-8")).hexdigest()


def make_tree(root: Path, spec: dict) -> None:
    root.mkdir(parents=True, exist_ok=True)
    for name, content in spec.items():
        target = root / name
        if isinstance(content, dict):
            make_tree(target, content)
        else:
            target.write_bytes(content)


def make_junction(link: Path, target: Path) -> bool:
    created = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, text=True, check=False
    )
    return created.returncode == 0


def remove_junction(link: Path) -> None:
    if os.path.lexists(link):
        os.rmdir(link)


def set_attributes(path: Path, value: int) -> None:
    assert ctypes.windll.kernel32.SetFileAttributesW(ext(path), value)


def cluster_size(path: Path) -> int:
    sectors = ctypes.c_ulong()
    bytes_per = ctypes.c_ulong()
    free = ctypes.c_ulong()
    total = ctypes.c_ulong()
    root = os.path.splitdrive(str(path))[0] + "\\"
    assert ctypes.windll.kernel32.GetDiskFreeSpaceW(
        root, ctypes.byref(sectors), ctypes.byref(bytes_per), ctypes.byref(free), ctypes.byref(total)
    )
    return sectors.value * bytes_per.value


def round_up(value: int, cluster: int) -> int:
    if value <= 0:
        return 0
    return ((value + cluster - 1) // cluster) * cluster


def receipt_lines(receipt: Path) -> list[dict]:
    return [json.loads(line) for line in receipt.read_text(encoding="utf-8").splitlines() if line.strip()]


def find_receipt(quarantine: Path, item_id: str) -> Path:
    found = list((quarantine / "receipts").glob(f"*_{item_id}.jsonl"))
    assert len(found) == 1, found
    return found[0]


@pytest.fixture
def arena(tmp_path):
    base = tmp_path.resolve()
    layout = {
        "base": base,
        "origin": base / "origin",
        "quarantine": base / "quarantine",
        "canary_dir": base / "canary",
        "scratch": base / "scratch",
        "plan_file": base / "scratch" / "plan.json",
        "config_file": base / "scratch" / "maintenance.json",
        "catalog_file": base / "scratch" / "catalog.json",
    }
    for key in ("origin", "quarantine", "canary_dir", "scratch"):
        layout[key].mkdir()
    canary = layout["canary_dir"] / "canary.txt"
    canary.write_bytes(b"canary-content-must-never-change")
    before = (canary.read_bytes(), canary.stat().st_mtime_ns, sorted(p.name for p in layout["canary_dir"].iterdir()))
    layout["canary"] = canary
    layout["config_file"].write_text(
        json.dumps({"require_execution_log": False, "catalog_path": str(layout["catalog_file"])}), encoding="utf-8"
    )
    layout["catalog_file"].write_text(json.dumps({"schemaVersion": 1, "entries": []}), encoding="utf-8")
    yield layout
    after = (canary.read_bytes(), canary.stat().st_mtime_ns, sorted(p.name for p in layout["canary_dir"].iterdir()))
    assert after == before


def base_data(arena: dict, **extra) -> dict:
    data = {
        "base": str(arena["base"]),
        "scratch": str(arena["scratch"]),
        "plan_file": str(arena["plan_file"]),
        "quarantine": str(arena["quarantine"]),
        "origin": str(arena["origin"]),
        "canary": str(arena["canary"]),
        "config_file": str(arena["config_file"]),
        "catalog_file": str(arena["catalog_file"]),
        "drive": os.path.splitdrive(str(arena["base"]))[0],
    }
    data.update({key: str(value) if isinstance(value, Path) else value for key, value in extra.items()})
    return data


def run_quarantine(arena: dict, body: str, shell: str = "pwsh", **extra: Any) -> Any:
    return run_script(arena["scratch"], PRELUDE, body, base_data(arena, **extra), shell=shell)


def run_measure(arena: dict, body: str, shell: str = "pwsh", **extra: Any) -> Any:
    return run_script(arena["scratch"], MEASURE_PRELUDE, body, base_data(arena, **extra), shell=shell)


STANDARD_TREE = {
    "a.txt": b"alpha" * 400,
    "sub": {"b.bin": bytes(range(256)) * 40, "deeper": {"c.txt": b"gamma"}},
    "empty": {},
}


@pytest.mark.parametrize("name", ["quarantine.ps1", "measure.ps1"])
@needs_pwsh
def test_scripts_parse_under_pwsh(name):
    env = {**os.environ, "PARSE_TARGET": str(SCRIPTS / name)}
    result = subprocess.run(
        ["pwsh", "-NoProfile", "-Command", PARSE_COMMAND], capture_output=True, text=True, env=env, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("name", ["quarantine.ps1", "measure.ps1"])
@needs_windows_powershell
def test_scripts_parse_under_windows_powershell(name):
    env = {**os.environ, "PARSE_TARGET": str(SCRIPTS / name)}
    result = subprocess.run(
        ["powershell", "-NoProfile", "-Command", PARSE_COMMAND], capture_output=True, text=True, env=env, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("name", ["quarantine.ps1", "measure.ps1"])
def test_scripts_are_ascii_and_free_of_recursive_or_dynamic_deletion(name):
    raw = (SCRIPTS / name).read_bytes()
    raw.decode("ascii")
    text = raw.decode("ascii")
    for forbidden in (
        "Remove-Item",
        "Invoke-Expression",
        "iex ",
        "-Recurse",
        "DeleteTree",
        "rmdir",
        "takeown",
        "icacls",
    ):
        assert forbidden not in text, forbidden


def test_measure_script_never_modifies_the_filesystem():
    text = (SCRIPTS / "measure.ps1").read_text(encoding="ascii")
    for forbidden in (".Delete(", "File]::Move", "File]::Copy", "SetAttributes", "WriteAllText", "CreateDirectory"):
        assert forbidden not in text, forbidden


@needs_windows
def test_move_copies_verifies_writes_receipt_then_deletes_origin(arena):
    source = arena["origin"] / "bundle"
    make_tree(source, STANDARD_TREE)
    expected_digest = tree_digest(source)
    expected_bytes = sum(path.stat().st_size for path in source.rglob("*") if path.is_file())
    body = """
$plan = New-Plan -Items @(Get-MoveItem -Id 'i1' -Path (Join-Path $data.origin 'bundle'))
$r = Invoke-Move -Item $plan.items[0] -Plan $plan
Write-Result @{ result = $r; plan_sha = $plan.plan_sha256 }
"""
    out = run_quarantine(arena, body)
    result = out["result"]
    assert result["Status"] == "quarantined", result
    assert result["OriginDeleted"] is True
    assert not source.exists()
    receipt = find_receipt(arena["quarantine"], "i1")
    records = receipt_lines(receipt)
    assert len(records) == 1
    record = records[0]
    assert record["event"] == "quarantined"
    assert record["id"] == "i1"
    assert record["origin"].lower() == str(source).lower()
    assert record["bytes"] == expected_bytes == result["Bytes"]
    assert record["inventory_sha256"] == expected_digest == result["InventorySha256"]
    assert record["utc"] == "2026-10-20T10:00:00.0000000Z"
    assert record["plan_sha256"] == out["plan_sha"]
    assert record["retention_class"] == "one-time-work"
    payload = Path(record["destination"])
    assert payload.parent.parent == arena["quarantine"] / "items"
    assert tree_digest(payload) == expected_digest
    assert not list((arena["quarantine"] / "items").glob("*.partial"))
    assert (payload / "empty").is_dir()


@needs_windows
def test_same_volume_is_refused_by_default_and_nothing_is_touched(arena):
    source = arena["origin"] / "bundle"
    make_tree(source, STANDARD_TREE)
    expected = tree_digest(source)
    body = """
$plan = New-Plan -Items @(Get-MoveItem -Id 'i1' -Path (Join-Path $data.origin 'bundle'))
$real = Move-ToQuarantine -Path $plan.items[0].path -QuarantineRoot $data.quarantine -PlanItem $plan.items[0] -Plan $plan -Clock $clock
$same = Move-ToQuarantine -Path $plan.items[0].path -QuarantineRoot $data.quarantine -PlanItem $plan.items[0] -Plan $plan -Clock $clock -IsSameVolume { param($a, $b) $true }
$unknown = Move-ToQuarantine -Path $plan.items[0].path -QuarantineRoot $data.quarantine -PlanItem $plan.items[0] -Plan $plan -Clock $clock -IsSameVolume { param($a, $b) $null }
Write-Result @($real, $same, $unknown)
"""
    real, same, unknown = run_quarantine(arena, body)
    assert (real["Status"], real["Reason"]) == ("refused", "same-volume")
    assert (same["Status"], same["Reason"]) == ("refused", "same-volume")
    assert (unknown["Status"], unknown["Reason"]) == ("refused", "volume-unknown")
    assert tree_digest(source) == expected
    assert not (arena["quarantine"] / "items").exists()
    assert not (arena["quarantine"] / "receipts").exists()


@needs_windows
def test_cloud_placeholders_are_refused_before_anything_is_opened(arena):
    top = arena["origin"] / "top.bin"
    top.write_bytes(b"t" * 5000)
    nested = arena["origin"] / "nested"
    make_tree(nested, {"keep.txt": b"keep", "cloud.bin": b"c" * 6000})
    recall = arena["origin"] / "recall"
    make_tree(recall, {"recall_me.bin": b"r" * 7000, "plain.txt": b"plain"})
    set_attributes(top, OFFLINE_ATTRIBUTE)
    set_attributes(nested / "cloud.bin", OFFLINE_ATTRIBUTE)
    digests = {"nested": tree_digest(nested), "recall": tree_digest(recall)}
    body = """
$script:QuarantineAttributeProvider = {
    param($p)
    $a = [int][System.IO.File]::GetAttributes($p)
    if ($p -like '*recall_me*') { return ($a -bor 0x400000) }
    $a
}
$plan = New-Plan -Items @(
    (Get-MoveItem -Id 'top' -Path (Join-Path $data.origin 'top.bin')),
    (Get-MoveItem -Id 'nested' -Path (Join-Path $data.origin 'nested')),
    (Get-MoveItem -Id 'recall' -Path (Join-Path $data.origin 'recall'))
)
$results = foreach ($item in $plan.items) { Invoke-Move -Item $item -Plan $plan }
Write-Result @{ results = @($results); hashed = @($script:HashLog) }
"""
    try:
        out = run_quarantine(arena, body)
    finally:
        set_attributes(top, 0x80)
        set_attributes(nested / "cloud.bin", 0x80)
    assert [r["Reason"] for r in out["results"]] == ["cloud-placeholder"] * 3
    assert [r["Status"] for r in out["results"]] == ["refused"] * 3
    assert out["hashed"] == []
    assert top.read_bytes() == b"t" * 5000
    assert tree_digest(nested) == digests["nested"]
    assert tree_digest(recall) == digests["recall"]
    assert not (arena["quarantine"] / "items").exists()


@needs_windows
def test_secret_shaped_and_unsafe_names_inside_are_refused_without_reading(arena):
    secret = arena["origin"] / "has_secret"
    make_tree(secret, {"ok.txt": b"ok", ".env": b"TOKEN=1"})
    pem = arena["origin"] / "has_pem"
    make_tree(pem, {"ok.txt": b"ok", "server.pem": b"key"})
    unsafe = arena["origin"] / "has_unsafe"
    make_tree(unsafe, {"ok.txt": b"ok"})
    with open(ext(unsafe / "trail."), "wb") as handle:
        handle.write(b"x")
    with open(ext(unsafe / "space "), "wb") as handle:
        handle.write(b"y")
    expected = {name: tree_digest(path) for name, path in (("secret", secret), ("pem", pem), ("unsafe", unsafe))}
    body = """
$strict = @{}
foreach ($name in @('has_secret', 'has_pem', 'has_unsafe')) {
    try { New-Plan -Items @(Get-MoveItem -Id 'x' -Path (Join-Path $data.origin $name)) | Out-Null; $strict[$name] = 'created' }
    catch { $strict[$name] = $_.Exception.Message }
}
$bound = @{}
foreach ($name in @('has_secret', 'has_pem')) { $bound[$name] = 'secrets-accepted:' + (Get-PathSnapshot -Path (Join-Path $data.origin $name)).SecretSetSha256 }
$plan = New-Plan -Items @(
    (Get-MoveItem -Id 's1' -Path (Join-Path $data.origin 'has_secret') -Rule $bound['has_secret']),
    (Get-MoveItem -Id 's2' -Path (Join-Path $data.origin 'has_pem') -Rule $bound['has_pem'])
)
$results = foreach ($item in $plan.items) { Invoke-Move -Item $item -Plan $plan }
$scan = Get-QuarantineTree -ProbeRoot (ConvertTo-ProbePath -Path (Join-Path $data.origin 'has_unsafe'))
Write-Result @{ results = @($results); hashed = @($script:HashLog); strict = $strict; scanner = $scan.Reason }
"""
    try:
        out = run_quarantine(arena, body)
        assert [r["Reason"] for r in out["results"]] == ["secret-shape-inside", "secret-shape-inside"]
        assert "secret-named-descendants" in out["strict"]["has_secret"]
        assert "secret-named-descendants" in out["strict"]["has_pem"]
        assert "protected-descendants" in out["strict"]["has_unsafe"]
        assert out["scanner"] == "unsafe-name-inside"
        assert out["hashed"] == []
        assert tree_digest(secret) == expected["secret"]
        assert tree_digest(pem) == expected["pem"]
        assert tree_digest(unsafe) == expected["unsafe"]
    finally:
        for name in ("trail.", "space "):
            if os.path.exists(ext(unsafe / name)):
                os.remove(ext(unsafe / name))


@needs_windows
def test_top_level_trailing_dot_or_space_is_denied(arena):
    source = arena["origin"] / "trail"
    make_tree(source, {"a.txt": b"a"})
    expected = tree_digest(source)
    body = """
$plan = New-Plan -Items @(Get-MoveItem -Id 't1' -Path (Join-Path $data.origin 'trail'))
$dot = Invoke-Move -Item $plan.items[0] -Plan $plan -Path ((Join-Path $data.origin 'trail') + '.')
$space = Invoke-Move -Item $plan.items[0] -Plan $plan -Path ((Join-Path $data.origin 'trail') + ' ')
Write-Result @($dot, $space)
"""
    dot, space = run_quarantine(arena, body)
    assert dot["Reason"] == "denied:trailing-dot-or-space"
    assert space["Reason"] == "denied:trailing-dot-or-space"
    assert tree_digest(source) == expected


@needs_windows
def test_target_and_plan_refusals_leave_everything_in_place(arena):
    source = arena["origin"] / "bundle"
    make_tree(source, STANDARD_TREE)
    inner_root = source / "inner_q"
    inner_root.mkdir()
    nested_origin = arena["quarantine"] / "inside"
    make_tree(nested_origin, {"x.txt": b"x"})
    secret_root = arena["base"] / ".ssh" / "q"
    secret_root.mkdir(parents=True)
    link_target = arena["base"] / "real_root"
    (link_target / "sub").mkdir(parents=True)
    link = arena["base"] / "link_root"
    if not make_junction(link, link_target):
        pytest.skip("cannot create a junction here")
    plain_file = arena["base"] / "root_is_file.txt"
    plain_file.write_bytes(b"f")
    expected = tree_digest(source)
    body = """
$driveRoot = $data.drive + '\\'
$bundle = Join-Path $data.origin 'bundle'
$ids = @('p1', 'p2', 'p3', 'p4', 'p5', 'p6', 'p7', 'p8', 'p9', 'p10', 'a/b')
$forgedDestinations = @{
    p3 = (Join-Path $bundle 'inner_q'); p4 = (Join-Path $data.base '.ssh\\q'); p5 = (Join-Path $data.base 'link_root')
    p6 = (Join-Path $data.base 'link_root\\sub'); p7 = (Join-Path $data.base 'missing_root')
    p8 = (Join-Path $data.base 'root_is_file.txt'); p9 = $driveRoot
}
$refusedAtPlanTime = [ordered]@{}
foreach ($id in $forgedDestinations.Keys) {
    try { New-Plan -Items @(Get-MoveItem -Id $id -Path $bundle -Destination $forgedDestinations[$id]) | Out-Null; $refusedAtPlanTime[$id] = 'created' }
    catch { $refusedAtPlanTime[$id] = $_.Exception.Message }
}
$plan = New-Plan -Items @($ids | ForEach-Object {
    if ($_ -eq 'p2') { Get-MoveItem -Id $_ -Path (Join-Path $data.quarantine 'inside') } else { Get-MoveItem -Id $_ -Path $bundle }
})
foreach ($id in $forgedDestinations.Keys) { Set-PlanItemFields -Path $data.plan_file -Id $id -Fields @{ destination = $forgedDestinations[$id] } }
$plan = Import-CleanupPlan -Path $data.plan_file
$items = @{}
foreach ($item in $plan.items) { $items[$item.id] = $item }
$cases = [ordered]@{}
$cases['destination-inside-origin'] = Invoke-Move -Item $items['p3'] -Plan $plan -Root (Join-Path $bundle 'inner_q')
$cases['origin-inside-quarantine'] = Invoke-Move -Item $items['p2'] -Plan $plan
$cases['destination-denied'] = Invoke-Move -Item $items['p4'] -Plan $plan -Root (Join-Path $data.base '.ssh\\q')
$cases['root-reparse'] = Invoke-Move -Item $items['p5'] -Plan $plan -Root (Join-Path $data.base 'link_root')
$cases['root-ancestor-reparse'] = Invoke-Move -Item $items['p6'] -Plan $plan -Root (Join-Path $data.base 'link_root\\sub')
$cases['root-missing'] = Invoke-Move -Item $items['p7'] -Plan $plan -Root (Join-Path $data.base 'missing_root')
$cases['root-not-directory'] = Invoke-Move -Item $items['p8'] -Plan $plan -Root (Join-Path $data.base 'root_is_file.txt')
$cases['root-drive'] = Invoke-Move -Item $items['p9'] -Plan $plan -Root $driveRoot
$cases['destination-not-approved'] = Invoke-Move -Item $items['p10'] -Plan $plan -Root $data.scratch
$cases['denied-secret-path'] = Invoke-Move -Item $items['p10'] -Plan $plan -Path (Join-Path $data.base '.ssh\\key.pem')
$cases['denied-extra'] = Invoke-Move -Item $items['p10'] -Plan $plan -Extra @{ ExtraDeny = @($bundle) }
$cases['invalid-id'] = Invoke-Move -Item $plan.items[10] -Plan $plan
$forged = @{ id = 'p10'; path = $bundle; action = 'move'; recovery = 'regenerable'; destination = $data.quarantine }
$cases['plan-item-mismatch'] = Invoke-Move -Item $forged -Plan $plan
$tampered = Get-Content -Raw -LiteralPath $data.plan_file | ConvertFrom-Json
$tampered.items[0].bytes = 1
$tamperedFile = Join-Path $data.scratch 'tampered.json'
$tampered | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $tamperedFile -Encoding UTF8
$cases['plan-tampered'] = Invoke-Move -Item $items['p10'] -Plan $tamperedFile
$cases['retention-class'] = Invoke-Move -Item $items['p10'] -Plan $plan -Extra @{ RetentionClass = 'forever' }
$cases['retention-days'] = Invoke-Move -Item $items['p10'] -Plan $plan -Extra @{ RetentionClass = 'operational' }
$result = [ordered]@{}
foreach ($key in $cases.Keys) { $result[$key] = $cases[$key].Reason }
$result['plan-time'] = $refusedAtPlanTime
Write-Result $result
"""
    out = run_quarantine(arena, body)
    try:
        plan_time = out["plan-time"]
        for case in ("p4", "p5", "p6", "p9"):
            assert plan_time[case].startswith("destination-denied:"), (case, plan_time[case])
        assert out["destination-inside-origin"] == "destination-inside-origin"
        assert out["origin-inside-quarantine"] == "origin-inside-quarantine"
        assert out["destination-denied"] == "destination-denied:secret-shape"
        assert out["root-reparse"] == "quarantine-root-reparse"
        assert out["root-ancestor-reparse"] == "quarantine-root-reparse"
        assert out["root-missing"] == "quarantine-root-missing"
        assert out["root-not-directory"] == "quarantine-root-not-directory"
        assert out["root-drive"] in {"quarantine-root-is-drive-root", "destination-not-approved"}
        assert out["destination-not-approved"] == "destination-not-approved"
        assert out["denied-secret-path"] == "denied:secret-shape"
        assert out["denied-extra"] == "denied:extra-deny"
        assert out["invalid-id"] == "invalid-id"
        assert out["plan-item-mismatch"] == "plan-item-mismatch"
        assert out["plan-tampered"] == "plan-invalid:plan-hash-mismatch"
        assert out["retention-class"] == "invalid-retention-class"
        assert out["retention-days"] == "retention-days-required"
        assert tree_digest(source) == expected
        assert not (arena["quarantine"] / "items").exists()
        assert list(link_target.rglob("*")) == [link_target / "sub"]
    finally:
        remove_junction(link)


@needs_windows
def test_item_that_changed_after_approval_is_refused(arena):
    source = arena["origin"] / "bundle"
    make_tree(source, STANDARD_TREE)
    body = """
$plan = New-Plan -Items @(Get-MoveItem -Id 'c1' -Path (Join-Path $data.origin 'bundle'))
Add-Content -LiteralPath (Join-Path $data.origin 'bundle\\a.txt') -Value 'late change' -NoNewline
$r = Invoke-Move -Item $plan.items[0] -Plan $plan
Write-Result $r
"""
    result = run_quarantine(arena, body)
    assert result["Status"] == "refused"
    assert result["Reason"].startswith("plan-item-refused:")
    assert (source / "a.txt").read_bytes().endswith(b"late change")
    assert not (arena["quarantine"] / "items").exists()


@needs_windows
def test_failure_in_the_middle_of_a_batch_deletes_nothing_without_a_receipt_and_resumes(arena):
    sources = {}
    digests = {}
    for name in ("i1", "i2", "i3"):
        sources[name] = arena["origin"] / name
        make_tree(sources[name], STANDARD_TREE)
        digests[name] = tree_digest(sources[name])
    first_body = """
$plan = New-Plan -Items @(
    (Get-MoveItem -Id 'i1' -Path (Join-Path $data.origin 'i1')),
    (Get-MoveItem -Id 'i2' -Path (Join-Path $data.origin 'i2')),
    (Get-MoveItem -Id 'i3' -Path (Join-Path $data.origin 'i3'))
)
$script:QuarantineFaultHook = { param($Point, $ItemId) if ($Point -eq 'after-copy' -and $ItemId -eq 'i2') { throw 'injected failure' } }
$results = Invoke-QuarantineBatch -Plan $plan -QuarantineRoot $data.quarantine -IsSameVolume $differentVolume -Clock $clock
Write-Result @($results)
"""
    first = run_quarantine(arena, first_body)
    assert [r["Status"] for r in first] == ["quarantined", "failed", "not-attempted"]
    assert "injected failure" in first[1]["Reason"]
    assert not sources["i1"].exists()
    assert tree_digest(sources["i2"]) == digests["i2"]
    assert tree_digest(sources["i3"]) == digests["i3"]
    assert len(list((arena["quarantine"] / "receipts").glob("*.jsonl"))) == 1
    assert [p.name for p in (arena["quarantine"] / "items").iterdir()] == [find_receipt(arena["quarantine"], "i1").stem]
    second_body = """
$plan = Import-CleanupPlan -Path $data.plan_file
$results = Invoke-QuarantineBatch -Plan $plan -QuarantineRoot $data.quarantine -IsSameVolume $differentVolume -Clock $clock
Write-Result @($results)
"""
    second = run_quarantine(arena, second_body)
    assert [r["Status"] for r in second] == ["already-quarantined", "quarantined", "quarantined"]
    for name in ("i1", "i2", "i3"):
        assert not sources[name].exists()
        record = receipt_lines(find_receipt(arena["quarantine"], name))[0]
        assert tree_digest(Path(record["destination"])) == digests[name]
        assert record["inventory_sha256"] == digests[name]
    third = run_quarantine(arena, second_body)
    assert [r["Status"] for r in third] == ["already-quarantined"] * 3


@needs_windows
def test_crash_after_receipt_or_during_delete_resumes_without_touching_changed_files(arena):
    crash_after_receipt = arena["origin"] / "after_receipt"
    crash_mid_delete = arena["origin"] / "mid_delete"
    changed = arena["origin"] / "changed"
    for path in (crash_after_receipt, crash_mid_delete, changed):
        make_tree(path, STANDARD_TREE)
    digests = {path.name: tree_digest(path) for path in (crash_after_receipt, crash_mid_delete, changed)}
    body = """
$plan = New-Plan -Items @(
    (Get-MoveItem -Id 'r1' -Path (Join-Path $data.origin 'after_receipt')),
    (Get-MoveItem -Id 'r2' -Path (Join-Path $data.origin 'mid_delete')),
    (Get-MoveItem -Id 'r3' -Path (Join-Path $data.origin 'changed'))
)
$script:deleted = 0
$script:QuarantineFaultHook = {
    param($Point, $ItemId)
    if ($Point -eq 'after-receipt' -and $ItemId -eq 'r1') { throw 'crash after receipt' }
    if ($Point -eq 'during-delete' -and $ItemId -eq 'r2') {
        $script:deleted++
        if ($script:deleted -eq 1) { throw 'crash during delete' }
    }
    if ($Point -eq 'before-delete' -and $ItemId -eq 'r3') {
        Set-Content -LiteralPath (Join-Path $data.origin 'changed\\a.txt') -Value 'changed after receipt'
    }
}
$crashed = foreach ($item in $plan.items) { Invoke-Move -Item $item -Plan $plan }
$script:QuarantineFaultHook = $null
$resumed = foreach ($item in $plan.items) { Invoke-Move -Item $item -Plan $plan }
Write-Result @{ crashed = @($crashed); resumed = @($resumed) }
"""
    out = run_quarantine(arena, body)
    crashed = {r["Id"]: r for r in out["crashed"]}
    resumed = {r["Id"]: r for r in out["resumed"]}
    assert crashed["r1"]["Status"] == "failed"
    assert crashed["r2"]["Status"] == "failed"
    assert crashed["r3"]["Status"] == "partial"
    assert crashed["r3"]["Reason"] == "origin-changed-after-copy"
    assert resumed["r1"]["Status"] == "quarantined" and resumed["r1"]["Resumed"] is True
    assert resumed["r2"]["Status"] == "quarantined" and resumed["r2"]["Resumed"] is True
    assert not crash_after_receipt.exists()
    assert not crash_mid_delete.exists()
    assert resumed["r3"]["Status"] == "refused"
    assert resumed["r3"]["Reason"] == "origin-changed-after-copy"
    assert (changed / "a.txt").read_text(encoding="utf-8").strip() == "changed after receipt"
    assert (changed / "sub" / "b.bin").exists()
    for name, item_id in (("after_receipt", "r1"), ("mid_delete", "r2"), ("changed", "r3")):
        record = receipt_lines(find_receipt(arena["quarantine"], item_id))[0]
        assert tree_digest(Path(record["destination"])) == digests[name]


@needs_windows
def test_restore_is_isolated_verified_and_refuses_to_overwrite(arena):
    first = arena["origin"] / "first"
    second = arena["origin"] / "second"
    third = arena["origin"] / "third"
    single = arena["origin"] / "single.bin"
    for path in (first, second, third):
        make_tree(path, STANDARD_TREE)
    single.write_bytes(b"s" * 9000)
    digests = {path.name: tree_digest(path) for path in (first, second, third, single)}
    quarantine_body = """
$plan = New-Plan -Items @(
    (Get-MoveItem -Id 'k1' -Path (Join-Path $data.origin 'first')),
    (Get-MoveItem -Id 'k2' -Path (Join-Path $data.origin 'second')),
    (Get-MoveItem -Id 'k3' -Path (Join-Path $data.origin 'third')),
    (Get-MoveItem -Id 'k4' -Path (Join-Path $data.origin 'single.bin'))
)
$results = Invoke-QuarantineBatch -Plan $plan -QuarantineRoot $data.quarantine -IsSameVolume $differentVolume -Clock $clock
Write-Result @($results | ForEach-Object { $_.Status })
"""
    assert run_quarantine(arena, quarantine_body) == ["quarantined"] * 4
    receipts: dict[str, Any] = {name: find_receipt(arena["quarantine"], name) for name in ("k1", "k2", "k3", "k4")}
    payload_second = Path(receipt_lines(receipts["k2"])[0]["destination"])
    (payload_second / "a.txt").write_bytes(b"tampered inside quarantine")
    with open(receipts["k3"], "a", encoding="utf-8") as handle:
        handle.write('{"event":"restor')
    restore_body = """
$clockTick = { $fixedTime.AddHours(1) }
$ok = Restore-Quarantine -ReceiptPath $data.k1 -Clock $clockTick
$again = Restore-Quarantine -ReceiptPath $data.k1
$corrupt = Restore-Quarantine -ReceiptPath $data.k2
$truncated = Restore-Quarantine -ReceiptPath $data.k3
$file = Restore-Quarantine -ReceiptPath $data.k4
Write-Result @($ok, $again, $corrupt, $truncated, $file)
"""
    out = run_quarantine(arena, restore_body, **{name: receipts[name] for name in receipts})
    ok, again, corrupt, truncated, single_result = out
    assert ok["Status"] == "restored", ok
    assert tree_digest(first) == digests["first"]
    assert not Path(receipt_lines(receipts["k1"])[0]["destination"]).parent.exists()
    events = receipt_lines(receipts["k1"])
    assert [e["event"] for e in events] == ["quarantined", "restored"]
    assert events[1]["utc"] == "2026-10-20T11:00:00.0000000Z"
    assert (again["Status"], again["Reason"]) == ("refused", "receipt-not-restorable:restored")
    assert corrupt["Reason"] == "quarantine-copy-corrupt"
    assert not second.exists()
    assert payload_second.exists()
    assert truncated["Status"] == "restored"
    assert tree_digest(third) == digests["third"]
    assert single_result["Status"] == "restored"
    assert tree_digest(single) == digests["single.bin"]

    overwrite_body = """
$result = Restore-Quarantine -ReceiptPath $data.k2
Write-Result $result
"""
    assert [e["event"] for e in receipt_lines(receipts["k3"])] == ["quarantined", "restored"]
    (payload_second / "a.txt").write_bytes(STANDARD_TREE["a.txt"])
    second.mkdir()
    (second / "someone_else.txt").write_bytes(b"do not overwrite")
    blocked = run_quarantine(arena, overwrite_body, k2=receipts["k2"])
    assert blocked["Reason"] == "restore-target-exists"
    assert (second / "someone_else.txt").read_bytes() == b"do not overwrite"
    assert not (second / "a.txt").exists()
    assert not list(arena["origin"].glob("*.restore-*"))


@needs_windows
def test_tampered_receipts_are_treated_as_data(arena):
    source = arena["origin"] / "bundle"
    make_tree(source, STANDARD_TREE)
    other = arena["origin"] / "other"
    make_tree(other, {"x.txt": b"x"})
    body = """
$plan = New-Plan -Items @((Get-MoveItem -Id 't1' -Path (Join-Path $data.origin 'bundle')), (Get-MoveItem -Id 't2' -Path (Join-Path $data.origin 'other')))
$results = Invoke-QuarantineBatch -Plan $plan -QuarantineRoot $data.quarantine -IsSameVolume $differentVolume -Clock $clock
Write-Result @($results | ForEach-Object { $_.Status })
"""
    assert run_quarantine(arena, body) == ["quarantined", "quarantined"]
    receipt = find_receipt(arena["quarantine"], "t1")
    original = receipt.read_text(encoding="utf-8")
    variants = {}
    record = json.loads(original)
    record["origin"] = str(arena["base"] / ".ssh" / "bundle")
    variants["denied"] = json.dumps(record) + "\n"
    record = json.loads(original)
    record["plan_sha256"] = "0" * 64
    variants["name"] = json.dumps(record) + "\n"
    record = json.loads(original)
    record["destination"] = str(arena["canary_dir"] / "canary.txt")
    variants["destination"] = json.dumps(record) + "\n"
    variants["corrupt"] = "not json\n{}\n"
    misplaced = arena["scratch"] / receipt.name
    shutil.copy(receipt, misplaced)
    check_body = """
$real = $data.receipt
$encoding = New-Object System.Text.UTF8Encoding($false)
$original = [System.IO.File]::ReadAllText($real, $encoding)
$results = [ordered]@{}
try {
    foreach ($property in $data.variants.PSObject.Properties) {
        [System.IO.File]::WriteAllText($real, $property.Value, $encoding)
        $results[$property.Name] = (Restore-Quarantine -ReceiptPath $real).Reason
    }
}
finally { [System.IO.File]::WriteAllText($real, $original, $encoding) }
$results['misplaced'] = (Restore-Quarantine -ReceiptPath $data.misplaced).Reason
$results['missing'] = (Restore-Quarantine -ReceiptPath (Join-Path $data.quarantine 'receipts\\nothing.jsonl')).Reason
Write-Result $results
"""
    out = run_quarantine(arena, check_body, receipt=receipt, variants=variants, misplaced=misplaced)
    assert receipt.read_text(encoding="utf-8") == original
    assert out["denied"] == "denied:secret-shape"
    assert out["name"] == "receipt-name-mismatch"
    assert out["destination"] == "receipt-destination-mismatch"
    assert out["corrupt"] == "receipt-corrupt"
    assert out["misplaced"] == "receipt-location-invalid"
    assert out["missing"] == "receipt-missing"
    assert not source.exists()
    assert not (arena["base"] / ".ssh").exists()


@needs_windows
def test_retention_classes_and_injected_clock(arena):
    work = arena["origin"] / "work"
    operational = arena["origin"] / "operational"
    make_tree(work, {"w.txt": b"unique work"})
    make_tree(operational, {"o.txt": b"operational backup", "ro.txt": b"read only"})
    os.chmod(operational / "ro.txt", stat.S_IREAD)
    body = """
$plan = New-Plan -Items @((Get-MoveItem -Id 'w1' -Path (Join-Path $data.origin 'work')), (Get-MoveItem -Id 'o1' -Path (Join-Path $data.origin 'operational')))
$a = Invoke-Move -Item $plan.items[0] -Plan $plan
$b = Invoke-Move -Item $plan.items[1] -Plan $plan -Extra @{ RetentionClass = 'operational'; RetentionDays = 7 }
Write-Result @($a.Status, $b.Status)
"""
    assert run_quarantine(arena, body) == ["quarantined", "quarantined"]
    receipt_work = find_receipt(arena["quarantine"], "w1")
    receipt_operational = find_receipt(arena["quarantine"], "o1")
    assert receipt_lines(receipt_operational)[0]["retention_days"] == 7
    payload = Path(receipt_lines(receipt_operational)[0]["destination"])
    assert not os.access(payload / "ro.txt", os.W_OK)
    remove_body = """
$day = { param($n) [scriptblock]::Create('$fixedTime.AddDays(' + $n + ')') }
$out = [ordered]@{}
$plan = Import-CleanupPlan -Path $data.plan_file
$gate = @{ Plan = $plan; ExpectedPlanSha256 = $plan.plan_sha256 }
$out['work-far-future'] = (Remove-Quarantine -ReceiptPath $data.work -ValidationDone -Clock (& $day 4000) @gate).Reason
$out['operational-early'] = (Remove-Quarantine -ReceiptPath $data.operational -ValidationDone -Clock (& $day 6) @gate).Reason
$out['operational-no-validation'] = (Remove-Quarantine -ReceiptPath $data.operational -Clock (& $day 8) @gate).Reason
$out['operational-no-plan'] = (Remove-Quarantine -ReceiptPath $data.operational -ValidationDone -Clock (& $day 8)).Reason
$out['operational-no-token'] = (Remove-Quarantine -ReceiptPath $data.operational -ValidationDone -Clock (& $day 8) -Plan $plan).Reason
$done = Remove-Quarantine -ReceiptPath $data.operational -ValidationDone -Clock (& $day 8) @gate
$out['operational-removed'] = $done.Status
$out['operational-again'] = (Remove-Quarantine -ReceiptPath $data.operational -ValidationDone -Clock (& $day 9) @gate).Reason
$out['restore-after-removal'] = (Restore-Quarantine -ReceiptPath $data.operational).Reason
Write-Result $out
"""
    out = run_quarantine(arena, remove_body, work=receipt_work, operational=receipt_operational)
    assert out["work-far-future"] == "retention-class-never-expires"
    assert out["operational-early"] == "retention-not-elapsed"
    assert out["operational-no-validation"] == "validation-pending"
    assert out["operational-no-plan"] == "plan-required"
    assert out["operational-no-token"] == "plan-sha-required"
    assert out["operational-removed"] == "removed"
    assert out["operational-again"] == "receipt-not-removable:removed"
    assert out["restore-after-removal"] == "receipt-not-restorable:removed"
    assert not payload.parent.exists()
    assert [e["event"] for e in receipt_lines(receipt_operational)] == ["quarantined", "removed"]
    assert Path(receipt_lines(receipt_work)[0]["destination"]).exists()


@needs_windows
def test_junction_inside_the_origin_is_never_followed(arena):
    external = arena["base"] / "external"
    make_tree(external, {"precious.txt": b"must survive", "inner": {"deep.txt": b"deep"}})
    source = arena["origin"] / "with_link"
    make_tree(source, {"a.txt": b"a"})
    link = source / "to_external"
    if not make_junction(link, external):
        pytest.skip("cannot create a junction here")
    external_digest = tree_digest(external)
    body = """
$strict = try { New-Plan -Items @(Get-MoveItem -Id 'j0' -Path (Join-Path $data.origin 'with_link')) | Out-Null; 'created' } catch { $_.Exception.Message }
$plan = New-Plan -Items @(Get-MoveItem -Id 'j1' -Path (Join-Path $data.origin 'with_link') -Rule 'links-unlinked')
$moved = Invoke-Move -Item $plan.items[0] -Plan $plan
Write-Result @{ moved = $moved; strict = $strict }
"""
    try:
        out = run_quarantine(arena, body)
        result = out["moved"]
        assert "links-not-unlinked" in out["strict"]
        assert result["Status"] == "refused"
        assert result["Reason"] == "reparse-inside"
        assert tree_digest(external) == external_digest
        assert (source / "a.txt").exists()
        assert os.path.lexists(link)
        assert not (arena["quarantine"] / "items").exists()
    finally:
        remove_junction(link)


@needs_windows
def test_hardlinks_inside_the_origin_are_refused_and_reported(arena):
    outside = arena["base"] / "outside.bin"
    outside.write_bytes(b"o" * 8000)
    source = arena["origin"] / "with_hardlink"
    make_tree(source, {"plain.txt": b"plain"})
    os.link(outside, source / "linked.bin")
    body = """
$plan = New-Plan -Items @(Get-MoveItem -Id 'h1' -Path (Join-Path $data.origin 'with_hardlink'))
Write-Result (Invoke-Move -Item $plan.items[0] -Plan $plan)
"""
    result = run_quarantine(arena, body)
    assert (result["Status"], result["Reason"]) == ("refused", "hardlink-inside")
    assert outside.read_bytes() == b"o" * 8000
    assert (source / "linked.bin").read_bytes() == b"o" * 8000
    assert (source / "plain.txt").exists()
    assert not (arena["quarantine"] / "items").exists()


@needs_windows
def test_long_paths_and_unicode_names_round_trip(arena):
    source = arena["origin"] / "lp"
    deep = source
    for index in range(11):
        deep = deep / (f"level{index:02d}_" + "d" * 22)
    os.makedirs(ext(deep))
    assert len(str(deep)) > 300
    with open(ext(deep / "deep.txt"), "wb") as handle:
        handle.write(b"deep content")
    unicode_dir = source / "a\u00e7\u00e3o_\u65e5\u672c\u8a9e"
    make_tree(unicode_dir, {"\U0001f600 emoji.txt": b"emoji", "caf\u00e9 \u00fcber.bin": b"u" * 4500})
    expected = tree_digest(source)
    body = """
$plan = New-Plan -Items @(Get-MoveItem -Id 'l1' -Path (Join-Path $data.origin 'lp'))
$moved = Invoke-Move -Item $plan.items[0] -Plan $plan
$restored = $null
if ($moved.Status -eq 'quarantined') { $restored = Restore-Quarantine -ReceiptPath $moved.ReceiptPath }
Write-Result @{ moved = $moved; restored = $restored }
"""
    try:
        out = run_quarantine(arena, body)
        assert out["moved"]["Status"] == "quarantined", out
        assert out["moved"]["InventorySha256"] == expected
        assert out["restored"]["Status"] == "restored", out
        assert tree_digest(source) == expected
        assert os.path.exists(ext(deep / "deep.txt"))
    finally:
        shutil.rmtree(ext(source), ignore_errors=True)
        shutil.rmtree(ext(arena["quarantine"] / "items"), ignore_errors=True)


@needs_windows
def test_read_only_files_are_moved_and_restored_with_their_attribute(arena):
    source = arena["origin"] / "ro"
    make_tree(source, {"locked.txt": b"read only data", "free.txt": b"free"})
    os.chmod(source / "locked.txt", stat.S_IREAD)
    body = """
$plan = New-Plan -Items @(Get-MoveItem -Id 'ro1' -Path (Join-Path $data.origin 'ro'))
$moved = Invoke-Move -Item $plan.items[0] -Plan $plan
$restored = Restore-Quarantine -ReceiptPath $moved.ReceiptPath
Write-Result @($moved.Status, $moved.LeftBehind, $restored.Status)
"""
    statuses = run_quarantine(arena, body)
    assert statuses == ["quarantined", 0, "restored"]
    assert (source / "locked.txt").read_bytes() == b"read only data"
    assert not os.access(source / "locked.txt", os.W_OK)
    os.chmod(source / "locked.txt", stat.S_IWRITE | stat.S_IREAD)


@needs_windows
def test_locked_file_fails_safely_and_a_later_retry_succeeds(arena):
    source = arena["origin"] / "locked_dir"
    make_tree(source, {"free.txt": b"free", "busy.bin": b"b" * 3000})
    expected = tree_digest(source)
    body = """
$plan = New-Plan -Items @(Get-MoveItem -Id 'lk1' -Path (Join-Path $data.origin 'locked_dir'))
$stream = [System.IO.File]::Open((Join-Path $data.origin 'locked_dir\\busy.bin'), 'Open', 'ReadWrite', 'None')
try { $locked = Invoke-Move -Item $plan.items[0] -Plan $plan }
finally { $stream.Dispose() }
$receiptsWhileLocked = @(Get-ChildItem -LiteralPath (Join-Path $data.quarantine 'receipts') -ErrorAction SilentlyContinue).Count
$itemsWhileLocked = @(Get-ChildItem -LiteralPath (Join-Path $data.quarantine 'items') -ErrorAction SilentlyContinue).Count
$retry = Invoke-Move -Item $plan.items[0] -Plan $plan
Write-Result @{ locked = $locked; receipts = $receiptsWhileLocked; items = $itemsWhileLocked; retry = $retry }
"""
    out = run_quarantine(arena, body)
    assert (out["locked"]["Status"], out["locked"]["Reason"]) == ("refused", "in-use")
    assert out["receipts"] == 0
    assert out["items"] == 0
    assert out["retry"]["Status"] == "quarantined"
    assert not source.exists()
    record = receipt_lines(find_receipt(arena["quarantine"], "lk1"))[0]
    assert record["inventory_sha256"] == expected


@needs_windows
def test_insufficient_space_is_refused(arena):
    source = arena["origin"] / "big"
    make_tree(source, {"f.bin": b"f" * 1000})
    body = """
$script:QuarantineFreeSpaceProvider = { param($p) [long]10 }
$plan = New-Plan -Items @(Get-MoveItem -Id 'sp1' -Path (Join-Path $data.origin 'big'))
Write-Result (Invoke-Move -Item $plan.items[0] -Plan $plan)
"""
    result = run_quarantine(arena, body)
    assert (result["Status"], result["Reason"]) == ("refused", "insufficient-space")
    assert (source / "f.bin").exists()


@needs_windows
def test_item_already_restored_is_not_quarantined_again_under_the_same_plan(arena):
    source = arena["origin"] / "again"
    make_tree(source, {"f.txt": b"again"})
    body = """
$plan = New-Plan -Items @(Get-MoveItem -Id 'ag1' -Path (Join-Path $data.origin 'again'))
$first = Invoke-Move -Item $plan.items[0] -Plan $plan
$done = Invoke-Move -Item $plan.items[0] -Plan $plan
$restored = Restore-Quarantine -ReceiptPath $first.ReceiptPath
$closed = Invoke-Move -Item $plan.items[0] -Plan $plan
Write-Result @($first.Status, $done.Status, $restored.Status, $closed.Status, $closed.Reason)
"""
    out = run_quarantine(arena, body)
    assert out == ["quarantined", "already-quarantined", "restored", "refused", "receipt-already-closed:restored"]
    assert (source / "f.txt").read_bytes() == b"again"


@needs_windows
@needs_windows_powershell
def test_quarantine_round_trip_under_windows_powershell(arena):
    source = arena["origin"] / "ps51"
    make_tree(source, STANDARD_TREE)
    expected = tree_digest(source)
    body = """
$plan = New-Plan -Items @(Get-MoveItem -Id 'w51' -Path (Join-Path $data.origin 'ps51'))
$moved = Invoke-Move -Item $plan.items[0] -Plan $plan
$restored = Restore-Quarantine -ReceiptPath $moved.ReceiptPath -Clock $clock
$measure = Get-AllocatedSize -Path $data.origin
Write-Result @{ moved = $moved.Status; restored = $restored.Status; digest = $moved.InventorySha256; measure = $measure.Complete }
"""
    out = run_quarantine(arena, body, shell="powershell")
    assert out["moved"] == "quarantined"
    assert out["restored"] == "restored"
    assert out["digest"] == expected
    assert out["measure"] is True
    assert tree_digest(source) == expected


@needs_windows
def test_allocated_size_uses_the_cluster_size_of_the_volume(arena):
    cluster = cluster_size(arena["origin"])
    sizes = {"one.bin": 1, "exact.bin": cluster, "over.bin": cluster + 1, "big.bin": 10_000, "zero.bin": 0}
    spec: dict[str, Any] = {name: b"z" * size for name, size in sizes.items()}
    spec["sub"] = {"nested.bin": b"n" * 20_001, "unicode_\u00e7\u00e3o.bin": b"u" * 12_345}
    tree = arena["origin"] / "measured"
    make_tree(tree, spec)
    all_sizes = list(sizes.values()) + [20_001, 12_345]
    body = """
$r = Get-AllocatedSize -Path (Join-Path $data.origin 'measured')
Write-Result $r
"""
    result = run_measure(arena, body)
    assert result["Complete"] is True, result
    assert result["LogicalBytes"] == sum(all_sizes)
    assert result["AllocatedBytes"] == sum(round_up(size, cluster) for size in all_sizes)
    assert result["RecoverableBytes"] == result["AllocatedBytes"]
    assert result["FileCount"] == len(all_sizes)
    assert result["ByVolume"][0]["ClusterSize"] == cluster
    assert result["CloudLogicalBytes"] == 0
    assert result["Links"] == []


@needs_windows
def test_junction_is_not_followed_and_is_attributed_to_the_right_volume(arena):
    cluster = cluster_size(arena["origin"])
    tree = arena["origin"] / "tree"
    make_tree(tree, {"inside.bin": b"i" * 10_000})
    external = arena["base"] / "ext_target"
    make_tree(external, {"far.bin": b"f" * 20_000, "back": {}})
    link = tree / "to_ext"
    cycle = tree / "to_tree"
    if not make_junction(link, external) or not make_junction(cycle, tree):
        remove_junction(link)
        pytest.skip("cannot create a junction here")
    body = """
$realVolume = $script:VolumeProvider
$realCluster = $script:ClusterSizeProvider
$script:VolumeProvider = {
    param($p)
    if ($p -like '*ext_target*') { return [pscustomobject]@{ Id = 'volume-two'; Path = 'X:\\' } }
    & $realVolume $p
}
$script:ClusterSizeProvider = {
    param($v, $p)
    if ($v.Id -eq 'volume-two') { return [long]16384 }
    & $realCluster $v $p
}
$root = Join-Path $data.origin 'tree'
$plain = Get-AllocatedSize -Path $root
$seen = New-AllocatedSeenSet
$followed = Get-AllocatedSize -Path $root -IncludeLinkTargets -SeenIds $seen
$again = Get-AllocatedSize -Path (Join-Path $data.base 'ext_target') -SeenIds $seen
$asRoot = Get-AllocatedSize -Path (Join-Path $data.origin 'tree\\to_ext')
Write-Result @{ plain = $plain; followed = $followed; again = $again; asRoot = $asRoot }
"""
    try:
        out = run_measure(arena, body)
    finally:
        remove_junction(link)
        remove_junction(cycle)
    plain, followed, again, as_root = out["plain"], out["followed"], out["again"], out["asRoot"]
    assert plain["AllocatedBytes"] == round_up(10_000, cluster)
    by_counted = {entry["Path"].lower().rsplit("\\", 1)[-1]: entry for entry in plain["Links"]}
    assert set(by_counted) == {"to_ext", "to_tree"}
    assert by_counted["to_ext"]["Counted"] == "not-followed"
    assert by_counted["to_ext"]["TargetVolume"] == "volume-two"
    assert by_counted["to_ext"]["SameVolume"] is False
    assert by_counted["to_tree"]["SameVolume"] is True
    volumes = {entry["Volume"]: entry for entry in followed["ByVolume"]}
    assert "volume-two" in volumes
    assert volumes["volume-two"]["AllocatedBytes"] == round_up(20_000, 16384) == 32768
    assert volumes["volume-two"]["ClusterSize"] == 16384
    real_volume = next(entry for key, entry in volumes.items() if key != "volume-two")
    assert real_volume["AllocatedBytes"] == round_up(10_000, cluster)
    assert followed["AllocatedBytes"] == real_volume["AllocatedBytes"] + 32768
    assert again["AllocatedBytes"] == 0
    assert again["AlreadyCountedCount"] == 1
    assert as_root["AllocatedBytes"] == 0
    assert as_root["Links"][0]["Counted"] == "not-followed"


@needs_windows
def test_cloud_files_count_only_their_logical_size_and_recover_nothing(arena):
    cluster = cluster_size(arena["origin"])
    tree = arena["origin"] / "cloudy"
    make_tree(tree, {"local.bin": b"l" * 10_000, "cloud.bin": b"c" * 50_000})
    set_attributes(tree / "cloud.bin", OFFLINE_ATTRIBUTE)
    body = """
Write-Result (Get-AllocatedSize -Path (Join-Path $data.origin 'cloudy'))
"""
    try:
        result = run_measure(arena, body)
    finally:
        set_attributes(tree / "cloud.bin", 0x80)
    assert result["CloudFileCount"] == 1
    assert result["CloudLogicalBytes"] == 50_000
    assert result["LogicalBytes"] == 60_000
    assert result["AllocatedBytes"] == round_up(10_000, cluster)
    assert result["RecoverableBytes"] == round_up(10_000, cluster)


@needs_windows
def test_hardlinks_are_counted_once_per_file_id_and_shared_ones_are_not_recoverable(arena):
    cluster = cluster_size(arena["origin"])
    tree = arena["origin"] / "linked"
    make_tree(tree, {"a.bin": b"a" * 20_000, "plain.bin": b"p" * 10_000})
    os.link(tree / "a.bin", tree / "b.bin")
    outside = arena["base"] / "outside.bin"
    outside.write_bytes(b"x" * 30_000)
    os.link(outside, tree / "shared.bin")
    body = """
Write-Result (Get-AllocatedSize -Path (Join-Path $data.origin 'linked'))
"""
    result = run_measure(arena, body)
    pair = round_up(20_000, cluster)
    plain = round_up(10_000, cluster)
    shared = round_up(30_000, cluster)
    assert result["AllocatedBytes"] == pair + plain + shared
    assert result["AlreadyCountedCount"] == 1
    assert result["HardlinkFileCount"] == 2
    assert result["SharedOutsideBytes"] == shared
    assert result["RecoverableBytes"] == pair + plain
    assert result["FileCount"] == 3


@needs_windows
def test_secret_shaped_entries_are_counted_but_never_opened_or_recovered(arena):
    cluster = cluster_size(arena["origin"])
    tree = arena["origin"] / "secretive"
    make_tree(tree, {"ok.bin": b"o" * 10_000, "server.pem": b"k" * 10_000, ".ssh": {"id_rsa": b"s" * 50_000}})
    body = """
Write-Result (Get-AllocatedSize -Path (Join-Path $data.origin 'secretive'))
"""
    result = run_measure(arena, body)
    assert result["SecretShapedCount"] == 2
    assert result["AllocatedBytes"] == 2 * round_up(10_000, cluster)
    assert result["RecoverableBytes"] == round_up(10_000, cluster)
    assert result["LogicalBytes"] == 20_000


@needs_windows
def test_long_paths_and_trailing_dot_names_are_measured(arena):
    cluster = cluster_size(arena["origin"])
    tree = arena["origin"] / "lp"
    deep = tree
    for index in range(11):
        deep = deep / ("x" * 25 + str(index))
    os.makedirs(ext(deep))
    with open(ext(deep / "deep.bin"), "wb") as handle:
        handle.write(b"d" * 15_000)
    with open(ext(tree / "trail."), "wb") as handle:
        handle.write(b"t" * 5_000)
    body = """
Write-Result (Get-AllocatedSize -Path (Join-Path $data.origin 'lp'))
"""
    try:
        result = run_measure(arena, body)
    finally:
        shutil.rmtree(ext(tree), ignore_errors=True)
    assert result["Complete"] is True, result
    assert result["AllocatedBytes"] == round_up(15_000, cluster) + round_up(5_000, cluster)
    invalid = run_measure(arena, "Write-Result (Get-AllocatedSize -Path ($data.origin + '\\nope.'))")
    assert invalid["Complete"] is False
    assert "invalid-path" in invalid["Reasons"]


@needs_windows
def test_free_space_window_uses_injected_provider_clock_and_sleep(arena):
    body = """
$samples = New-Object 'System.Collections.Generic.Queue[long]'
$samples.Enqueue(1000)
$samples.Enqueue(4000)
$provider = { param($root) [pscustomobject]@{ Free = $samples.Dequeue(); Total = 9000 } }
$ticks = New-Object 'System.Collections.Generic.Queue[datetime]'
$start = [datetime]::SpecifyKind([datetime]'2026-10-20T10:00:00', [System.DateTimeKind]::Utc)
$ticks.Enqueue($start)
$ticks.Enqueue($start.AddSeconds(45))
$tick = { $ticks.Dequeue() }
$slept = New-Object 'System.Collections.Generic.List[int]'
$sleep = { param($seconds) $slept.Add($seconds) }
$ran = $false
$window = Measure-FreeSpace -Drive 'Q' -Action { $script:ran = $true } -SettleSeconds 30 -Clock $tick -FreeSpaceProvider $provider -Sleep $sleep
$samples.Enqueue(777)
$single = Measure-FreeSpace -Drive 'Q:\\' -FreeSpaceProvider $provider -Clock { $start }
$failing = Measure-FreeSpace -Drive 'Q' -Action { throw 'boom' } -Clock { $start } -FreeSpaceProvider { param($r) [pscustomobject]@{ Free = 5; Total = 9 } }
$badDrive = $null
try { Measure-FreeSpace -Drive '..\\x' -FreeSpaceProvider $provider } catch { $badDrive = $_.Exception.Message }
Write-Result @{ window = $window; slept = @($slept); single = $single; failing = $failing; bad = $badDrive }
"""
    out = run_measure(arena, body)
    window = out["window"]
    assert window["FreeBeforeBytes"] == 1000
    assert window["FreeAfterBytes"] == 4000
    assert window["DeltaBytes"] == 3000
    assert window["WindowSeconds"] == 45
    assert window["SettleSeconds"] == 30
    assert window["ActionSucceeded"] is True
    assert out["slept"] == [30]
    assert out["single"]["FreeBytes"] == 777
    assert out["single"]["Root"] == "Q:\\"
    assert out["failing"]["ActionSucceeded"] is False
    assert out["failing"]["ActionError"] == "boom"
    assert out["bad"] == "invalid drive: ..\\x"


@needs_windows
def test_real_free_space_sample_matches_the_volume(arena):
    drive = os.path.splitdrive(str(arena["base"]))[0]
    body = """
Write-Result (Measure-FreeSpace -Drive $data.drive)
"""
    result = run_measure(arena, body)
    usage = shutil.disk_usage(drive + "\\")
    assert result["TotalBytes"] == usage.total
    assert abs(result["FreeBytes"] - usage.free) < 2 * 1024**3


@needs_windows
def test_contamination_alert_when_the_real_change_diverges_from_what_was_deleted(arena):
    gib = 1024**3
    cases = [
        {"name": "consistent", "deleted": gib, "before": 10 * gib, "after": 11 * gib},
        {"name": "within-tolerance", "deleted": gib, "before": 10 * gib, "after": 11 * gib + 50 * 1024**2},
        {"name": "more-freed", "deleted": gib, "before": 10 * gib, "after": 13 * gib},
        {"name": "less-freed", "deleted": 5 * gib, "before": 10 * gib, "after": 10 * gib + gib},
        {"name": "consumed", "deleted": gib, "before": 10 * gib, "after": 9 * gib},
        {"name": "strict", "deleted": 1000, "before": 5000, "after": 7000, "tolerance": 10, "percent": 0},
        {"name": "zero-deleted-noise", "deleted": 0, "before": 5 * gib, "after": 5 * gib + 10 * 1024**2},
        {"name": "zero-deleted-parallel", "deleted": 0, "before": 5 * gib, "after": 8 * gib},
    ]
    body = """
$out = foreach ($case in $data.cases) {
    $params = @{ Deleted = [long]$case.deleted; FreeBefore = [long]$case.before; FreeAfter = [long]$case.after }
    if ($null -ne $case.tolerance) { $params['Tolerance'] = [long]$case.tolerance }
    if ($null -ne $case.percent) { $params['TolerancePercent'] = [double]$case.percent }
    $r = Test-MeasurementContaminated @params
    [ordered]@{ name = $case.name; contaminated = $r.Contaminated; direction = $r.Direction; joint = $r.Joint; alert = $r.Alert; observed = $r.ObservedBytes }
}
$negative = $null
try { Test-MeasurementContaminated -Deleted -1 -FreeBefore 0 -FreeAfter 0 } catch { $negative = $_.Exception.Message }
Write-Result @{ cases = @($out); negative = $negative }
"""
    out = run_measure(arena, body, cases=cases)
    by_name = {entry["name"]: entry for entry in out["cases"]}
    assert by_name["consistent"]["contaminated"] is False
    assert by_name["consistent"]["alert"] is None
    assert by_name["within-tolerance"]["contaminated"] is False
    assert by_name["more-freed"]["direction"] == "more-freed"
    assert by_name["more-freed"]["joint"] is True
    assert "parallel session" in by_name["more-freed"]["alert"]
    assert by_name["less-freed"]["direction"] == "less-freed"
    assert by_name["consumed"]["direction"] == "less-freed"
    assert by_name["consumed"]["observed"] == -gib
    assert by_name["strict"]["contaminated"] is True
    assert by_name["zero-deleted-noise"]["contaminated"] is False
    assert by_name["zero-deleted-parallel"]["direction"] == "more-freed"
    assert out["negative"] == "deleted bytes must not be negative"
