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
WINDOWS = sys.platform == "win32"

needs_windows = pytest.mark.skipif(not (HAS_PWSH and WINDOWS), reason="needs pwsh on Windows")

PRELUDE = """$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$data = Get-Content -Raw -LiteralPath $env:CLEANUP_TEST_DATA -Encoding UTF8 | ConvertFrom-Json
. (Join-Path $env:CLEANUP_SCRIPTS 'plan.ps1')
$fixedTime = [datetime]::SpecifyKind([datetime]'2026-10-20T10:00:00', [System.DateTimeKind]::Utc)
function Get-Verdict($ItemId, $Extra = @()) {
    $v = Test-PlanItemExecutable -Plan $data.plan -ItemId $ItemId -ExtraDeny $Extra -SyncRoots @()
    [ordered]@{ ok = $v.Ok; reason = $v.Reason }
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
    param($Path, $Items, [hashtable]$Extra = @{})
    $call = @{
        Path = $Path
        Items = @($Items | ForEach-Object { Add-Approval $_ })
        CodeSha256 = ('a' * 64)
        ConfigSha256 = ('b' * 64)
        CatalogSha256 = ('c' * 64)
        CreatedUtc = $fixedTime
        SyncRoots = @()
    }
    foreach ($key in $Extra.Keys) { $call[$key] = $Extra[$key] }
    New-CleanupPlan @call
}
"""

SHA_A = "a" * 64
SHA_B = "b" * 64
SHA_C = "c" * 64


def run_ps(workdir: Path, body: str, data: dict) -> dict:
    workdir.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex
    data_file = workdir / f"data_{token}.json"
    data_file.write_text(json.dumps(data), encoding="utf-8")
    script = workdir / f"run_{token}.ps1"
    script.write_text(PRELUDE + body, encoding="utf-8")
    env = {**os.environ, "CLEANUP_TEST_DATA": str(data_file), "CLEANUP_SCRIPTS": str(SCRIPTS)}
    result = subprocess.run(
        ["pwsh", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        cwd=str(ROOT),
        check=False,
        timeout=300,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout.strip().splitlines()[-1])


def canonical_hash(plan: dict) -> str:
    body = {key: value for key, value in plan.items() if key != "plan_sha256"}
    text = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def reorder_keys(plan: dict) -> None:
    for container in (plan, plan["hashes"], *plan["items"]):
        entries = sorted(container.items())
        container.clear()
        container.update(entries)


def seal(plan: dict) -> dict:
    plan["plan_sha256"] = canonical_hash(plan)
    return plan


def forged_item(item_id: str, path: str, kind: str, **overrides) -> dict:
    item = {
        "id": item_id,
        "path": path,
        "kind": kind,
        "action": "delete",
        "bytes": 0,
        "mtime_utc": "2026-10-20T10:00:00.0000000Z",
        "recovery": "regenerable",
        "catalog_id": None,
        "rule": None,
        "backup": None,
        "destination": None,
        "approved_identity": None,
        "decision": "approved",
        "decided_by": "reviewer",
        "decided_utc": "2026-10-20T10:00:00.0000000Z",
        "evidence_state": "ok",
        "links_inside": 0,
        "secret_shaped": 0,
        "protected_count": 0,
        "unverifiable": 0,
    }
    item.update(overrides)
    return item


@pytest.fixture
def arena(tmp_path):
    base = tmp_path.resolve()
    work = base / "work"
    work.mkdir()
    (work / "target.bin").write_bytes(b"x" * 100)
    (work / "second.bin").write_bytes(b"y" * 50)
    tree = work / "tree"
    (tree / "sub").mkdir(parents=True)
    (tree / "a.txt").write_bytes(b"a" * 10)
    (tree / "sub" / "b.txt").write_bytes(b"b" * 20)
    unicode_dir = work / "café-中"
    unicode_dir.mkdir()
    (unicode_dir / "n.txt").write_bytes(b"n" * 7)
    return {
        "base": base,
        "work": work,
        "file": work / "target.bin",
        "second": work / "second.bin",
        "tree": tree,
        "unicode": unicode_dir,
        "plan": base / "plan.json",
        "scratch": base / "scratch",
    }


def basic_data(arena: dict, **extra) -> dict:
    data = {
        "base": str(arena["base"]),
        "plan": str(arena["plan"]),
        "file": str(arena["file"]),
        "second": str(arena["second"]),
        "tree": str(arena["tree"]),
        "unicode": str(arena["unicode"]),
        "sha_a": SHA_A,
        "sha_b": SHA_B,
        "sha_c": SHA_C,
    }
    data.update({key: str(value) if isinstance(value, Path) else value for key, value in extra.items()})
    return data


CREATE_STANDARD = """
$items = @(
    @{ id = 'f1'; path = $data.file; action = 'delete'; recovery = 'regenerable'; rule = 'cache-rule';
       catalog_id = 'cat-1' },
    @{ id = 'd1'; path = $data.tree; action = 'delete'; recovery = 'recoverable'; backup = 'bundle-1' },
    @{ id = 'u1'; path = $data.unicode; action = 'delete'; recovery = 'regenerable' }
)
$extra = __EXTRA__
$null = New-TestPlan -Path $data.plan -Items $items -Extra $extra
"""


def create_standard_body(extra: str = "@{}") -> str:
    return CREATE_STANDARD.replace("__EXTRA__", extra)


def create_standard_plan(arena: dict) -> dict:
    run_ps(arena["scratch"], create_standard_body() + "\n'null'", basic_data(arena))
    return json.loads(arena["plan"].read_text(encoding="utf-8"))


@needs_windows
def test_plan_hash_is_stable_and_matches_independent_computation(arena):
    first = create_standard_plan(arena)
    first_path = arena["plan"]
    first_path.rename(arena["base"] / "plan_first.json")
    second = create_standard_plan(arena)
    assert first["plan_sha256"] == second["plan_sha256"]
    assert first["plan_sha256"] == canonical_hash(first)
    assert first["created_utc"] == "2026-10-20T10:00:00.0000000Z"
    assert first["hashes"] == {"code_sha256": SHA_A, "config_sha256": SHA_B, "catalog_sha256": SHA_C}
    by_id = {item["id"]: item for item in first["items"]}
    assert by_id["f1"]["bytes"] == 100
    assert by_id["d1"]["bytes"] == 30
    assert by_id["u1"]["bytes"] == 7
    assert by_id["f1"]["kind"] == "file"
    assert by_id["d1"]["kind"] == "directory"
    assert by_id["f1"]["rule"] == "cache-rule"
    assert by_id["f1"]["catalog_id"] == "cat-1"
    assert by_id["d1"]["backup"] == "bundle-1"
    assert first["version"] == 2
    assert first["frozen_list_sha256"] is None
    assert set(by_id["f1"]) == {
        "id",
        "path",
        "kind",
        "action",
        "bytes",
        "mtime_utc",
        "recovery",
        "catalog_id",
        "rule",
        "backup",
        "destination",
        "approved_identity",
        "decision",
        "decided_by",
        "decided_utc",
        "evidence_state",
        "links_inside",
        "secret_shaped",
        "protected_count",
        "unverifiable",
    }
    assert by_id["f1"]["decision"] == "approved"
    assert by_id["f1"]["decided_utc"] == "2026-10-20T10:00:00.0000000Z"
    assert by_id["d1"]["protected_count"] == 0
    assert by_id["d1"]["links_inside"] == 0


@needs_windows
def test_hash_changes_when_any_input_changes(arena):
    baseline = create_standard_plan(arena)["plan_sha256"]
    arena["plan"].unlink()
    body = create_standard_body("@{ CreatedUtc = $fixedTime.AddSeconds(1) }")
    run_ps(arena["scratch"], body + "\n'null'", basic_data(arena))
    changed_time = json.loads(arena["plan"].read_text(encoding="utf-8"))["plan_sha256"]
    arena["plan"].unlink()
    body = create_standard_body("@{ CatalogSha256 = ('a' * 64) }")
    run_ps(arena["scratch"], body + "\n'null'", basic_data(arena))
    changed_catalog = json.loads(arena["plan"].read_text(encoding="utf-8"))["plan_sha256"]
    assert len({baseline, changed_time, changed_catalog}) == 3


VALIDATE_SCRIPT = """
$out = [ordered]@{}
foreach ($property in $data.variants.PSObject.Properties) {
    $check = Test-CleanupPlan -Plan $property.Value
    $out[$property.Name] = [ordered]@{ valid = $check.Valid; reason = $check.Reason }
}
$out | ConvertTo-Json -Depth 4 -Compress
"""


@needs_windows
def test_tampering_with_the_plan_is_detected(arena):
    plan = create_standard_plan(arena)
    variants: dict[str, dict | str] = {}

    def add(name: str, mutate) -> None:
        clone = json.loads(json.dumps(plan))
        mutate(clone)
        variants[name] = clone

    add("untouched", lambda p: None)
    add("bytes", lambda p: p["items"][0].__setitem__("bytes", p["items"][0]["bytes"] + 1))
    add("mtime", lambda p: p["items"][0].__setitem__("mtime_utc", "2020-01-01T00:00:00.0000000Z"))
    add("path", lambda p: p["items"][0].__setitem__("path", p["items"][1]["path"]))
    add("recovery", lambda p: p["items"][0].__setitem__("recovery", "recoverable"))
    add("action", lambda p: p["items"][0].__setitem__("action", "move"))
    add("rule", lambda p: p["items"][0].__setitem__("rule", "other-rule"))
    add("destination", lambda p: p["items"][0].__setitem__("destination", "somewhere"))
    add("drop_item", lambda p: p["items"].pop())
    add("reorder_items", lambda p: p["items"].reverse())
    add("code_hash", lambda p: p["hashes"].__setitem__("code_sha256", "d" * 64))
    add("created", lambda p: p.__setitem__("created_utc", "2026-10-21T10:00:00.0000000Z"))
    add("declared_hash", lambda p: p.__setitem__("plan_sha256", "0" * 64))
    add("version", lambda p: p.__setitem__("version", 1))
    add("decision", lambda p: p["items"][0].__setitem__("decision", "rejected"))
    add("evidence", lambda p: p["items"][0].__setitem__("evidence_state", "unknown"))
    add("frozen", lambda p: p.__setitem__("frozen_list_sha256", "e" * 64))
    add("links", lambda p: p["items"][1].__setitem__("links_inside", 1))
    add("extra_field", lambda p: p.__setitem__("note", "x"))
    add("bad_recovery", lambda p: p["items"][0].__setitem__("recovery", "whatever"))
    add("bad_action", lambda p: p["items"][0].__setitem__("action", "git-clean"))
    add("duplicate_id", lambda p: p["items"][1].__setitem__("id", p["items"][0]["id"]))
    add("missing_item_field", lambda p: p["items"][0].pop("rule"))
    add("missing_top_field", lambda p: p.pop("hashes"))
    add("sorted_keys_only", reorder_keys)
    written: dict[str, str] = {}
    for name, value in variants.items():
        path = arena["base"] / f"variant_{name}.json"
        path.write_text(json.dumps(value, indent=2), encoding="utf-8")
        written[name] = str(path)
    broken = arena["base"] / "variant_broken.json"
    broken.write_text("{not json", encoding="utf-8")
    written["broken"] = str(broken)
    written["missing_file"] = str(arena["base"] / "variant_nope.json")

    out = run_ps(arena["scratch"], VALIDATE_SCRIPT, {"variants": written})
    assert out["untouched"]["valid"] is True
    assert out["sorted_keys_only"]["valid"] is True
    for name in ("bytes", "mtime", "path", "recovery", "action", "rule", "destination", "drop_item"):
        assert out[name] == {"valid": False, "reason": "plan-hash-mismatch"}, name
    for name in ("reorder_items", "code_hash", "created", "declared_hash"):
        assert out[name] == {"valid": False, "reason": "plan-hash-mismatch"}, name
    for name in ("decision", "evidence", "frozen", "links"):
        assert out[name] == {"valid": False, "reason": "plan-hash-mismatch"}, name
    assert out["version"]["reason"] == "version-unsupported"
    assert out["extra_field"]["reason"] == "unknown-field:note"
    assert out["bad_recovery"]["reason"].startswith("item-invalid:f1:recovery")
    assert out["bad_action"]["reason"].startswith("item-invalid:f1:action")
    assert out["duplicate_id"]["reason"].endswith(":id")
    assert out["missing_item_field"]["reason"].startswith("item-invalid:f1:missing-rule")
    assert out["missing_top_field"]["reason"] == "missing-field:hashes"
    assert out["broken"] == {"valid": False, "reason": "unreadable"}
    assert out["missing_file"] == {"valid": False, "reason": "unreadable"}


CHANGE_SCRIPT = """
$out = [ordered]@{}
$out.file_initial = Get-Verdict 'f1'
$out.tree_initial = Get-Verdict 'd1'
$original = (Get-Item -LiteralPath $data.file).LastWriteTimeUtc
[System.IO.File]::SetLastWriteTimeUtc($data.file, $original.AddMinutes(5))
$out.file_touched = Get-Verdict 'f1'
[System.IO.File]::SetLastWriteTimeUtc($data.file, $original)
$out.file_restored = Get-Verdict 'f1'
[System.IO.File]::AppendAllText($data.file, 'more')
$out.file_grown = Get-Verdict 'f1'
Remove-Item -LiteralPath $data.file
$out.file_removed = Get-Verdict 'f1'
$null = New-Item -ItemType File -Path (Join-Path $data.tree 'new_empty.txt')
$out.tree_empty_child = Get-Verdict 'd1'
Remove-Item -LiteralPath (Join-Path $data.tree 'new_empty.txt')
$sub = Join-Path $data.tree 'sub'
[System.IO.File]::AppendAllText((Join-Path $sub 'b.txt'), 'zz')
$out.tree_deep_growth = Get-Verdict 'd1'
$out.unicode_item = Get-Verdict 'u1'
$out.unknown_item = Get-Verdict 'nope'
$out | ConvertTo-Json -Depth 3 -Compress
"""


@needs_windows
def test_item_changed_after_approval_is_refused(arena):
    create_standard_plan(arena)
    out = run_ps(arena["scratch"], CHANGE_SCRIPT, basic_data(arena))
    assert out["file_initial"] == {"ok": True, "reason": ""}
    assert out["tree_initial"] == {"ok": True, "reason": ""}
    assert out["file_touched"]["reason"] == "mtime-changed"
    assert out["file_restored"]["ok"] is True
    assert out["file_grown"]["reason"] == "size-changed"
    assert out["file_removed"]["reason"] == "item-missing"
    assert out["tree_empty_child"]["reason"] == "mtime-changed"
    assert out["tree_deep_growth"]["reason"] == "size-changed"
    assert out["unicode_item"]["ok"] is True
    assert out["unknown_item"]["reason"] == "item-not-in-plan"


@needs_windows
def test_item_type_swap_is_refused(arena):
    create_standard_plan(arena)
    script = """
Remove-Item -LiteralPath $data.file
$null = New-Item -ItemType Directory -Path $data.file
$out = [ordered]@{ swapped = Get-Verdict 'f1' }
$out | ConvertTo-Json -Depth 3 -Compress
"""
    out = run_ps(arena["scratch"], script, basic_data(arena))
    assert out["swapped"]["ok"] is False
    assert out["swapped"]["reason"] in {"kind-changed", "size-changed", "mtime-changed"}


IRRECOVERABLE_SCRIPT = """
$items = @(
    @{ id = 'i1'; path = $data.file; action = 'delete'; recovery = 'irrecoverable' },
    @{ id = 'r1'; path = $data.second; action = 'delete'; recovery = 'regenerable' },
    @{ id = 'c1'; path = $data.tree; action = 'delete'; recovery = 'recoverable' },
    @{ id = 'q1'; path = $data.unicode; action = 'move'; recovery = 'quarantine';
       destination = (Join-Path $data.base 'quarantine-target') },
    @{ id = 'n1'; path = 'image-id-0001'; action = 'docker-rmi'; recovery = 'regenerable'; bytes = 123;
       approved_identity = ('sha256:' + ('a' * 64)) },
    @{ id = 'n2'; path = 'feature/old'; action = 'git-branch-delete'; recovery = 'recoverable'; backup = 'bundle-2';
       approved_identity = ('1' * 40) }
)
$null = New-TestPlan -Path $data.plan -Items $items
$out = [ordered]@{}
foreach ($id in 'i1', 'r1', 'c1', 'q1', 'n1', 'n2') { $out[$id] = Get-Verdict $id }
try { $null = Assert-PlanItemUnchanged -Plan $data.plan -ItemId 'i1'; $out.assert_i1 = 'no throw' }
catch { $out.assert_i1 = $_.Exception.Message }
$ok = Assert-PlanItemUnchanged -Plan $data.plan -ItemId 'r1'
$out.assert_r1 = $ok.id
$out | ConvertTo-Json -Depth 3 -Compress
"""


@needs_windows
def test_irrecoverable_is_refused_and_other_classes_pass(arena):
    out = run_ps(arena["scratch"], IRRECOVERABLE_SCRIPT, basic_data(arena))
    assert out["i1"] == {"ok": False, "reason": "irrecoverable-not-supported"}
    for item_id in ("r1", "c1", "q1", "n1", "n2"):
        assert out[item_id]["ok"] is True, (item_id, out[item_id])
    assert "irrecoverable-not-supported" in out["assert_i1"]
    assert out["assert_r1"] == "r1"


@needs_windows
def test_denied_path_is_refused_again_at_execution(arena):
    home = os.environ["USERPROFILE"]
    secret = str(arena["work"] / ".ssh" / "id_x")
    plan = seal(
        {
            "version": 2,
            "created_utc": "2026-10-20T10:00:00.0000000Z",
            "hashes": {"code_sha256": SHA_A, "config_sha256": SHA_B, "catalog_sha256": SHA_C},
            "frozen_list_sha256": None,
            "items": [forged_item("p1", home, "directory"), forged_item("p2", secret, "file")],
        }
    )
    arena["plan"].write_text(json.dumps(plan, indent=2), encoding="utf-8")
    standard = arena["base"] / "standard.json"
    script = """
$out = [ordered]@{}
$out.profile = Get-Verdict 'p1'
$out.secret = Get-Verdict 'p2'
$data.plan = $data.standard
$one = @(@{ id = 'f1'; path = $data.file; action = 'delete'; recovery = 'regenerable' })
$null = New-TestPlan -Path $data.standard -Items $one
$out.allowed = Get-Verdict 'f1'
$out.extra_deny = Get-Verdict 'f1' @($data.work)
$out | ConvertTo-Json -Depth 3 -Compress
"""
    out = run_ps(arena["scratch"], script, basic_data(arena, standard=standard, work=arena["work"]))
    assert out["profile"] == {"ok": False, "reason": "denied:profile-root"}
    assert out["secret"] == {"ok": False, "reason": "denied:secret-shape"}
    assert out["allowed"]["ok"] is True
    assert out["extra_deny"] == {"ok": False, "reason": "denied:extra-deny"}


VALIDATION_SCRIPT = """
function Try-Plan($Items, $Name, $Extra = @{}) {
    try {
        $target = Join-Path $data.scratch ($Name + '.json')
        $null = New-TestPlan -Path $target -Items $Items -Extra $Extra
        return 'created'
    }
    catch { return $_.Exception.Message }
}
$good = @{ id = 'g'; path = $data.file; action = 'delete'; recovery = 'regenerable' }
$out = [ordered]@{}
$out.git_clean = Try-Plan @(@{ id = 'a'; path = $data.file; action = 'git-clean'; recovery = 'regenerable' }) 'a'
$out.docker_prune = Try-Plan @(@{ id = 'a'; path = 'x'; action = 'docker-system-prune'; recovery = 'regenerable' }) 'b'
$out.volume_prune = Try-Plan @(@{ id = 'a'; path = 'x'; action = 'docker-volume-prune'; recovery = 'regenerable' }) 'c'
$out.bad_recovery = Try-Plan @(@{ id = 'a'; path = $data.file; action = 'delete'; recovery = 'maybe' }) 'd'
$out.duplicate = Try-Plan @($good, @{ id = 'g'; path = $data.second; action = 'delete'; recovery = 'regenerable' }) 'e'
$withExtra = @{ id = 'a'; path = $data.file; action = 'delete'; recovery = 'regenerable'; extra = 1 }
$out.unknown_field = Try-Plan @($withExtra) 'f'
$out.absent = Try-Plan @(@{ id = 'a'; path = ($data.file + '.nope'); action = 'delete'; recovery = 'regenerable' }) 'g'
$out.profile = Try-Plan @(@{ id = 'a'; path = $env:USERPROFILE; action = 'delete'; recovery = 'regenerable' }) 'h'
$moveItem = @{ id = 'a'; path = $data.file; action = 'move'; recovery = 'quarantine' }
$worktree = @{ id = 'a'; path = $data.file; action = 'git-worktree-remove'; recovery = 'regenerable' }
$out.worktree_remove = Try-Plan @($worktree) 'w'
$out.move_without_destination = Try-Plan @($moveItem) 'i'
$out.bad_sha = Try-Plan @($good) 'j' @{ CodeSha256 = 'xyz' }
$out.good = Try-Plan @($good) 'k'
$out.overwrite = Try-Plan @($good) 'k'
$out.forced = Try-Plan @($good) 'k' @{ Force = $true }
$out.missing_path_field = Try-Plan @(@{ id = 'a'; action = 'delete'; recovery = 'regenerable' }) 'l'
$out.auto_ids = Try-Plan @($good, @{ path = $data.second; action = 'delete'; recovery = 'regenerable' }) 'm'
$autoPlan = Get-Content -Raw -LiteralPath (Join-Path $data.scratch 'm.json') | ConvertFrom-Json
$out.auto_id_second = $autoPlan.items[1].id
$task = @{ id = 't'; path = '\\Vendor\\Old'; action = 'task-delete'; recovery = 'recoverable' }
$sha = ('c' * 64)
$out.task_ok = Try-Plan @($task + @{ approved_identity = $sha }) 'n'
$out.task_no_identity = Try-Plan @($task) 'o'
$out.task_bad_identity = Try-Plan @($task + @{ approved_identity = 'abc' }) 'p'
$removal = $task.Clone()
$removal.action = 'task-remove'
$removal.approved_identity = $sha
$out.task_log_name = Try-Plan @($removal) 'q'
$out | ConvertTo-Json -Depth 3 -Compress
"""


@needs_windows
def test_closed_action_list_and_input_validation(arena):
    arena["scratch"].mkdir()
    out = run_ps(arena["scratch"], VALIDATION_SCRIPT, basic_data(arena, scratch=arena["scratch"]))
    assert "action not allowed: git-clean" in out["git_clean"]
    assert "action not allowed: git-worktree-remove" in out["worktree_remove"]
    assert "action not allowed: docker-system-prune" in out["docker_prune"]
    assert "action not allowed: docker-volume-prune" in out["volume_prune"]
    assert "invalid recovery class" in out["bad_recovery"]
    assert "duplicate item id: g" in out["duplicate"]
    assert "unknown item field: extra" in out["unknown_field"]
    assert "not present" in out["absent"]
    assert "denied path (profile-root)" in out["profile"]
    assert "move item without destination" in out["move_without_destination"]
    assert "invalid sha256" in out["bad_sha"]
    assert out["good"] == "created"
    assert "already exists" in out["overwrite"]
    assert out["forced"] == "created"
    assert "item without path" in out["missing_path_field"]
    assert out["auto_ids"] == "created"
    assert out["auto_id_second"] == "item-0002"
    assert out["task_ok"] == "created"
    assert "identity-missing" in out["task_no_identity"]
    assert "identity-invalid" in out["task_bad_identity"]
    assert "action not allowed: task-remove" in out["task_log_name"]


COLLECTOR_SCRIPT = """
$out = [ordered]@{}
function Row($r) { [ordered]@{ status = $r.Status; reason = $r.Reason } }
$out.null_result = Row (Resolve-CollectorResult -Result $null)
$out.partial = Row (Resolve-CollectorResult -Result ([pscustomobject]@{ Status = 'present'; Complete = $false }))
$out.partial_flag = Row (Resolve-CollectorResult -Result @{ Status = 'absent'; Partial = $true })
$out.error = Row (Resolve-CollectorResult -Result ([pscustomobject]@{ Status = 'absent'; Error = 'access denied' }))
$out.failed = Row (Resolve-CollectorResult -Result @{ Status = 'candidate'; Failed = $true })
$out.empty_status = Row (Resolve-CollectorResult -Result @{ Status = '' })
$out.no_status = Row (Resolve-CollectorResult -Result ([pscustomobject]@{ Complete = $true }))
$out.complete = Row (Resolve-CollectorResult -Result ([pscustomobject]@{ Status = 'candidate'; Complete = $true }))
$out.plain = Row (Resolve-CollectorResult -Result @{ Status = 'absent' })
$out.original_kept = (Resolve-CollectorResult -Result @{ Status = 'present'; Complete = $false }).OriginalStatus
$clean = Invoke-Collector { 1; 2; 3 }
$out.collector_ok = [ordered]@{ status = $clean.Status; count = @($clean.Data).Count }
$thrown = Invoke-Collector { 'partial'; throw 'collector broke' }
$out.collector_thrown = Row $thrown
$out.collector_thrown_error = $thrown.Error
$ErrorActionPreference = 'Continue'
$noisy = Invoke-Collector { 'a'; Write-Error 'non terminating'; 'b' }
$out.collector_partial = Row $noisy
$out.collector_partial_data = @($noisy.Data).Count
$out.collector_partial_errors = @($noisy.Errors).Count
$ErrorActionPreference = 'Stop'
$silent = Invoke-Collector { }
$out.collector_empty = Row $silent
$out | ConvertTo-Json -Depth 4 -Compress
"""


@needs_windows
def test_collector_failure_becomes_unknown(tmp_path):
    out = run_ps(tmp_path, COLLECTOR_SCRIPT, {"plan": ""})
    for name in ("null_result", "partial", "partial_flag", "error", "failed", "empty_status", "no_status"):
        assert out[name]["status"] == "unknown", name
    assert out["null_result"]["reason"] == "collector-failed"
    assert out["partial"]["reason"] == "collector-partial"
    assert out["partial_flag"]["reason"] == "collector-partial"
    assert out["error"]["reason"] == "collector-failed"
    assert out["failed"]["reason"] == "collector-failed"
    assert out["empty_status"]["reason"] == "status-missing"
    assert out["no_status"]["reason"] == "status-missing"
    assert out["complete"] == {"status": "candidate", "reason": None}
    assert out["plain"] == {"status": "absent", "reason": None}
    assert out["original_kept"] == "present"
    assert out["collector_ok"] == {"status": "ok", "count": 3}
    assert out["collector_thrown"] == {"status": "unknown", "reason": "collector-failed"}
    assert out["collector_thrown_error"] == "collector broke"
    assert out["collector_partial"] == {"status": "unknown", "reason": "collector-partial"}
    assert out["collector_partial_data"] == 2
    assert out["collector_partial_errors"] == 1
    assert out["collector_empty"]["status"] == "ok"


GUARDED_PLAN_SCRIPT = """
$items = @(
    @{ id = 'keep_irrecoverable'; path = $data.file; action = 'delete'; recovery = 'irrecoverable' },
    @{ id = 'keep_changed'; path = $data.second; action = 'delete'; recovery = 'regenerable' },
    @{ id = 'remove_ok'; path = $data.tree; action = 'delete'; recovery = 'regenerable' }
)
$null = New-TestPlan -Path $data.plan -Items $items
[System.IO.File]::AppendAllText($data.second, 'changed after approval')
$out = [ordered]@{}
foreach ($id in 'keep_irrecoverable', 'keep_changed', 'remove_ok') {
    $plan = Import-CleanupPlan -Path $data.plan
    $item = @($plan.items) | Where-Object { $_.id -eq $id } | Select-Object -First 1
    $verdict = Test-PlanItemExecutable -Plan $plan -ItemId $id -SyncRoots @()
    if ($verdict.Ok) { Remove-Item -LiteralPath $item.path -Recurse -Force }
    $out[$id] = $verdict.Reason
}
$out | ConvertTo-Json -Compress
"""


@needs_windows
def test_guarded_execution_keeps_canaries_and_removes_the_approved_item(arena):
    out = run_ps(arena["scratch"], GUARDED_PLAN_SCRIPT, basic_data(arena))
    assert out["keep_irrecoverable"] == "irrecoverable-not-supported"
    assert out["keep_changed"] == "size-changed"
    assert out["remove_ok"] == ""
    assert arena["file"].read_bytes() == b"x" * 100
    assert arena["second"].exists()
    assert not arena["tree"].exists()
    assert arena["unicode"].exists()


@needs_windows
def test_plan_file_is_utf8_without_bom_and_valid_json(arena):
    create_standard_plan(arena)
    raw = arena["plan"].read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")
    parsed = json.loads(raw.decode("utf-8"))
    assert parsed["version"] == 2
    assert any("é" in item["path"] for item in parsed["items"])
