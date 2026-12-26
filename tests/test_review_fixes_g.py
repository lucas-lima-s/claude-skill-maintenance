# ruff: noqa: E501
from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
import uuid
from datetime import date, datetime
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


def load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


catalog_module = load("review_g_catalog", "catalog.py")
owner = load("review_g_owner", "owner.py")
report = load("review_g_report", "report.py")
git_predicates = load("review_g_git", "git_predicates.py")

PRELUDE = r"""$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$data = Get-Content -Raw -LiteralPath $env:FIXG_DATA -Encoding UTF8 | ConvertFrom-Json
. (Join-Path $env:FIXG_SCRIPTS 'cleanup_helpers.ps1')
$script:MaintenanceConfigPath = $data.config_file
$script:UninstallProvider = { @() }
$script:ServiceProvider = { @() }
$script:ProcessProvider = { @() }
$script:InUseProvider = { [pscustomobject]@{ Complete = $true; Reason = $null; Lockers = @(); Skipped = 0 } }
$script:ExemptClock = { [datetime]::SpecifyKind([datetime]'2026-10-21T10:00:00', [System.DateTimeKind]::Utc) }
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
    param($Items, [string]$Name = 'plan')
    $hashes = Get-CurrentProvenanceHashes -ConfigPath $data.config_file -CatalogPath $data.catalog_file
    New-CleanupPlan -Path (Join-Path $data.scratch ($Name + '.json')) -Items @($Items | ForEach-Object { Add-Approval $_ }) -CodeSha256 $hashes.code -ConfigSha256 $hashes.config -CatalogSha256 $hashes.catalog -CreatedUtc $fixedTime -SyncRoots @() -Force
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
    script.write_text("\ufeff" + PRELUDE + body, encoding="utf-8")
    env = {**os.environ, "FIXG_DATA": str(data_file), "FIXG_SCRIPTS": str(SCRIPTS)}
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
        with contextlib.suppress(OSError):
            os.rmdir(link)


def age_tree(path: Path, days: int) -> None:
    fixed_clock = datetime.fromisoformat("2026-10-21T10:00:00+00:00").timestamp()
    stamp = min(time.time(), fixed_clock) - days * 86400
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
        "lastVerified": "2026-10-01",
        "status": "verified",
        "notes": "test entry",
    }
    entry.update(overrides)
    return entry


def guard_entry(entry_id: str, pattern: str, **overrides) -> dict:
    return catalog_entry(entry_id, pattern, exempt=False, neverTouch=True, **overrides)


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
        "quarantine": base / "quarantine",
        "appdata": base / "appdata",
        "config_file": base / "scratch" / "maintenance.json",
        "catalog_file": base / "scratch" / "catalog.json",
    }
    for key in ("work", "outside", "canary_dir", "scratch", "quarantine", "appdata"):
        layout[key].mkdir()
    canary = layout["canary_dir"] / "canary.txt"
    canary.write_bytes(b"canary-content-must-never-change")
    before = (canary.read_bytes(), canary.stat().st_mtime_ns)
    layout["canary"] = canary
    write_config(layout)
    write_catalog(layout, [])
    yield layout
    assert (canary.read_bytes(), canary.stat().st_mtime_ns) == before


def run(arena: dict, body: str, shell: str = "pwsh", **extra) -> Any:
    data = {key: str(value) for key, value in arena.items()}
    data.update({key: str(value) if isinstance(value, Path) else value for key, value in extra.items()})
    env = {"SKILLS_REPOS_ROOT": str(arena["base"]), "APPDATA": str(arena["appdata"])}
    return run_ps(shell, arena["scratch"], body, data, env)


@pytest.fixture(params=SHELLS)
def shell(request):
    return request.param


def make_tree(arena: dict, relative: str, days: int = 90, files: int = 2, name: str = "f") -> Path:
    target = arena["base"] / relative
    target.mkdir(parents=True)
    for index in range(files):
        (target / f"{name}{index}.bin").write_bytes(b"x" * 32)
    age_tree(target, days)
    return target


VENDOR_CATALOG = [
    catalog_entry("vendor-cache", "%REPOS_ROOT%\\work\\vendor\\cache"),
    guard_entry("vendor-keep", "%REPOS_ROOT%\\work\\vendor\\cache\\keep"),
    catalog_entry("vendor2-cache", "%REPOS_ROOT%\\work\\vendor2\\cache"),
    guard_entry("vendor2-keep", "%REPOS_ROOT%\\work\\vendor2\\cache\\keep"),
    catalog_entry("free-cache", "%REPOS_ROOT%\\work\\free\\cache"),
]


@needs_windows
def test_exempt_refuses_a_path_the_versioned_catalog_marks_never_touch(arena, shell):
    shutil.copy(ROOT / "config" / "catalog.json", arena["catalog_file"])
    crashpad = arena["appdata"] / "Claude" / "Crashpad"
    (crashpad / "reports").mkdir(parents=True)
    (crashpad / "reports" / "r1.dmp").write_bytes(b"precious")
    other = arena["appdata"] / "Other" / "Crashpad"
    (other / "reports").mkdir(parents=True)
    (other / "reports" / "r2.dmp").write_bytes(b"spool")
    age_tree(arena["appdata"], 400)
    body = r"""
$r = [ordered]@{}
$r.guarded = Get-Outcome (Invoke-SafeDelete -Path $data.crashpad -Exempt -CatalogId 'chromium-crashpad-roaming' -CatalogPath $data.catalog_file)
$r.other = Get-Outcome (Invoke-SafeDelete -Path $data.other -Exempt -CatalogId 'chromium-crashpad-roaming' -CatalogPath $data.catalog_file)
Write-Result $r
"""
    out = run(arena, body, shell=shell, crashpad=crashpad, other=other)
    assert out["guarded"] == {"status": "REFUSED", "reason": "never-touch:agent-desktop-crashpad"}
    assert (crashpad / "reports" / "r1.dmp").read_bytes() == b"precious"
    assert out["other"]["status"] == "removed"
    assert not other.exists()


@needs_windows
def test_exempt_refuses_a_parent_of_a_never_touch_descendant(arena, shell):
    write_catalog(arena, VENDOR_CATALOG)
    parent = make_tree(arena, "work/vendor/cache", files=1)
    keep = parent / "keep"
    keep.mkdir()
    (keep / "precious.db").write_bytes(b"precious")
    age_tree(parent, 90)
    free = make_tree(arena, "work/free/cache")
    body = r"""
$r = [ordered]@{}
$r.parent = Get-Outcome (Invoke-SafeDelete -Path $data.parent -Exempt -CatalogId 'vendor-cache' -CatalogPath $data.catalog_file)
$r.free = Get-Outcome (Invoke-SafeDelete -Path $data.free -Exempt -CatalogId 'free-cache' -CatalogPath $data.catalog_file)
Write-Result $r
"""
    out = run(arena, body, shell=shell, parent=parent, free=free)
    assert out["parent"] == {"status": "REFUSED", "reason": "never-touch:vendor-keep"}
    assert (keep / "precious.db").read_bytes() == b"precious"
    assert out["free"]["status"] == "removed"


@needs_windows
def test_exempt_refuses_a_descendant_of_a_never_touch_ancestor(arena, shell):
    write_catalog(
        arena,
        [
            catalog_entry("deep-cache", "%REPOS_ROOT%\\work\\state\\**\\cache"),
            guard_entry("state", "%REPOS_ROOT%\\work\\state"),
        ],
    )
    target = make_tree(arena, "work/state/app/cache")
    body = r"""
Write-Result (Get-Outcome (Invoke-SafeDelete -Path $data.target -Exempt -CatalogId 'deep-cache' -CatalogPath $data.catalog_file))
"""
    out = run(arena, body, shell=shell, target=target)
    assert out == {"status": "REFUSED", "reason": "never-touch:state"}
    assert (target / "f0.bin").exists()


@needs_windows
def test_plan_items_and_quarantine_moves_may_not_overlap_a_never_touch_entry(arena, shell):
    write_catalog(arena, VENDOR_CATALOG)
    parent = make_tree(arena, "work/vendor/cache", files=1)
    keep = parent / "keep"
    keep.mkdir()
    (keep / "precious.db").write_bytes(b"precious")
    age_tree(parent, 90)
    free = make_tree(arena, "work/free/cache")
    second = make_tree(arena, "work/vendor2/cache", files=1)
    (second / "keep").mkdir()
    (second / "keep" / "precious.db").write_bytes(b"precious")
    age_tree(second, 90)
    body = r"""
$plan = New-TestPlan -Items @(
    @{ id = 'guarded'; path = $data.parent; action = 'delete'; recovery = 'regenerable' },
    @{ id = 'free'; path = $data.free; action = 'delete'; recovery = 'regenerable' },
    @{ id = 'moved'; path = $data.second; action = 'move'; recovery = 'quarantine'; destination = $data.quarantine }
)
$r = [ordered]@{}
$r.guarded = Get-Outcome (Invoke-SafeDelete -Path $data.parent -Plan $plan -ItemId 'guarded')
$moved = $plan.items | Where-Object { $_.id -eq 'moved' }
$r.moved = Get-Outcome (Move-ToQuarantine -Path $moved.path -QuarantineRoot $data.quarantine -PlanItem $moved -Plan $plan -IsSameVolume { param($a, $b) $false })
$r.free = Get-Outcome (Invoke-SafeDelete -Path $data.free -Plan $plan -ItemId 'free')
Write-Result $r
"""
    out = run(arena, body, shell=shell, parent=parent, free=free, second=second)
    assert out["guarded"] == {"status": "REFUSED", "reason": "never-touch:vendor-keep"}
    assert out["moved"] == {"status": "refused", "reason": "never-touch:vendor2-keep"}
    assert out["free"]["status"] == "removed"
    assert (keep / "precious.db").read_bytes() == b"precious"
    assert (second / "keep" / "precious.db").read_bytes() == b"precious"


@needs_windows
def test_an_unreadable_or_malformed_catalog_fails_closed_for_plan_items_and_exempt(arena, shell):
    target = make_tree(arena, "work/free/cache")
    write_catalog(arena, [catalog_entry("free-cache", "%REPOS_ROOT%\\work\\free\\cache")])
    body = r"""
$plan = New-TestPlan -Items @(@{ id = 'a'; path = $data.target; action = 'delete'; recovery = 'regenerable' })
$entries = @(
    [ordered]@{ id = 'free-cache'; pattern = '%REPOS_ROOT%\work\free\cache'; type = 'cache'; minAgeDays = 30; exempt = $true; regenCost = 'low'; ownerCheck = 'process'; neverTouch = $false; lastVerified = '2026-10-01'; status = 'verified'; notes = 'x' },
    [ordered]@{ id = 'broken'; pattern = '%REPOS_ROOT%\work\other'; type = 'cache'; minAgeDays = 30; exempt = $false; regenCost = 'low'; ownerCheck = 'process'; neverTouch = 'yes'; lastVerified = '2026-10-01'; status = 'verified'; notes = 'x' }
)
$text = ConvertTo-Json -InputObject ([ordered]@{ schemaVersion = 1; entries = $entries }) -Depth 6
[System.IO.File]::WriteAllText($data.catalog_file, $text)
$r = [ordered]@{}
$r.exempt_string = Get-Outcome (Invoke-SafeDelete -Path $data.target -Exempt -CatalogId 'free-cache' -CatalogPath $data.catalog_file)
[System.IO.File]::WriteAllText($data.catalog_file, '{ not json')
$r.plan_corrupt = Get-Outcome (Invoke-SafeDelete -Path $data.target -Plan $plan -ItemId 'a')
Write-Result $r
"""
    out = run(arena, body, shell=shell, target=target)
    assert out["exempt_string"] == {"status": "REFUSED", "reason": "catalog-invalid"}
    assert out["plan_corrupt"] == {"status": "REFUSED", "reason": "catalog-invalid"}
    assert (target / "f0.bin").exists()


@needs_windows
def test_a_missing_catalog_file_fails_closed_for_plan_items(arena, shell):
    target = make_tree(arena, "work/free/cache")
    write_catalog(arena, [catalog_entry("free-cache", "%REPOS_ROOT%\\work\\free\\cache")])
    body = r"""
$plan = New-TestPlan -Items @(@{ id = 'a'; path = $data.target; action = 'delete'; recovery = 'regenerable' })
Remove-Item -LiteralPath $data.catalog_file
Write-Result (Get-Outcome (Invoke-SafeDelete -Path $data.target -Plan $plan -ItemId 'a'))
"""
    out = run(arena, body, shell=shell, target=target)
    assert out == {"status": "REFUSED", "reason": "catalog-invalid"}
    assert (target / "f0.bin").exists()


PARITY_CATALOG = [
    catalog_entry("cand-vendor", "%REPOS_ROOT%\\vendor\\cache"),
    guard_entry("guard-vendor-keep", "%REPOS_ROOT%\\vendor\\cache\\keep"),
    catalog_entry("cand-app", "%REPOS_ROOT%\\app\\**\\crash"),
    guard_entry("guard-app-state", "%REPOS_ROOT%\\app\\*\\state"),
    catalog_entry("cand-wide", "%REPOS_ROOT%\\wide\\**\\cache"),
    guard_entry("guard-wide-data", "%REPOS_ROOT%\\wide\\a\\data"),
    catalog_entry("cand-w2", "%REPOS_ROOT%\\w2\\a"),
    guard_entry("guard-w2-data", "%REPOS_ROOT%\\w2\\a\\data"),
    catalog_entry("cand-deep", "%REPOS_ROOT%\\deep\\**\\cache"),
    guard_entry("guard-deep-locked", "%REPOS_ROOT%\\deep\\**\\locked"),
    catalog_entry("cand-misc", "%REPOS_ROOT%\\misc\\cache\\k*p"),
    guard_entry("guard-misc-star", "%REPOS_ROOT%\\misc\\cache\\k?ep"),
]
PARITY_CASES = [
    "vendor\\cache",
    "app\\x\\crash",
    "app\\state\\crash",
    "app\\foo\\state\\crash",
    "wide\\a\\data\\cache",
    "wide\\a\\cache",
    "wide\\b\\cache",
    "WIDE\\A\\DATA\\CACHE",
    "w2\\a",
    "deep\\x\\cache",
    "misc\\cache\\keep",
    "misc\\cache\\kxep",
    "misc\\cache\\kp",
    "misc\\cache\\kaaap",
]


def python_refuses(root: Path, relative: str) -> bool:
    target = str(root / relative)
    env = {"%REPOS_ROOT%": str(root)}
    wrapped = {"schemaVersion": 1, "entries": PARITY_CATALOG}
    results = catalog_module.match_entries([target], wrapped, date(2026, 10, 21), datetime(2026, 10, 21, 12), env)
    wanted = target.replace("\\", "/").lower()
    return any(item.path.replace("\\", "/").lower() == wanted and item.decision == "never-touch" for item in results)


@needs_windows
def test_never_touch_overlap_is_the_same_in_python_and_powershell(arena, shell):
    repos = arena["base"] / "repos"
    repos.mkdir()
    write_catalog(arena, PARITY_CATALOG)
    expected = {case: python_refuses(repos, case) for case in PARITY_CASES}
    assert any(expected.values()) and not all(expected.values())
    body = r"""
$document = Get-CatalogDocument -CatalogPath $data.catalog_file
$r = New-Object 'System.Collections.Generic.List[bool]'
foreach ($case in $data.cases) {
    $path = Join-Path $data.repos $case
    $verdict = Get-NeverTouchRefusal -Document $document -ResolvedPath $path
    $r.Add([bool]($null -ne $verdict -and ([string]$verdict).StartsWith('never-touch:')))
}
Write-Result @{ verdicts = $r.ToArray() }
"""
    env = {"SKILLS_REPOS_ROOT": str(repos)}
    data: dict[str, Any] = {key: str(value) for key, value in arena.items()}
    data.update({"repos": str(repos), "cases": PARITY_CASES})
    out = run_ps(shell, arena["scratch"], body, data, env)
    assert dict(zip(PARITY_CASES, out["verdicts"], strict=True)) == expected


@needs_windows
def test_never_touch_overlap_ignores_entries_whose_root_variable_is_unset(arena):
    write_catalog(arena, [guard_entry("guard", "%REPOS_ROOT%\\work\\state")])
    body = r"""
$document = Get-CatalogDocument -CatalogPath $data.catalog_file
Write-Result @{ verdict = [string](Get-NeverTouchRefusal -Document $document -ResolvedPath (Join-Path $data.base 'work\state\x')) }
"""
    out = run(arena, body, base=arena["base"])
    assert out["verdict"] == "never-touch:guard"
    data = {key: str(value) for key, value in arena.items()}
    unset = run_ps("pwsh", arena["scratch"], body, data, {"SKILLS_REPOS_ROOT": ""})
    assert unset["verdict"] == ""


def effective_lists() -> dict[str, set[str]]:
    def norm(items) -> set[str]:
        return {str(item).replace("\\", "/").casefold() for item in items}

    return {
        "denycore.json": norm(json.loads((SCRIPTS / "denycore.json").read_text(encoding="utf-8"))["secret_names"]),
        "git_predicates": norm(git_predicates.effective_secret_patterns()[0]),
        "report": norm(report.load_secret_shapes()),
        "catalog": norm(catalog_module._secret_shapes()),
    }


def test_the_four_secret_lists_are_one_list():
    lists = effective_lists()
    reference = lists["denycore.json"]
    for name, effective in lists.items():
        assert effective == reference, (name, sorted(effective ^ reference))
    for name in (
        "wallet.dat",
        "*.tfvars",
        "terraform.tfvars",
        "secrets.json",
        ".vault-token",
        "*.ovpn",
        "service-account*.json",
        "*.kdbx",
    ):
        assert name in reference


def test_the_embedded_floors_carry_the_whole_list(tmp_path):
    declared = {
        name.replace("\\", "/").casefold()
        for name in json.loads((SCRIPTS / "denycore.json").read_text(encoding="utf-8"))["secret_names"]
    }
    floors = {
        "git_predicates": git_predicates.SECRET_NAME_FLOOR,
        "report": report.SECRET_FLOOR,
        "catalog": catalog_module.SECRET_SEGMENTS,
    }
    for name, floor in floors.items():
        assert {item.replace("\\", "/").casefold() for item in floor} == declared, name
    missing = tmp_path / "absent.json"
    assert {item.casefold() for item in report.load_secret_shapes(missing)} == {
        item.replace("\\", "/").casefold() for item in report.SECRET_FLOOR
    }


def sample_name(pattern: str) -> str:
    return pattern.replace("*", "x").replace("?", "x")


def test_every_component_treats_every_listed_shape_as_a_secret():
    redactor = report.Redactor()
    for pattern in sorted(effective_lists()["denycore.json"]):
        sample = sample_name(pattern)
        assert git_predicates.is_secret_shaped(sample.split("/")[-1], relative=sample), pattern
        assert redactor.is_secret("work/" + sample), pattern
        relative = ["work", *sample.split("/")]
        assert catalog_module._secret_relative([part.lower() for part in relative]), pattern


@needs_windows
def test_the_helper_denies_every_listed_shape_and_its_floor_equals_the_list(arena, shell):
    patterns = sorted(json.loads((SCRIPTS / "denycore.json").read_text(encoding="utf-8"))["secret_names"])
    samples = [sample_name(pattern) for pattern in patterns]
    body = r"""
$core = Get-DenyCore
$normalize = { param($items) @($items | ForEach-Object { $_.Replace('\', '/').ToLowerInvariant() } | Sort-Object -Unique) }
$denials = [ordered]@{}
foreach ($sample in $data.samples) {
    $denials[$sample] = [string](Get-DeleteDenial -Path (Join-Path $data.work ('x\' + $sample)))
}
Write-Result ([ordered]@{
    effective = (& $normalize $core.SecretNames)
    floor = (& $normalize $script:DenyFloorSecretNames)
    denials = $denials
})
"""
    out = run(arena, body, shell=shell, samples=samples)
    declared = sorted({pattern.replace("\\", "/").casefold() for pattern in patterns})
    assert sorted(out["effective"]) == declared
    assert sorted(out["floor"]) == declared
    assert all(reason == "secret-shape" for reason in out["denials"].values()), out["denials"]


def uninstall_base(match: Any) -> dict[str, Any]:
    status = {name: "ok" for name in owner.REQUIRED_COLLECTORS}
    return {
        "path": "%LOCALAPPDATA%\\AppA",
        "path_access": "present",
        "path_depth_ok": True,
        "root_kind": "appdata",
        "uninstall_entries_match": match,
        "services": [],
        "scheduled_tasks": [],
        "shortcuts": [],
        "running_processes": [],
        "registry_references": [],
        "config_references": [],
        "appx_family": "none",
        "tool_paths": [],
        "windows_installer_dirs": [],
        "public_windows_folder_list": ["Microsoft", "Temp"],
        "parent_of_active_program": False,
        "other_account": False,
        "secret_shape": False,
        "link_state": "none",
        "collector_status": status,
        "name_short_or_generic": False,
        "age_days": 400,
        "allowed_age": 30,
        "last_write_sentinel": None,
    }


FULL_MAP = {"exact": False, "name_prefix": False, "icon_or_command": False}
HOSTILE_UNINSTALL_MAPS = {
    "upper case key": {"EXACT": True},
    "capitalized keys": {"Exact": True, "Name_Prefix": True},
    "wrong shape": {"match": "exact"},
    "empty map": {},
    "empty key": {"": True, **FULL_MAP},
    "unknown key": {**FULL_MAP, "extra": False},
    "missing key": {"exact": False, "name_prefix": False},
    "singular process key": {"running_process": True},
    "integer flag": {**FULL_MAP, "icon_or_command": 0},
    "none flag": {**FULL_MAP, "name_prefix": None},
    "list": [FULL_MAP],
    "bool": False,
    "text": "none",
    "null": None,
}


@pytest.mark.parametrize("label", sorted(HOSTILE_UNINSTALL_MAPS))
def test_a_hostile_uninstall_map_is_unknown_and_never_a_candidate(label):
    result = owner.classify_residue(uninstall_base(HOSTILE_UNINSTALL_MAPS[label]))
    assert result["verdict"] == "unknown", label
    assert "invalid_fact:uninstall_entries_match" in result["signals"], label
    assert result["verdict"] != "candidate"


def test_the_strict_uninstall_map_still_accepts_the_complete_shape():
    assert owner.classify_residue(uninstall_base(dict(FULL_MAP)))["verdict"] == "candidate"
    assert owner.classify_residue(uninstall_base({**FULL_MAP, "name_prefix": True}))["verdict"] == "review"


def test_a_truthy_string_flag_still_vetoes_instead_of_passing():
    result = owner.classify_residue(uninstall_base({**FULL_MAP, "exact": "false"}))
    assert result["verdict"] == "keep"
    assert "invalid_fact:uninstall_entries_match" in result["signals"]


@pytest.mark.parametrize("key", ["running_process", "Running_Processes", "RUNNING_PROCESSES", "service", "uninstall"])
def test_an_unknown_top_level_fact_is_unknown_never_a_candidate(key):
    facts = uninstall_base(dict(FULL_MAP))
    facts[key] = [{"name": "svc"}]
    result = owner.classify_residue(facts)
    assert result["verdict"] == "unknown"
    assert f"invalid_fact:{key}" in result["signals"]


def test_every_documented_fact_is_known():
    assert set(uninstall_base(dict(FULL_MAP))) <= owner.KNOWN_FACTS
    assert {"independence_proven", "independent_proof", "stale_owner_days"} <= owner.KNOWN_FACTS


def test_a_malformed_map_cannot_hide_a_true_flag():
    result = owner.classify_residue(uninstall_base({**FULL_MAP, "exact": True, "extra": 1}))
    assert result["verdict"] == "keep"
    assert "uninstall_entry_exact" in result["vetoes"]


@pytest.mark.parametrize(
    "tool_path",
    [
        "\\\\?\\%LOCALAPPDATA%\\AppA",
        "%LOCALAPPDATA%\\AppA ",
        "%LOCALAPPDATA%\\AppA.",
        "%LOCALAPPDATA%/AppA/",
        "  %LOCALAPPDATA%\\AppA\\store  ",
        "%LOCALAPPDATA%\\APPA\\",
    ],
)
def test_tool_paths_are_compared_after_removing_long_prefixes_and_trailing_dots_and_spaces(tool_path):
    facts = uninstall_base(dict(FULL_MAP))
    facts["tool_paths"] = [tool_path]
    result = owner.classify_residue(facts)
    assert result["verdict"] == "keep"
    assert "tool_managed_path" in result["vetoes"]


def test_a_related_path_still_differs_from_a_sibling_after_normalization():
    facts = uninstall_base(dict(FULL_MAP))
    facts["tool_paths"] = ["\\\\?\\%LOCALAPPDATA%\\AppAB"]
    assert owner.classify_residue(facts)["verdict"] == "candidate"


HOLDER = (
    "import ctypes, sys\n"
    "from ctypes import wintypes\n"
    "kernel = ctypes.WinDLL('kernel32', use_last_error=True)\n"
    "kernel.CreateFileW.restype = wintypes.HANDLE\n"
    "kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]\n"
    "handle = kernel.CreateFileW(sys.argv[1], 0xC0000000, 7, None, 3, 0x80, None)\n"
    "assert handle not in (None, ctypes.c_void_p(-1).value), ctypes.get_last_error()\n"
    "print('ready', flush=True)\n"
    "sys.stdin.read()\n"
    "kernel.CloseHandle(handle)\n"
)


@contextlib.contextmanager
def hold(path: Path):
    process = subprocess.Popen(
        [sys.executable, "-c", HOLDER, str(path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert process.stdout is not None
        assert process.stdout.readline().strip() == "ready"
        yield process
    finally:
        if process.stdin is not None:
            process.stdin.close()
        process.wait(timeout=30)
        if process.stdout is not None:
            process.stdout.close()


def stamp(path: Path, age_seconds: int) -> None:
    moment = time.time() - age_seconds
    os.utime(path, (moment, moment))


@needs_windows
def test_the_probe_detects_a_file_another_process_holds_open_with_shared_read_write(arena, shell):
    victim = make_tree(arena, "work/a/cache", files=3)
    write_catalog(arena, [catalog_entry("c-ok", "%REPOS_ROOT%\\work\\**\\cache")])
    write_config(arena, in_use_guard=True)
    body = r"""
$probe = Get-PathFileProbe -Path $data.victim
$assessment = Get-InUseAssessment -Path $data.victim
$busy = Get-Outcome (Invoke-SafeDelete -Path $data.victim -Exempt -CatalogId 'c-ok' -CatalogPath $data.catalog_file)
Write-Result @{ lockers = @($probe.Lockers).Count; complete = $probe.Complete; verdict = [string]$assessment.Verdict; busy = $busy; present = (Test-Path -LiteralPath (Join-Path $data.victim 'f1.bin')) }
"""
    with hold(victim / "f1.bin"):
        out = run(arena, body, shell=shell, victim=victim)
    assert out["lockers"] == 1
    assert out["verdict"] == "in-use"
    assert out["busy"] == {"status": "REFUSED", "reason": "in-use"}
    assert out["present"] is True
    free = run(
        arena,
        r"""Write-Result (Get-Outcome (Invoke-SafeDelete -Path $data.victim -Exempt -CatalogId 'c-ok' -CatalogPath $data.catalog_file))""",
        shell=shell,
        victim=victim,
    )
    assert free["status"] == "removed"
    assert not victim.exists()


@needs_windows
def test_the_probe_catches_what_the_real_handle_scan_skips(arena, shell):
    victim = make_tree(arena, "work/a/cache", files=2)
    write_catalog(arena, [catalog_entry("c-ok", "%REPOS_ROOT%\\work\\**\\cache")])
    write_config(arena, in_use_guard=True, in_use_max_pending=100000, in_use_budget_seconds=120)
    body = r"""
$script:InUseProvider = $null
$scan = Get-PathLockScan -Path $data.victim -MaxPending 100000 -BudgetSeconds 120 -Fresh
$busy = Get-Outcome (Invoke-SafeDelete -Path $data.victim -Exempt -CatalogId 'c-ok' -CatalogPath $data.catalog_file)
Write-Result @{ busy = $busy; scan_lockers = @($scan.Lockers).Count }
"""
    with hold(victim / "f0.bin"):
        out = run(arena, body, shell=shell, victim=victim)
    assert out["scan_lockers"] == 0
    assert out["busy"] == {"status": "REFUSED", "reason": "in-use"}
    assert (victim / "f0.bin").exists()


@needs_windows
def test_the_probe_sample_is_deterministic_newest_first_and_a_cut_is_inconclusive(arena, shell):
    victim = make_tree(arena, "work/a/cache", files=5)
    for index in range(5):
        stamp(victim / f"f{index}.bin", 1000 * (index + 1))
    write_catalog(arena, [catalog_entry("c-ok", "%REPOS_ROOT%\\work\\**\\cache")])
    body = r"""
$r = [ordered]@{}
foreach ($limit in 1, 3, 5, 6) {
    $probe = Get-PathFileProbe -Path $data.victim -MaxFiles $limit
    $r["l$limit"] = [ordered]@{ complete = $probe.Complete; reason = [string]$probe.Reason; lockers = @($probe.Lockers).Count; probed = $probe.Probed }
}
Write-Result $r
"""
    with hold(victim / "f0.bin"):
        newest_held = run(arena, body, shell=shell, victim=victim)
    assert newest_held["l1"]["lockers"] == 1
    assert newest_held["l3"]["lockers"] == 1
    assert newest_held["l5"]["lockers"] == 1
    with hold(victim / "f4.bin"):
        oldest_held = run(arena, body, shell=shell, victim=victim)
    assert oldest_held["l1"] == {"complete": False, "reason": "probe-limit", "lockers": 0, "probed": 1}
    assert oldest_held["l3"] == {"complete": False, "reason": "probe-limit", "lockers": 0, "probed": 3}
    assert oldest_held["l5"]["lockers"] == 1
    assert oldest_held["l6"]["lockers"] == 1
    nothing_held = run(arena, body, shell=shell, victim=victim)
    assert nothing_held["l1"] == {"complete": False, "reason": "probe-limit", "lockers": 0, "probed": 1}
    assert nothing_held["l5"] == {"complete": True, "reason": "", "lockers": 0, "probed": 5}
    assert nothing_held["l6"] == {"complete": True, "reason": "", "lockers": 0, "probed": 5}


@needs_windows
def test_a_cut_probe_refuses_the_delete_as_in_use_unknown_and_the_config_limit_applies(arena, shell):
    victim = make_tree(arena, "work/a/cache", files=4)
    write_catalog(arena, [catalog_entry("c-ok", "%REPOS_ROOT%\\work\\**\\cache")])
    write_config(arena, in_use_guard=True, in_use_probe_max_files=2)
    body = r"""
Write-Result (Get-Outcome (Invoke-SafeDelete -Path $data.victim -Exempt -CatalogId 'c-ok' -CatalogPath $data.catalog_file))
"""
    cut = run(arena, body, shell=shell, victim=victim)
    assert cut == {"status": "REFUSED", "reason": "in-use-unknown"}
    assert (victim / "f0.bin").exists()
    write_config(arena, in_use_guard=True, in_use_probe_max_files=4)
    wide = run(arena, body, shell=shell, victim=victim)
    assert wide["status"] == "removed"
    assert not victim.exists()


@needs_windows
def test_the_probe_does_not_follow_links_out_of_the_item(arena, shell):
    victim = make_tree(arena, "work/a/cache", files=1)
    outside = arena["outside"] / "held"
    outside.mkdir()
    (outside / "busy.bin").write_bytes(b"busy")
    link = victim / "link"
    make_junction(link, outside)
    body = r"""
$probe = Get-PathFileProbe -Path $data.victim
Write-Result @{ lockers = @($probe.Lockers).Count; complete = $probe.Complete; skipped = $probe.Skipped; probed = $probe.Probed }
"""
    try:
        with hold(outside / "busy.bin"):
            out = run(arena, body, shell=shell, victim=victim)
    finally:
        drop_junction(link)
    assert out == {"lockers": 0, "complete": True, "skipped": 1, "probed": 1}
    assert (outside / "busy.bin").exists()


@needs_windows
def test_the_probe_handles_a_single_file_and_an_empty_directory(arena, shell):
    single = arena["work"] / "one.bin"
    single.write_bytes(b"x")
    empty = arena["work"] / "empty"
    empty.mkdir()
    body = r"""
$file = Get-PathFileProbe -Path $data.single
$directory = Get-PathFileProbe -Path $data.empty
$missing = Get-PathFileProbe -Path (Join-Path $data.work 'missing')
Write-Result @{ file = @($file.Complete, $file.Probed); directory = @($directory.Complete, $directory.Probed); missing = @($missing.Complete, [string]$missing.Reason) }
"""
    out = run(arena, body, shell=shell, single=single, empty=empty)
    assert out["file"] == [True, 1]
    assert out["directory"] == [True, 0]
    assert out["missing"] == [False, "probe-unreadable"]
