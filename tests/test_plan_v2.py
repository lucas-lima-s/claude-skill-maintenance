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

needs_windows = pytest.mark.skipif(not (HAS_PWSH and WINDOWS), reason="needs pwsh on Windows")
needs_both_shells = pytest.mark.skipif(
    not (HAS_PWSH and HAS_WINDOWS_POWERSHELL and WINDOWS), reason="needs both PowerShell editions on Windows"
)

SHA_A = "a" * 64
SHA_B = "b" * 64
SHA_C = "c" * 64
SHA_F = "f" * 64
STAMP = "2026-10-20T10:00:00.0000000Z"

PRELUDE = """$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$data = Get-Content -Raw -LiteralPath $env:PLAN_V2_DATA -Encoding UTF8 | ConvertFrom-Json
. (Join-Path $env:PLAN_V2_SCRIPTS 'plan.ps1')
$fixedTime = [datetime]::SpecifyKind([datetime]'2026-10-20T10:00:00', [System.DateTimeKind]::Utc)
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
    param($Path, $Items, [hashtable]$Extra = @{}, [switch]$Raw)
    $list = if ($Raw) { @($Items) } else { @($Items | ForEach-Object { Add-Approval $_ }) }
    $call = @{
        Path = $Path
        Items = $list
        CodeSha256 = ('a' * 64)
        ConfigSha256 = ('b' * 64)
        CatalogSha256 = ('c' * 64)
        CreatedUtc = $fixedTime
        SyncRoots = @()
    }
    foreach ($key in $Extra.Keys) { $call[$key] = $Extra[$key] }
    New-CleanupPlan @call
}
function Try-Plan($Items, $Name, [hashtable]$Extra = @{}, [switch]$Raw) {
    try {
        $target = Join-Path $data.scratch ($Name + '.json')
        $null = New-TestPlan -Path $target -Items $Items -Extra $Extra -Raw:$Raw
        return 'created'
    }
    catch { return $_.Exception.Message }
}
function Get-Verdict($Plan, $ItemId, [hashtable]$Extra = @{}) {
    $call = @{ Plan = $Plan; ItemId = $ItemId; SyncRoots = @() }
    foreach ($key in $Extra.Keys) { $call[$key] = $Extra[$key] }
    $v = Test-PlanItemExecutable @call
    [ordered]@{ ok = $v.Ok; reason = $v.Reason }
}
function Read-Plan($Name) {
    Get-Content -Raw -LiteralPath (Join-Path $data.scratch ($Name + '.json')) | ConvertFrom-Json
}
"""


def run_ps(shell: str, workdir: Path, body: str, data: dict) -> dict:
    workdir.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex
    data_file = workdir / f"data_{token}.json"
    data_file.write_text(json.dumps(data), encoding="utf-8")
    script = workdir / f"run_{token}.ps1"
    script.write_text(PRELUDE + body, encoding="utf-8")
    env = {**os.environ, "PLAN_V2_DATA": str(data_file), "PLAN_V2_SCRIPTS": str(SCRIPTS)}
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


def canonical_hash(plan: dict) -> str:
    body = {key: value for key, value in plan.items() if key != "plan_sha256"}
    text = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def seal(plan: dict) -> dict:
    plan["plan_sha256"] = canonical_hash(plan)
    return plan


def write_plan(path: Path, plan: dict) -> str:
    path.write_text(json.dumps(plan, indent=2), encoding="utf-8")
    return str(path)


def forged_item(item_id: str, path: str, kind: str, **overrides) -> dict:
    item = {
        "id": item_id,
        "path": path,
        "kind": kind,
        "action": "delete",
        "bytes": 0,
        "mtime_utc": STAMP,
        "recovery": "regenerable",
        "catalog_id": None,
        "rule": None,
        "backup": None,
        "destination": None,
        "approved_identity": None,
        "decision": "approved",
        "decided_by": "reviewer",
        "decided_utc": STAMP,
        "evidence_state": "ok",
        "links_inside": 0,
        "secret_shaped": 0,
        "protected_count": 0,
        "unverifiable": 0,
    }
    item.update(overrides)
    return item


def forged_plan(items: list[dict], **overrides) -> dict:
    plan = {
        "version": 2,
        "created_utc": STAMP,
        "hashes": {"code_sha256": SHA_A, "config_sha256": SHA_B, "catalog_sha256": SHA_C},
        "frozen_list_sha256": None,
        "items": items,
    }
    plan.update(overrides)
    return seal(plan)


def make_junction(link: Path, target: Path) -> bool:
    created = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, text=True, check=False
    )
    return created.returncode == 0


@pytest.fixture(params=SHELLS)
def shell(request):
    return request.param


@pytest.fixture
def arena(tmp_path):
    base = tmp_path.resolve()
    work = base / "work"
    work.mkdir()
    canary = work / "canary.bin"
    canary.write_bytes(b"canary" * 10)
    (work / "target.bin").write_bytes(b"x" * 100)
    tree = work / "tree"
    (tree / "sub").mkdir(parents=True)
    (tree / "a.txt").write_bytes(b"a" * 10)
    (tree / "sub" / "b.txt").write_bytes(b"b" * 20)
    empty = work / "empty"
    empty.mkdir()
    synced = base / "synced"
    synced.mkdir()
    scratch = base / "scratch"
    scratch.mkdir()
    return {
        "base": base,
        "work": work,
        "canary": canary,
        "file": work / "target.bin",
        "tree": tree,
        "empty": empty,
        "synced": synced,
        "scratch": scratch,
        "plan": base / "plan.json",
    }


def data_for(arena: dict, **extra) -> dict:
    data = {
        "base": str(arena["base"]),
        "work": str(arena["work"]),
        "file": str(arena["file"]),
        "tree": str(arena["tree"]),
        "empty": str(arena["empty"]),
        "synced": str(arena["synced"]),
        "scratch": str(arena["scratch"]),
        "plan": str(arena["plan"]),
    }
    data.update({key: str(value) if isinstance(value, Path) else value for key, value in extra.items()})
    return data


def assert_canary(arena: dict) -> None:
    assert arena["canary"].read_bytes() == b"canary" * 10
    assert arena["file"].exists()
    assert arena["tree"].exists()


IDENTITY_CASES = [
    ("docker-rmi", "sha256:" + "a" * 64, "created"),
    ("docker-rmi", "abcdef012345", "identity-invalid"),
    ("docker-rmi", None, "identity-missing"),
    ("docker-rmi", "", "identity-missing"),
    ("docker-rmi", "ABCDEF012345", "identity-invalid"),
    ("docker-rmi", "abcdef01234", "identity-invalid"),
    ("docker-rmi", "sha256:abc", "identity-invalid"),
    ("docker-rmi", "latest", "identity-invalid"),
    ("docker-volume-rm", "my_volume-1.x", "created"),
    ("docker-volume-rm", "my_volume-1.x|2026-10-01T00:00:00Z", "created"),
    ("docker-volume-rm", "my_volume-1.x|yesterday", "identity-invalid"),
    ("docker-volume-rm", None, "identity-missing"),
    ("docker-volume-rm", "../escape", "identity-invalid"),
    ("docker-volume-rm", "-leading", "identity-invalid"),
    ("docker-volume-rm", "has space", "identity-invalid"),
    ("git-update-ref-delete", "1" * 40, "created"),
    ("git-update-ref-delete", "1" * 64, "created"),
    ("git-update-ref-delete", "1" * 41, "identity-invalid"),
    ("git-update-ref-delete", "1" * 39, "identity-invalid"),
    ("git-update-ref-delete", "main", "identity-invalid"),
    ("git-update-ref-delete", None, "identity-missing"),
    ("git-push-delete", "e" * 40, "created"),
    ("git-push-delete", "E" * 40, "identity-invalid"),
    ("git-push-delete", None, "identity-missing"),
    ("git-branch-delete", "2" * 40, "created"),
    ("git-branch-delete", "feature/x", "identity-invalid"),
    ("registry-delete", "HKCU:\\Software\\Vendor\\App", "created"),
    ("registry-delete", "HKEY_CURRENT_USER\\Software\\Vendor", "created"),
    ("registry-delete", "HKCU:\\Software\\Vendor\\App|" + "c" * 64, "created"),
    ("registry-delete", "HKCU:\\Software\\Vendor\\App|short", "identity-invalid"),
    ("registry-delete", "HKCU:\\Software\\*", "identity-invalid"),
    ("registry-delete", "Software\\Vendor", "identity-invalid"),
    ("registry-delete", "HKCU:\\", "identity-invalid"),
    ("registry-delete", None, "identity-missing"),
    ("docker-builder-prune", "2026-10-01T00:00:00Z", "created"),
    ("docker-builder-prune", "2026-10-01T00:00:00.1234567Z", "created"),
    ("docker-builder-prune", "2026-10-01", "identity-invalid"),
    ("docker-builder-prune", "24h", "identity-invalid"),
    ("docker-builder-prune", "2026-13-45T00:00:00Z", "identity-invalid"),
    ("docker-builder-prune", None, "identity-missing"),
    ("task-delete", "a" * 64, "created"),
    ("task-delete", "A" * 64, "created"),
    ("task-delete", "a" * 63, "identity-invalid"),
    ("task-delete", "g" * 64, "identity-invalid"),
    ("task-delete", "sha256:" + "a" * 64, "identity-invalid"),
    ("task-delete", None, "identity-missing"),
]

IDENTITY_SCRIPT = """
$out = [ordered]@{}
$index = 0
foreach ($case in $data.cases) {
    $index++
    $item = @{ id = 'x'; path = 'thing'; action = $case.action; recovery = 'regenerable'; approved_identity = $case.identity }
    $message = Try-Plan @($item) ('case' + $index)
    $out[[string]$index] = $message
}
$out | ConvertTo-Json -Compress
"""


def test_non_file_actions_need_a_valid_identity(shell, arena):
    cases = [{"action": a, "identity": i} for a, i, _ in IDENTITY_CASES]
    out = run_ps(shell, arena["scratch"], IDENTITY_SCRIPT, data_for(arena, cases=cases))
    for position, (action, identity, expected) in enumerate(IDENTITY_CASES, start=1):
        message = out[str(position)]
        if expected == "created":
            assert message == "created", (action, identity, message)
        else:
            assert message.startswith(expected + ":"), (action, identity, message)
    stored = json.loads(
        (arena["scratch"] / f"case{[c[2] for c in IDENTITY_CASES].index('created') + 1}.json").read_text("utf-8")
    )
    assert stored["items"][0]["approved_identity"] == "sha256:" + "a" * 64
    prune_position = [c[0] for c in IDENTITY_CASES].index("docker-builder-prune") + 1
    prune = json.loads((arena["scratch"] / f"case{prune_position}.json").read_text("utf-8"))
    assert prune["items"][0]["approved_identity"] == "2026-10-01T00:00:00.0000000Z"
    assert prune["plan_sha256"] == canonical_hash(prune)
    upper_position = IDENTITY_CASES.index(("task-delete", "A" * 64, "created")) + 1
    upper = json.loads((arena["scratch"] / f"case{upper_position}.json").read_text("utf-8"))
    assert upper["items"][0]["approved_identity"] == "a" * 64
    assert upper["plan_sha256"] == canonical_hash(upper)


def test_forged_plans_with_bad_identity_are_refused_at_execution(shell, arena):
    items = [
        forged_item("rmi_missing", "img", "file", action="docker-rmi"),
        forged_item("rmi_bad", "img", "file", action="docker-rmi", approved_identity="latest"),
        forged_item("rmi_short", "img", "file", action="docker-rmi", approved_identity="abcdef012345"),
        forged_item("rmi_ok", "img", "file", action="docker-rmi", approved_identity="sha256:" + "a" * 64),
        forged_item("ref_bad", "refs/heads/x", "file", action="git-update-ref-delete", approved_identity="abc"),
        forged_item("ref_ok", "refs/heads/x", "file", action="git-update-ref-delete", approved_identity="3" * 40),
    ]
    plan = write_plan(arena["plan"], forged_plan(items))
    script = """
$out = [ordered]@{}
foreach ($id in 'rmi_missing', 'rmi_bad', 'rmi_short', 'rmi_ok', 'ref_bad', 'ref_ok') { $out[$id] = Get-Verdict $data.plan $id }
$out | ConvertTo-Json -Depth 3 -Compress
"""
    out = run_ps(shell, arena["scratch"], script, data_for(arena, plan=plan))
    assert out["rmi_missing"]["reason"] == "identity-missing"
    assert out["rmi_bad"]["reason"] == "identity-invalid"
    assert out["rmi_short"]["reason"] == "identity-invalid"
    assert out["rmi_ok"]["ok"] is True
    assert out["ref_bad"]["reason"] == "identity-invalid"
    assert out["ref_ok"]["ok"] is True


DECISION_SCRIPT = """
$out = [ordered]@{}
$items = @(
    @{ id = 'a1'; path = $data.file; action = 'delete'; recovery = 'regenerable' },
    @{ id = 'p1'; path = $data.tree; action = 'delete'; recovery = 'regenerable'; decision = 'pending';
       decided_by = $null; decided_utc = $null },
    @{ id = 'r1'; path = $data.empty; action = 'delete'; recovery = 'regenerable'; decision = 'rejected';
       decided_by = 'reviewer'; decided_utc = '2026-10-20T10:00:00Z' }
)
$null = New-TestPlan -Path $data.plan -Items $items
$out.check = (Test-CleanupPlan -Plan $data.plan).Valid
foreach ($id in 'a1', 'p1', 'r1') { $out[$id] = Get-Verdict $data.plan $id }
$settled = Join-Path (Split-Path -Parent $data.plan) 'settled.json'
$null = New-TestPlan -Path $settled -Items @($items[0], $items[2])
foreach ($id in 'a1', 'r1') { $out['settled_' + $id] = Get-Verdict $settled $id }
$out.no_decider = Try-Plan @(@{ id = 'x'; path = $data.file; action = 'delete'; recovery = 'regenerable';
    decided_by = $null }) 'nd'
$out.no_decided_utc = Try-Plan @(@{ id = 'x'; path = $data.file; action = 'delete'; recovery = 'regenerable';
    decided_utc = $null }) 'nu'
$out.bad_decided_utc = Try-Plan @(@{ id = 'x'; path = $data.file; action = 'delete'; recovery = 'regenerable';
    decided_utc = 'yesterday' }) 'bu'
$out.bad_decision = Try-Plan @(@{ id = 'x'; path = $data.file; action = 'delete'; recovery = 'regenerable';
    decision = 'maybe' }) 'bd'
$out.case_decision = Try-Plan @(@{ id = 'x'; path = $data.file; action = 'delete'; recovery = 'regenerable';
    decision = 'Approved' }) 'cd'
$out | ConvertTo-Json -Depth 4 -Compress
"""


def test_every_item_needs_an_explicit_approved_decision(shell, arena):
    out = run_ps(shell, arena["scratch"], DECISION_SCRIPT, data_for(arena))
    assert out["check"] is True
    assert out["a1"] == {"ok": False, "reason": "plan-has-pending"}
    assert out["p1"] == {"ok": False, "reason": "plan-has-pending"}
    assert out["r1"] == {"ok": False, "reason": "plan-has-pending"}
    assert out["settled_a1"]["ok"] is True
    assert out["settled_r1"] == {"ok": False, "reason": "item-undecided"}
    assert "approved item without decided_by" in out["no_decider"]
    assert "approved item without decided_utc" in out["no_decided_utc"]
    assert "invalid decided_utc" in out["bad_decided_utc"]
    assert "invalid decision (maybe)" in out["bad_decision"]
    assert "invalid decision (Approved)" in out["case_decision"]
    plan = json.loads(arena["plan"].read_text(encoding="utf-8"))
    by_id = {item["id"]: item for item in plan["items"]}
    assert by_id["r1"]["decided_utc"] == STAMP
    assert by_id["p1"]["decision"] == "pending"
    assert by_id["p1"]["decided_by"] is None
    assert_canary(arena)


def test_changing_a_decision_in_the_file_changes_the_hash(shell, arena):
    items = [
        forged_item("p1", str(arena["file"]), "file", bytes=100, decision="pending", decided_by=None, decided_utc=None)
    ]
    original = forged_plan(items)
    flipped_unsealed = json.loads(json.dumps(original))
    flipped_unsealed["items"][0].update(decision="approved", decided_by="reviewer", decided_utc=STAMP)
    flipped_incomplete = json.loads(json.dumps(original))
    flipped_incomplete["items"][0]["decision"] = "approved"
    seal(flipped_incomplete)
    flipped_complete = json.loads(json.dumps(original))
    flipped_complete["items"][0].update(decision="approved", decided_by="reviewer", decided_utc=STAMP)
    seal(flipped_complete)
    assert len({original["plan_sha256"], flipped_incomplete["plan_sha256"], flipped_complete["plan_sha256"]}) == 3
    paths = {
        "original": write_plan(arena["base"] / "original.json", original),
        "unsealed": write_plan(arena["base"] / "unsealed.json", flipped_unsealed),
        "incomplete": write_plan(arena["base"] / "incomplete.json", flipped_incomplete),
        "complete": write_plan(arena["base"] / "complete.json", flipped_complete),
    }
    script = """
$out = [ordered]@{}
foreach ($property in $data.paths.PSObject.Properties) {
    $check = Test-CleanupPlan -Plan $property.Value
    $out[$property.Name] = [ordered]@{ valid = $check.Valid; reason = $check.Reason }
}
$out | ConvertTo-Json -Depth 3 -Compress
"""
    out = run_ps(shell, arena["scratch"], script, data_for(arena, paths=paths))
    assert out["original"]["valid"] is True
    assert out["unsealed"] == {"valid": False, "reason": "plan-hash-mismatch"}
    assert out["incomplete"] == {"valid": False, "reason": "item-invalid:p1:decided"}
    assert out["complete"]["valid"] is True


EVIDENCE_SCRIPT = """
$out = [ordered]@{}
function With-Evidence($value) {
    @{ id = 'x'; path = $data.file; action = 'delete'; recovery = 'regenerable'; evidence_state = $value }
}
$out.unknown = Try-Plan @(With-Evidence 'unknown') 'e1'
$bare = Add-Approval @{ id = 'x'; path = $data.file; action = 'delete'; recovery = 'regenerable' }
$bare.Remove('evidence_state')
$out.missing = Try-Plan @($bare) 'e2' -Raw
$out.invalid = Try-Plan @(With-Evidence 'maybe') 'e3'
$out.ok = Try-Plan @(With-Evidence 'ok') 'e4'
$out.state_partial = Get-EvidenceState -CollectorResult @{ Status = 'present'; Complete = $false }
$out.state_failed = Get-EvidenceState -CollectorResult $null
$out.state_missing_status = Get-EvidenceState -CollectorResult ([pscustomobject]@{ Complete = $true })
$out.state_ok = Get-EvidenceState -CollectorResult @{ Status = 'absent' }
$out | ConvertTo-Json -Compress
"""


def test_unknown_or_partial_evidence_is_refused(shell, arena):
    out = run_ps(shell, arena["scratch"], EVIDENCE_SCRIPT, data_for(arena))
    assert out["unknown"].startswith("evidence-unknown:")
    assert out["missing"].startswith("evidence-unknown:")
    assert out["invalid"].startswith("evidence-invalid:")
    assert out["ok"] == "created"
    assert out["state_partial"] == "unknown"
    assert out["state_failed"] == "unknown"
    assert out["state_missing_status"] == "unknown"
    assert out["state_ok"] == "ok"


def test_forged_unknown_evidence_is_refused_at_execution(shell, arena):
    items = [forged_item("e1", str(arena["file"]), "file", bytes=100)]
    plan = forged_plan(items)
    plan["items"][0]["evidence_state"] = "unknown"
    seal(plan)
    path = write_plan(arena["plan"], plan)
    out = run_ps(
        shell, arena["scratch"], "Get-Verdict $data.plan 'e1' | ConvertTo-Json -Compress", data_for(arena, plan=path)
    )
    assert out["reason"] == "evidence-unknown"


HASH_SCRIPT = """
$out = [ordered]@{}
$item = @{ id = 'x'; path = $data.file; action = 'delete'; recovery = 'regenerable' }
$out.missing_code = Try-Plan @($item) 'h1' @{ CodeSha256 = $null }
$out.empty_config = Try-Plan @($item) 'h2' @{ ConfigSha256 = '' }
$out.missing_catalog = Try-Plan @($item) 'h3' @{ CatalogSha256 = $null }
$out.bad_catalog = Try-Plan @($item) 'h4' @{ CatalogSha256 = 'xyz' }
$out.good = Try-Plan @($item) 'h5'
$out.frozen_required = Try-Plan @($item) 'h6' @{ RequireFrozenList = $true }
$out.frozen_bad = Try-Plan @($item) 'h7' @{ FrozenListSha256 = 'nope' }
$out.frozen_ok = Try-Plan @($item) 'h8' @{ RequireFrozenList = $true; FrozenListSha256 = ('F' * 64) }
$out.frozen_optional = Try-Plan @($item) 'h9' @{ FrozenListSha256 = ('d' * 64) }
$out | ConvertTo-Json -Compress
"""


def test_provenance_hashes_are_mandatory_and_the_frozen_list_is_covered(shell, arena):
    out = run_ps(shell, arena["scratch"], HASH_SCRIPT, data_for(arena))
    assert "sha256 required for code" in out["missing_code"]
    assert "sha256 required for config" in out["empty_config"]
    assert "sha256 required for catalog" in out["missing_catalog"]
    assert "invalid sha256 for catalog" in out["bad_catalog"]
    assert out["good"] == "created"
    assert "sha256 required for frozen list" in out["frozen_required"]
    assert "invalid sha256 for frozen list" in out["frozen_bad"]
    assert out["frozen_ok"] == "created"
    assert out["frozen_optional"] == "created"
    frozen = json.loads((arena["scratch"] / "h8.json").read_text(encoding="utf-8"))
    assert frozen["frozen_list_sha256"] == SHA_F
    assert frozen["plan_sha256"] == canonical_hash(frozen)
    other = json.loads((arena["scratch"] / "h5.json").read_text(encoding="utf-8"))
    assert other["frozen_list_sha256"] is None
    assert other["plan_sha256"] != frozen["plan_sha256"]


def test_plan_with_null_hashes_is_invalid(shell, arena):
    results = {}
    for name in ("code_sha256", "config_sha256", "catalog_sha256"):
        plan = forged_plan([forged_item("p1", str(arena["file"]), "file", bytes=100)])
        plan["hashes"][name] = None
        seal(plan)
        results[name] = write_plan(arena["base"] / f"null_{name}.json", plan)
    broken_frozen = forged_plan([forged_item("p1", str(arena["file"]), "file", bytes=100)], frozen_list_sha256="zz")
    results["frozen"] = write_plan(arena["base"] / "null_frozen.json", broken_frozen)
    legacy = forged_plan([forged_item("p1", str(arena["file"]), "file", bytes=100)], version=1)
    results["legacy"] = write_plan(arena["base"] / "legacy.json", legacy)
    script = """
$out = [ordered]@{}
foreach ($property in $data.paths.PSObject.Properties) {
    $check = Test-CleanupPlan -Plan $property.Value
    $verdict = Get-Verdict $property.Value 'p1'
    $out[$property.Name] = [ordered]@{ valid = $check.Valid; reason = $check.Reason; verdict = $verdict.reason }
}
$out | ConvertTo-Json -Depth 3 -Compress
"""
    out = run_ps(shell, arena["scratch"], script, data_for(arena, paths=results))
    for name in ("code_sha256", "config_sha256", "catalog_sha256"):
        assert out[name]["valid"] is False
        assert out[name]["reason"] == f"hash-invalid:{name}"
        assert out[name]["verdict"] == f"hash-invalid:{name}"
    assert out["frozen"]["reason"] == "hash-invalid:frozen_list_sha256"
    assert out["legacy"]["reason"] == "version-unsupported"


PROVENANCE_FILES = sorted(
    path.name for path in SCRIPTS.iterdir() if path.is_file() and path.suffix.lower() in {".ps1", ".py", ".json"}
)


def normalized_text(path: Path) -> str:
    return path.read_bytes().decode("utf-8-sig").replace("\r\n", "\n")


def sha_of(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_provenance_covers_every_script_the_python_modules_and_the_executors():
    assert {"catalog.py", "git_predicates.py", "owner.py", "report.py", "executors.ps1", "denycore.json"} <= set(
        PROVENANCE_FILES
    )
    assert PROVENANCE_FILES == sorted(PROVENANCE_FILES)


def test_current_provenance_hashes_match_an_independent_computation(shell, arena):
    config_lf = arena["base"] / "config_lf.json"
    config_crlf = arena["base"] / "config_crlf.json"
    config_lf.write_bytes(b'{"a":1,\n"b":2}\n')
    config_crlf.write_bytes(b'{"a":1,\r\n"b":2}\r\n')
    catalog = arena["base"] / "catalog.json"
    catalog.write_bytes('﻿{"name":"café"}\r\n'.encode())
    crlf_scripts = arena["base"] / "crlf_scripts"
    crlf_scripts.mkdir()
    for name in PROVENANCE_FILES:
        text = normalized_text(SCRIPTS / name).replace("\n", "\r\n")
        (crlf_scripts / name).write_bytes(text.encode("utf-8"))
    partial_scripts = arena["base"] / "partial_scripts"
    shutil.copytree(crlf_scripts, partial_scripts)
    (partial_scripts / "measure.ps1").unlink()
    ignored_scripts = arena["base"] / "ignored_scripts"
    shutil.copytree(crlf_scripts, ignored_scripts)
    (ignored_scripts / "notes.txt").write_bytes(b"not code\r\n")
    (ignored_scripts / "__pycache__").mkdir()
    (ignored_scripts / "__pycache__" / "cached.py").write_bytes(b"x = 1\r\n")
    extra_scripts = arena["base"] / "extra_scripts"
    shutil.copytree(crlf_scripts, extra_scripts)
    (extra_scripts / "added_helper.py").write_bytes(b"VALUE = 1\r\n")
    (extra_scripts / "added_data.json").write_bytes(b'{"k": 1}\r\n')
    script = """
$out = [ordered]@{}
$real = Get-CurrentProvenanceHashes -ScriptsRoot $data.scripts -ConfigPath $data.config_lf -CatalogPath $data.catalog
$out.real = $real
$crlf = Get-CurrentProvenanceHashes -ScriptsRoot $data.crlf_scripts -ConfigPath $data.config_crlf -CatalogPath $data.catalog
$out.crlf = $crlf
$out.ignored = Get-CurrentProvenanceHashes -ScriptsRoot $data.ignored -ConfigPath $data.config_lf -CatalogPath $data.catalog
$out.extra = Get-CurrentProvenanceHashes -ScriptsRoot $data.extra -ConfigPath $data.config_lf -CatalogPath $data.catalog
try { $null = Get-CurrentProvenanceHashes -ScriptsRoot $data.partial -ConfigPath $data.config_lf -CatalogPath $data.catalog; $out.partial = 'no throw' }
catch { $out.partial = 'threw' }
$default = Get-CurrentProvenanceHashes -ConfigPath $data.config_lf -CatalogPath $data.catalog
$out.default_code = $default.code
$out | ConvertTo-Json -Depth 3 -Compress
"""
    out = run_ps(
        shell,
        arena["scratch"],
        script,
        data_for(
            arena,
            scripts=str(SCRIPTS),
            crlf_scripts=crlf_scripts,
            partial=partial_scripts,
            ignored=ignored_scripts,
            extra=extra_scripts,
            config_lf=config_lf,
            config_crlf=config_crlf,
            catalog=catalog,
        ),
    )
    expected_code = sha_of("".join(normalized_text(SCRIPTS / name) for name in PROVENANCE_FILES))
    assert out["real"]["code"] == expected_code
    assert out["real"]["config"] == sha_of('{"a":1,\n"b":2}\n')
    assert out["real"]["catalog"] == sha_of('{"name":"café"}\n')
    assert out["crlf"] == out["real"]
    assert out["ignored"] == out["real"]
    extra_names = sorted([*PROVENANCE_FILES, "added_helper.py", "added_data.json"])
    extra_code = sha_of(
        "".join(
            normalized_text((SCRIPTS / name) if (SCRIPTS / name).exists() else (extra_scripts / name))
            for name in extra_names
        )
    )
    assert out["extra"]["code"] == extra_code
    assert out["extra"]["code"] != out["real"]["code"]
    assert out["partial"] == "threw"
    assert out["default_code"] == expected_code


PROVENANCE_EXEC_SCRIPT = """
$out = [ordered]@{}
$item = @{ id = 'x'; path = $data.file; action = 'delete'; recovery = 'regenerable' }
$null = New-TestPlan -Path $data.plan -Items @($item) -Extra @{ FrozenListSha256 = ('f' * 64) }
$same = @{ code = ('a' * 64); config = ('B' * 64); catalog = ('c' * 64) }
$out.no_check = Get-Verdict $data.plan 'x'
$out.same = Get-Verdict $data.plan 'x' @{ CurrentHashes = $same }
$out.code = Get-Verdict $data.plan 'x' @{ CurrentHashes = @{ code = ('0' * 64); config = ('b' * 64); catalog = ('c' * 64) } }
$out.config = Get-Verdict $data.plan 'x' @{ CurrentHashes = @{ code = ('a' * 64); config = ('0' * 64); catalog = ('c' * 64) } }
$out.catalog = Get-Verdict $data.plan 'x' @{ CurrentHashes = @{ code = ('a' * 64); config = ('b' * 64); catalog = ('0' * 64) } }
$out.partial_hashes = Get-Verdict $data.plan 'x' @{ CurrentHashes = @{ code = ('a' * 64) } }
$out.stage5_without_hashes = Get-Verdict $data.plan 'x' @{ RequireFrozenList = $true }
$out.stage5_ok = Get-Verdict $data.plan 'x' @{ RequireFrozenList = $true; CurrentHashes = $same }
$out.stage5_frozen_same = Get-Verdict $data.plan 'x' @{ RequireFrozenList = $true; CurrentHashes = $same; CurrentFrozenListSha256 = ('F' * 64) }
$out.stage5_frozen_changed = Get-Verdict $data.plan 'x' @{ RequireFrozenList = $true; CurrentHashes = $same; CurrentFrozenListSha256 = ('e' * 64) }
$null = New-TestPlan -Path $data.nofrozen -Items @($item)
$out.stage5_no_frozen_in_plan = Get-Verdict $data.nofrozen 'x' @{ RequireFrozenList = $true; CurrentHashes = $same }
$out.no_frozen_plain = Get-Verdict $data.nofrozen 'x'
try { $null = Assert-PlanItemUnchanged -Plan $data.plan -ItemId 'x' -SyncRoots @() -RequireFrozenList; $out.assert = 'no throw' }
catch { $out.assert = $_.Exception.Message }
$kept = Assert-PlanItemUnchanged -Plan $data.plan -ItemId 'x' -SyncRoots @() -CurrentHashes $same -RequireFrozenList
$out.assert_ok = $kept.id
$out | ConvertTo-Json -Depth 3 -Compress
"""


def test_execution_refuses_changed_provenance_and_unchecked_stage_five(shell, arena):
    out = run_ps(
        shell,
        arena["scratch"],
        PROVENANCE_EXEC_SCRIPT,
        data_for(arena, nofrozen=arena["base"] / "nofrozen.json"),
    )
    assert out["no_check"]["ok"] is True
    assert out["same"]["ok"] is True
    assert out["code"]["reason"] == "code-changed"
    assert out["config"]["reason"] == "config-changed"
    assert out["catalog"]["reason"] == "catalog-changed"
    assert out["partial_hashes"]["reason"] == "provenance-not-checked"
    assert out["stage5_without_hashes"]["reason"] == "provenance-not-checked"
    assert out["stage5_ok"]["ok"] is True
    assert out["stage5_frozen_same"]["ok"] is True
    assert out["stage5_frozen_changed"]["reason"] == "frozen-list-changed"
    assert out["stage5_no_frozen_in_plan"]["reason"] == "frozen-list-missing"
    assert out["no_frozen_plain"]["ok"] is True
    assert "provenance-not-checked" in out["assert"]
    assert out["assert_ok"] == "x"
    assert_canary(arena)


ACTION_SCRIPT = """
$out = [ordered]@{}
$out.worktree = Try-Plan @(@{ id = 'a'; path = $data.tree; action = 'git-worktree-remove'; recovery = 'regenerable' }) 'w'
$out.empty_ok = Try-Plan @(@{ id = 'a'; path = $data.empty; action = 'empty-dir-delete'; recovery = 'regenerable' }) 'e1'
$out.empty_nonempty = Try-Plan @(@{ id = 'a'; path = $data.tree; action = 'empty-dir-delete'; recovery = 'regenerable' }) 'e2'
$out.empty_file = Try-Plan @(@{ id = 'a'; path = $data.file; action = 'empty-dir-delete'; recovery = 'regenerable' }) 'e3'
$out.empty_denied = Try-Plan @(@{ id = 'a'; path = $env:USERPROFILE; action = 'empty-dir-delete'; recovery = 'regenerable' }) 'e4'
$null = New-TestPlan -Path $data.plan -Items @(@{ id = 'a'; path = $data.empty; action = 'empty-dir-delete'; recovery = 'regenerable' })
$out.verdict_initial = Get-Verdict $data.plan 'a'
[System.IO.File]::WriteAllBytes((Join-Path $data.empty 'late.bin'), [byte[]]@())
$out.verdict_filled = Get-Verdict $data.plan 'a'
$out | ConvertTo-Json -Depth 3 -Compress
"""


def test_real_actions_replace_the_worktree_action(shell, arena):
    out = run_ps(shell, arena["scratch"], ACTION_SCRIPT, data_for(arena))
    assert "action not allowed: git-worktree-remove" in out["worktree"]
    assert out["empty_ok"] == "created"
    assert out["empty_nonempty"].startswith("dir-not-empty:")
    assert "empty-dir-delete needs a directory" in out["empty_file"]
    assert "denied path (profile-root)" in out["empty_denied"]
    assert out["verdict_initial"]["ok"] is True
    assert out["verdict_filled"]["ok"] is False
    assert out["verdict_filled"]["reason"] in {"mtime-changed", "dir-not-empty"}
    stored = json.loads((arena["scratch"] / "e1.json").read_text(encoding="utf-8"))
    assert stored["items"][0]["kind"] == "directory"
    assert stored["items"][0]["bytes"] == 0
    assert_canary(arena)


MOVE_SCRIPT = """
$out = [ordered]@{}
$source = @{ id = 'm'; path = $data.file; action = 'move'; recovery = 'quarantine' }
function Get-MoveItem($destination) { $h = $source.Clone(); $h.destination = $destination; $h }
$good = Join-Path $data.base 'quarantine\\slot'
$out.good = Try-Plan @(Get-MoveItem $good) 'm1'
$out.relative = Try-Plan @(Get-MoveItem 'relative\\slot') 'm2'
$out.profile = Try-Plan @(Get-MoveItem $env:USERPROFILE) 'm3'
$out.secret = Try-Plan @(Get-MoveItem (Join-Path $data.base '.ssh\\slot')) 'm4'
$out.synced = Try-Plan @(Get-MoveItem (Join-Path $data.synced 'slot')) 'm5' @{ SyncRoots = @($data.synced) }
$out.synced_root = Try-Plan @(Get-MoveItem $data.synced) 'm5b' @{ SyncRoots = @($data.synced + '\\') }
$out.sibling_not_synced = Try-Plan @(Get-MoveItem ($data.synced + '-other\\slot')) 'm6' @{ SyncRoots = @($data.synced) }
$out.bad_sync_root = Try-Plan @(Get-MoveItem $good) 'm7' @{ SyncRoots = @('not-absolute') }
$out.no_destination = Try-Plan @($source) 'm8'
$null = New-TestPlan -Path $data.plan -Items @(Get-MoveItem (Join-Path $data.synced 'slot'))
$out.exec_unsynced = Get-Verdict $data.plan 'm'
$out.exec_synced = Get-Verdict $data.plan 'm' @{ SyncRoots = @($data.synced) }
$env:OneDrive = ''
$env:OneDriveConsumer = ''
$env:OneDriveCommercial = $data.synced
$call = @{
    Path = (Join-Path $data.scratch 'env.json'); Items = @(Add-Approval (Get-MoveItem (Join-Path $data.synced 'slot')))
    CodeSha256 = ('a' * 64); ConfigSha256 = ('b' * 64); CatalogSha256 = ('c' * 64); CreatedUtc = $fixedTime
}
try { $null = New-CleanupPlan @call; $out.env_default = 'created' } catch { $out.env_default = $_.Exception.Message }
$out.env_exec = (Test-PlanItemExecutable -Plan $data.plan -ItemId 'm').Reason
$env:OneDriveCommercial = ''
$out.env_cleared = (Test-PlanItemExecutable -Plan $data.plan -ItemId 'm').Ok
$out | ConvertTo-Json -Depth 3 -Compress
"""


def test_move_destination_is_denied_or_synced_roots_are_refused(shell, arena):
    out = run_ps(shell, arena["scratch"], MOVE_SCRIPT, data_for(arena))
    assert out["good"] == "created"
    assert out["relative"].startswith("destination-denied:")
    assert out["profile"].startswith("destination-denied:")
    assert out["secret"].startswith("destination-denied:secret-shape")
    assert out["synced"].startswith("destination-synced:")
    assert out["synced_root"].startswith("destination-synced:")
    assert out["sibling_not_synced"] == "created"
    assert "sync-root-invalid" in out["bad_sync_root"]
    assert "move item without destination" in out["no_destination"]
    assert out["exec_unsynced"]["ok"] is True
    assert out["exec_synced"] == {"ok": False, "reason": "destination-synced"}
    assert out["env_default"].startswith("destination-synced:")
    assert out["env_exec"] == "destination-synced"
    assert out["env_cleared"] is True
    stored = json.loads((arena["scratch"] / "m1.json").read_text(encoding="utf-8"))
    assert stored["items"][0]["destination"].lower().endswith("quarantine\\slot")
    assert_canary(arena)


DESCENDANTS_SCRIPT = """
$out = [ordered]@{}
function Tree-Item($rule) {
    $h = @{ id = 't1'; path = $data.tree; action = 'delete'; recovery = 'regenerable' }
    if ($null -ne $rule) { $h.rule = $rule }
    $h
}
$out.clean = Try-Plan @(Tree-Item $null) 'd0'
$snapshot = Get-PathSnapshot -Path $data.tree
$out.clean_snapshot = [ordered]@{
    state = $snapshot.State; links = $snapshot.LinksInside; secrets = $snapshot.SecretShaped
    protected = $snapshot.ProtectedCount; unverifiable = $snapshot.Unverifiable
}
[System.IO.File]::WriteAllText((Join-Path $data.tree '.env'), 'canary-secret')
$secretSnapshot = Get-PathSnapshot -Path $data.tree
$out.secret_snapshot = [ordered]@{
    state = $secretSnapshot.State; secrets = $secretSnapshot.SecretShaped; protected = $secretSnapshot.ProtectedCount
}
$out.secret = Try-Plan @(Tree-Item $null) 'd1'
$out.lookalike = Try-Plan @(Tree-Item 'not-secrets-accepted') 'd2'
$out.prefixed = Try-Plan @(Tree-Item 'xsecrets-accepted') 'd3'
$out.links_rule_only = Try-Plan @(Tree-Item 'links-unlinked') 'd4'
$out.bare = Try-Plan @(Tree-Item 'cache; secrets-accepted') 'd6'
$out.secret_set = $secretSnapshot.SecretSetSha256
$out.accepted = Try-Plan @(Tree-Item ('cache; secrets-accepted:' + $secretSnapshot.SecretSetSha256)) 'd5'
$out.accepted_exec = Get-Verdict (Join-Path $data.scratch 'd5.json') 't1'
$out | ConvertTo-Json -Depth 4 -Compress
"""


def test_directory_with_a_secret_inside_is_refused_unless_accepted(shell, arena):
    out = run_ps(shell, arena["scratch"], DESCENDANTS_SCRIPT, data_for(arena))
    assert out["clean"] == "created"
    assert out["clean_snapshot"] == {"state": "present", "links": 0, "secrets": 0, "protected": 0, "unverifiable": 0}
    assert out["secret_snapshot"] == {"state": "present", "secrets": 1, "protected": 1}
    assert out["secret"].startswith("secret-named-descendants:")
    assert out["lookalike"].startswith("secret-named-descendants:")
    assert out["prefixed"].startswith("secret-named-descendants:")
    assert out["links_rule_only"].startswith("secret-named-descendants:")
    assert out["bare"].startswith("secret-named-descendants:")
    assert out["secret_set"] == hashlib.sha256(b"\x00\x00\x00\x04.env").hexdigest()
    assert out["accepted"] == "created"
    assert out["accepted_exec"]["ok"] is True
    stored = json.loads((arena["scratch"] / "d5.json").read_text(encoding="utf-8"))
    item = stored["items"][0]
    assert (item["secret_shaped"], item["protected_count"], item["links_inside"], item["unverifiable"]) == (1, 1, 0, 0)
    assert item["rule"] == "cache; secrets-accepted:" + out["secret_set"]
    assert (arena["tree"] / ".env").read_text(encoding="utf-8") == "canary-secret"
    assert_canary(arena)


def test_snapshot_counts_are_rechecked_at_execution(shell, arena):
    (arena["tree"] / ".env").write_text("canary-secret", encoding="utf-8")
    create = """
$bound = 'secrets-accepted:' + (Get-PathSnapshot -Path $data.tree).SecretSetSha256
$null = New-TestPlan -Path $data.plan -Items @(@{ id = 't1'; path = $data.tree; action = 'delete';
    recovery = 'regenerable'; rule = $bound })
$out = [ordered]@{ initial = Get-Verdict $data.plan 't1' }
$out | ConvertTo-Json -Depth 3 -Compress
"""
    first = run_ps(shell, arena["scratch"], create, data_for(arena))
    assert first["initial"]["ok"] is True
    stored = json.loads(arena["plan"].read_text(encoding="utf-8"))
    stripped = json.loads(json.dumps(stored))
    stripped["items"][0]["rule"] = None
    seal(stripped)
    forged_path = write_plan(arena["base"] / "stripped.json", stripped)
    drift = """
$out = [ordered]@{}
$out.stripped_rule = Get-Verdict $data.forged 't1'
$stamp = [System.IO.Directory]::GetLastWriteTimeUtc($data.tree)
$extra = Join-Path $data.tree 'late.pem'
[System.IO.File]::WriteAllBytes($extra, [byte[]]@())
[System.IO.File]::SetLastWriteTimeUtc($extra, [datetime]'2000-01-01T00:00:00Z')
[System.IO.Directory]::SetLastWriteTimeUtc($data.tree, $stamp)
$out.drift = Get-Verdict $data.plan 't1'
$out | ConvertTo-Json -Depth 3 -Compress
"""
    second = run_ps(shell, arena["scratch"], drift, data_for(arena, forged=forged_path))
    assert second["stripped_rule"] == {"ok": False, "reason": "secret-named-descendants"}
    assert second["drift"] == {"ok": False, "reason": "descendants-changed"}
    assert_canary(arena)


@needs_windows
def test_junction_inside_is_recorded_and_needs_the_unlinked_rule(arena):
    outside = arena["work"] / "outside"
    outside.mkdir()
    (outside / "keep.bin").write_bytes(b"keep")
    if not make_junction(arena["tree"] / "linked", outside):
        pytest.skip("junctions are not available")
    script = """
$out = [ordered]@{}
function Tree-Item($rule) {
    $h = @{ id = 't1'; path = $data.tree; action = 'delete'; recovery = 'regenerable' }
    if ($null -ne $rule) { $h.rule = $rule }
    $h
}
$out.plain = Try-Plan @(Tree-Item $null) 'j1'
$out.secrets_rule = Try-Plan @(Tree-Item 'secrets-accepted') 'j2'
$out.unlinked = Try-Plan @(Tree-Item 'links-unlinked') 'j3'
$out.exec = Get-Verdict (Join-Path $data.scratch 'j3.json') 't1'
$out | ConvertTo-Json -Depth 3 -Compress
"""
    out = run_ps("pwsh", arena["scratch"], script, data_for(arena))
    assert out["plain"].startswith("links-not-unlinked:")
    assert out["secrets_rule"].startswith("links-not-unlinked:")
    assert out["unlinked"] == "created"
    assert out["exec"]["ok"] is True
    stored = json.loads((arena["scratch"] / "j3.json").read_text(encoding="utf-8"))
    item = stored["items"][0]
    assert item["links_inside"] == 1
    assert item["protected_count"] == 1
    assert item["bytes"] == 30
    assert (outside / "keep.bin").read_bytes() == b"keep"
    assert_canary(arena)


UNVERIFIABLE_SCRIPT = """
$out = [ordered]@{}
$original = $script:TreeEntryProvider
$script:TreeEntryProvider = {
    param($ProbeDirectory)
    if ($ProbeDirectory.EndsWith('\\sub')) { throw (New-Object System.UnauthorizedAccessException 'denied') }
    & $original $ProbeDirectory
}
$snapshot = Get-PathSnapshot -Path $data.tree
$out.snapshot = [ordered]@{ state = $snapshot.State; unverifiable = $snapshot.Unverifiable; complete = $snapshot.Complete }
$out.unreadable = Try-Plan @(@{ id = 't1'; path = $data.tree; action = 'delete'; recovery = 'regenerable' }) 'u1'
$script:TreeEntryProvider = $original
$out.readable = Try-Plan @(@{ id = 't1'; path = $data.tree; action = 'delete'; recovery = 'regenerable' }) 'u2'
$base = [pscustomobject]@{ Kind = 'directory'; Unverifiable = 0; SecretShaped = 0; LinksInside = 0; ProtectedCount = 0; SecretSetSha256 = $null }
function Refusal($changes, $rule) {
    $copy = $base.PSObject.Copy()
    foreach ($key in $changes.Keys) { $copy.$key = $changes[$key] }
    [string](Get-DescendantRefusal -Snapshot $copy -Rule $rule)
}
$set = 'e' * 64
$out.refusal_clean = Refusal @{} ''
$out.refusal_protected = Refusal @{ ProtectedCount = 2 } ''
$out.refusal_protected_with_secret_rule = Refusal @{ ProtectedCount = 2; SecretShaped = 1; SecretSetSha256 = $set } ('secrets-accepted:' + $set)
$out.refusal_protected_covered = Refusal @{ ProtectedCount = 2; SecretShaped = 2; SecretSetSha256 = $set } ('secrets-accepted:' + $set)
$out.refusal_bare_secret_rule = Refusal @{ ProtectedCount = 2; SecretShaped = 2; SecretSetSha256 = $set } 'secrets-accepted'
$out.refusal_links = Refusal @{ LinksInside = 1; ProtectedCount = 1 } ''
$out.refusal_links_covered = Refusal @{ LinksInside = 1; ProtectedCount = 1 } 'links-unlinked'
$out.refusal_unverifiable = Refusal @{ Unverifiable = 1 } 'secrets-accepted links-unlinked'
$file = [pscustomobject]@{ Kind = 'file'; Unverifiable = 5; SecretShaped = 5; LinksInside = 5; ProtectedCount = 5 }
$out.refusal_file = [string](Get-DescendantRefusal -Snapshot $file -Rule '')
$out | ConvertTo-Json -Depth 4 -Compress
"""


def test_unreadable_descendants_and_protected_counts_are_refused(shell, arena):
    out = run_ps(shell, arena["scratch"], UNVERIFIABLE_SCRIPT, data_for(arena))
    assert out["snapshot"]["state"] == "present"
    assert out["snapshot"]["unverifiable"] >= 1
    assert out["snapshot"]["complete"] is False
    assert out["unreadable"].startswith("unverifiable-descendants:")
    assert out["readable"] == "created"
    assert out["refusal_clean"] == ""
    assert out["refusal_protected"] == "protected-descendants"
    assert out["refusal_protected_with_secret_rule"] == "protected-descendants"
    assert out["refusal_protected_covered"] == ""
    assert out["refusal_bare_secret_rule"] == "secret-named-descendants"
    assert out["refusal_links"] == "links-not-unlinked"
    assert out["refusal_links_covered"] == ""
    assert out["refusal_unverifiable"] == "unverifiable-descendants"
    assert out["refusal_file"] == ""


MEMO_SCRIPT = """
$out = [ordered]@{}
$items = 1..6 | ForEach-Object { @{ id = ('i' + $_); path = (Join-Path $data.work ('f' + $_ + '.bin')); action = 'delete'; recovery = 'regenerable' } }
$null = New-TestPlan -Path $data.plan -Items $items
$script:hits = 0
$script:PlanHashHook = { $script:hits++ }
$verdicts = foreach ($n in 1..6) { (Get-Verdict $data.plan ('i' + $n)).ok }
$out.verdicts = @($verdicts)
$out.hits_after_six = $script:hits
$null = Test-CleanupPlan -Plan $data.plan
$null = Test-CleanupPlan -Plan $data.plan
$out.hits_after_checks = $script:hits
$loaded = Import-CleanupPlan -Path $data.plan
$null = Test-CleanupPlan -Plan $loaded
$null = Test-CleanupPlan -Plan $loaded
$out.hits_for_objects = $script:hits
$kept = Assert-PlanItemUnchanged -Plan $data.plan -ItemId 'i1' -SyncRoots @()
$kept.path = 'tampered'
$out.after_mutation = (Get-Verdict $data.plan 'i1').ok
$out.hits_after_assert = $script:hits
$out.max_items_new = Try-Plan @($items) 'big' @{ MaxPlanItems = 5 }
$out.max_items_check = (Test-CleanupPlan -Plan $data.plan -MaxPlanItems 5).Reason
$out.max_items_exec = (Get-Verdict $data.plan 'i1' @{ MaxPlanItems = 5 }).reason
$out.max_default = $script:MaxPlanItems
$out | ConvertTo-Json -Depth 3 -Compress
"""


def test_plan_validation_is_memoized_per_file(shell, arena):
    for number in range(1, 7):
        (arena["work"] / f"f{number}.bin").write_bytes(b"z" * number)
    out = run_ps(shell, arena["scratch"], MEMO_SCRIPT, data_for(arena))
    assert out["verdicts"] == [True] * 6
    assert out["hits_after_six"] == 1
    assert out["hits_after_checks"] == 1
    assert out["hits_for_objects"] == 1
    assert out["after_mutation"] is True
    assert out["hits_after_assert"] == 1
    assert "too-many-items" in out["max_items_new"]
    assert out["max_items_check"] == "too-many-items"
    assert out["max_items_exec"] == "too-many-items"
    assert out["max_default"] == 50000
    assert_canary(arena)


CACHE_SAFETY_SCRIPT = """
$out = [ordered]@{}
$null = New-TestPlan -Path $data.plan -Items @(@{ id = 'x'; path = $data.file; action = 'delete'; recovery = 'regenerable' })
$out.before = Get-Verdict $data.plan 'x'
$stamp = [System.IO.File]::GetLastWriteTimeUtc($data.plan)
$text = [System.IO.File]::ReadAllText($data.plan)
$edited = $text.Replace('reviewer', 'reviewex')
[System.IO.File]::WriteAllText($data.plan, $edited, (New-Object System.Text.UTF8Encoding($false)))
[System.IO.File]::SetLastWriteTimeUtc($data.plan, $stamp)
$out.same_size = ($text.Length -eq $edited.Length)
$out.after = Get-Verdict $data.plan 'x'
$out | ConvertTo-Json -Depth 3 -Compress
"""


def test_cache_is_keyed_by_content_not_only_size_and_date(shell, arena):
    out = run_ps(shell, arena["scratch"], CACHE_SAFETY_SCRIPT, data_for(arena))
    assert out["before"]["ok"] is True
    assert out["same_size"] is True
    assert out["after"] == {"ok": False, "reason": "plan-hash-mismatch"}


@needs_both_shells
@pytest.mark.parametrize(("maker", "checker"), [("powershell", "pwsh"), ("pwsh", "powershell")])
def test_plans_are_portable_between_powershell_editions(maker, checker, arena):
    create = """
$items = @(
    @{ id = 'f1'; path = $data.file; action = 'delete'; recovery = 'regenerable' },
    @{ id = 'd1'; path = $data.tree; action = 'delete'; recovery = 'recoverable'; decided_utc = '2026-10-20T10:00:00Z' },
    @{ id = 'n1'; path = 'img'; action = 'docker-builder-prune'; recovery = 'regenerable';
       approved_identity = '2026-10-01T00:00:00Z' }
)
$null = New-TestPlan -Path $data.plan -Items $items -Extra @{ FrozenListSha256 = ('f' * 64) }
'null' | ConvertTo-Json -Compress
"""
    run_ps(maker, arena["scratch"], create, data_for(arena))
    stored = json.loads(arena["plan"].read_text(encoding="utf-8"))
    assert stored["plan_sha256"] == canonical_hash(stored)
    check = """
$out = [ordered]@{ valid = (Test-CleanupPlan -Plan $data.plan).Valid }
foreach ($id in 'f1', 'd1', 'n1') { $out[$id] = (Get-Verdict $data.plan $id).ok }
$out | ConvertTo-Json -Compress
"""
    out = run_ps(checker, arena["scratch"], check, data_for(arena))
    assert out == {"valid": True, "f1": True, "d1": True, "n1": True}
    assert_canary(arena)


CANONICAL_KEYS_SCRIPT = """
$out = [ordered]@{}
$out.hashtable = ConvertTo-CanonicalJson -Value @{ Keys = 1; Count = 2; Values = 3; b = 'x' }
$out.ordered = ConvertTo-CanonicalJson -Value ([ordered]@{ Keys = @(1, 2); Count = $null; Values = @{ Keys = 'k'; Count = 'c' } })
$out.object = ConvertTo-CanonicalJson -Value ([pscustomobject]@{ Keys = 1; Count = 2; Values = 3 })
$generic = New-Object 'System.Collections.Generic.Dictionary[string,object]'
$generic['Keys'] = 1; $generic['Count'] = 2; $generic['Values'] = 3
$out.generic = ConvertTo-CanonicalJson -Value $generic
$sensitive = New-Object 'System.Collections.Generic.Dictionary[string,object]' -ArgumentList ([System.StringComparer]::Ordinal)
$sensitive['a'] = 1; $sensitive['A'] = 2
$out.case = ConvertTo-CanonicalJson -Value $sensitive
$out.nested = ConvertTo-CanonicalJson -Value @{ items = @(@{ Keys = 'a' }, @{ Count = 'b' }) }
$out.empty = ConvertTo-CanonicalJson -Value @{}
$null = New-TestPlan -Path $data.plan -Items @(@{ id = 'x'; path = $data.file; action = 'delete'; recovery = 'regenerable' })
$loaded = Get-Content -Raw -LiteralPath $data.plan | ConvertFrom-Json
$copy = [ordered]@{}
foreach ($property in $loaded.PSObject.Properties) { $copy[$property.Name] = $property.Value }
$out.plain_valid = (Test-CleanupPlan -Plan $copy).Valid
$out.hash_equal = ((Get-PlanHash -Plan $copy) -eq $loaded.plan_sha256)
$copy['Keys'] = 'extra'
$out.keys_reason = (Test-CleanupPlan -Plan $copy).Reason
$out.names = @(Get-PlanFieldNames -Source @{ Keys = 1; Count = 2; Values = 3 } | Sort-Object)
$out | ConvertTo-Json -Depth 4 -Compress
"""


def test_canonical_json_survives_keys_named_like_collection_members(shell, arena):
    out = run_ps(shell, arena["scratch"], CANONICAL_KEYS_SCRIPT, data_for(arena))
    assert out["hashtable"] == '{"Count":2,"Keys":1,"Values":3,"b":"x"}'
    assert out["ordered"] == '{"Count":null,"Keys":[1,2],"Values":{"Count":"c","Keys":"k"}}'
    assert out["object"] == '{"Count":2,"Keys":1,"Values":3}'
    assert out["generic"] == '{"Count":2,"Keys":1,"Values":3}'
    assert out["case"] == '{"A":2,"a":1}'
    assert out["nested"] == '{"items":[{"Keys":"a"},{"Count":"b"}]}'
    assert out["empty"] == "{}"
    assert out["plain_valid"] is True
    assert out["hash_equal"] is True
    assert out["keys_reason"] == "unknown-field:Keys"
    assert out["names"] == ["Count", "Keys", "Values"]
    expected = json.dumps({"Keys": 1, "Count": 2, "Values": 3, "b": "x"}, sort_keys=True, separators=(",", ":"))
    assert out["hashtable"] == expected


OBJECT_MEMO_SCRIPT = """
$out = [ordered]@{}
$items = 1..4 | ForEach-Object { @{ id = ('i' + $_); path = (Join-Path $data.work ('f' + $_ + '.bin')); action = 'delete'; recovery = 'regenerable' } }
$plan = New-TestPlan -Path $data.plan -Items $items
$script:PlanValidationCache = @{}
$script:hits = 0
$script:PlanHashHook = { $script:hits++ }
$out.four = @(1..4 | ForEach-Object { (Get-Verdict $plan ('i' + $_)).ok })
$out.hits_after_four = $script:hits
$null = Assert-PlanItemUnchanged -Plan $plan -ItemId 'i1' -SyncRoots @()
$out.hits_after_assert = $script:hits
$plan.items[0].decision = 'rejected'
$out.mutated = (Test-CleanupPlan -Plan $plan).Reason
$out.mutated_verdict = (Get-Verdict $plan 'i1').reason
$out.hits_after_mutation = $script:hits
$plan.items[0].decision = 'approved'
$out.restored = (Test-CleanupPlan -Plan $plan).Valid
$out.hits_after_restore = $script:hits
$copy = Get-Content -Raw -LiteralPath $data.plan | ConvertFrom-Json
$out.copy_valid = (Test-CleanupPlan -Plan $copy).Valid
$out.hits_after_copy = $script:hits
$forged = Get-Content -Raw -LiteralPath $data.plan | ConvertFrom-Json
$forged.items[1].path = 'elsewhere'
$out.forged = (Test-CleanupPlan -Plan $forged).Reason
$out.hits_after_forged = $script:hits
$swapped = Get-Content -Raw -LiteralPath $data.plan | ConvertFrom-Json
$swapped.plan_sha256 = ('f' * 64)
$out.swapped = (Test-CleanupPlan -Plan $swapped).Reason
$out.original_after_swap = (Test-CleanupPlan -Plan $plan).Valid
foreach ($n in 1..12) {
    $variant = Get-Content -Raw -LiteralPath $data.plan | ConvertFrom-Json
    $variant.items[0].bytes = $n
    $null = Test-CleanupPlan -Plan $variant
}
$out.cache_size = $script:PlanValidationCache.Count
$out.max_items = (Test-CleanupPlan -Plan $plan -MaxPlanItems 2).Reason
$out.max_items_ok = (Test-CleanupPlan -Plan $plan).Valid
$out | ConvertTo-Json -Depth 4 -Compress
"""


def test_object_plans_are_memoized_by_content_and_never_reuse_another_objects_verdict(shell, arena):
    for number in range(1, 5):
        (arena["work"] / f"f{number}.bin").write_bytes(b"z" * number)
    out = run_ps(shell, arena["scratch"], OBJECT_MEMO_SCRIPT, data_for(arena))
    assert out["four"] == [True] * 4
    assert out["hits_after_four"] == 1
    assert out["hits_after_assert"] == 1
    assert out["mutated"] == "plan-hash-mismatch"
    assert out["mutated_verdict"] == "plan-hash-mismatch"
    assert out["hits_after_mutation"] == 2
    assert out["restored"] is True
    assert out["hits_after_restore"] == 2
    assert out["copy_valid"] is True
    assert out["hits_after_copy"] == 2
    assert out["forged"] == "plan-hash-mismatch"
    assert out["hits_after_forged"] == 3
    assert out["swapped"] == "plan-hash-mismatch"
    assert out["original_after_swap"] is True
    assert out["cache_size"] <= 8
    assert out["max_items"] == "too-many-items"
    assert out["max_items_ok"] is True
    assert_canary(arena)


TASK_IDENTITY_SCRIPT = """
$out = [ordered]@{}
$xml = "<Task>a</Task>`r`nb"
$sha = Get-TaskXmlSha256 -Text $xml
$out.crlf_lf = ($sha -eq (Get-TaskXmlSha256 -Text "<Task>a</Task>`nb"))
$item = @{ id = 'x'; path = 'Vendor-Old'; action = 'task-delete'; approved_identity = $sha }
$out.text_ok = (Test-PlanItemIdentity -Item $item -CurrentIdentity $sha).Ok
$out.text_upper = (Test-PlanItemIdentity -Item $item -CurrentIdentity $sha.ToUpperInvariant()).Ok
$out.object_sha = (Test-PlanItemIdentity -Item $item -CurrentIdentity @{ xml_sha256 = $sha }).Ok
$out.object_xml = (Test-PlanItemIdentity -Item $item -CurrentIdentity @{ xml = $xml }).Ok
$changed = Test-PlanItemIdentity -Item $item -CurrentIdentity (Get-TaskXmlSha256 -Text ($xml + 'x'))
$out.changed = $changed.Reason
$out.null_identity = (Test-PlanItemIdentity -Item $item -CurrentIdentity $null).Reason
$out.empty_object = (Test-PlanItemIdentity -Item $item -CurrentIdentity @{}).Reason
$out.invalid = (Test-PlanItemIdentity -Item @{ id = 'x'; path = 'p'; action = 'task-delete'; approved_identity = 'nope' } -CurrentIdentity $sha).Reason
$out.actions = $script:PlanActions -contains 'task-delete'
$out.path_action = $script:PlanPathActions -contains 'task-delete'
$out | ConvertTo-Json -Compress
"""


def test_task_delete_is_a_pinned_identity_action_keyed_by_the_task_xml(shell, arena):
    out = run_ps(shell, arena["scratch"], TASK_IDENTITY_SCRIPT, data_for(arena))
    assert out["crlf_lf"] is True
    assert out["text_ok"] is True
    assert out["text_upper"] is True
    assert out["object_sha"] is True
    assert out["object_xml"] is True
    assert out["changed"] == "identity-changed"
    assert out["null_identity"] == "identity-unavailable"
    assert out["empty_object"] == "identity-unavailable"
    assert out["invalid"] == "identity-invalid"
    assert out["actions"] is True
    assert out["path_action"] is False
