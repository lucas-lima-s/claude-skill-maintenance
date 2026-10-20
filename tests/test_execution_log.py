# ruff: noqa: E501
from __future__ import annotations

import json
import os
import re
import shutil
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
TARGET = SCRIPTS / "execution_log.ps1"

HAS_PWSH = shutil.which("pwsh") is not None
HAS_WINDOWS_POWERSHELL = shutil.which("powershell") is not None
WINDOWS = sys.platform == "win32"

needs_pwsh = pytest.mark.skipif(not HAS_PWSH, reason="pwsh is not installed")
needs_windows = pytest.mark.skipif(not (HAS_PWSH and WINDOWS), reason="needs pwsh on Windows")
needs_windows_powershell = pytest.mark.skipif(
    not (HAS_WINDOWS_POWERSHELL and WINDOWS), reason="Windows PowerShell 5.1 is not available"
)

PRELUDE = """$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$data = Get-Content -Raw -LiteralPath $env:EXLOG_DATA -Encoding UTF8 | ConvertFrom-Json
. (Join-Path $env:EXLOG_SCRIPTS $env:EXLOG_MODULE)
$script:MaintenanceConfigPath = $data.config_file
$script:UninstallProvider = { @() }
$script:ServiceProvider = { @() }
$script:ProcessProvider = { @() }
$script:InUseProvider = { [pscustomobject]@{ Complete = $true; Reason = $null; Lockers = @() } }
$fixedTime = [datetime]::SpecifyKind([datetime]'2026-10-20T10:00:00', [System.DateTimeKind]::Utc)
function Add-Approval([hashtable]$Item) {
    $defaults = @{ decision = 'approved'; decided_by = 'reviewer'; decided_utc = '2026-10-20T10:00:00.0000000Z'; evidence_state = 'ok' }
    foreach ($key in $defaults.Keys) { if (-not $Item.ContainsKey($key)) { $Item[$key] = $defaults[$key] } }
    $Item
}
function New-TestPlan {
    param($Items, [switch]$Current)
    $hashes = [ordered]@{ code = ('a' * 64); config = ('b' * 64); catalog = ('c' * 64) }
    if ($Current) { $hashes = Get-CurrentProvenanceHashes -ConfigPath $data.config_file -CatalogPath $data.catalog_file }
    New-CleanupPlan -Path $data.plan_file -Items @($Items | ForEach-Object { Add-Approval $_ }) -CodeSha256 $hashes.code -ConfigSha256 $hashes.config -CatalogSha256 $hashes.catalog -SyncRoots @() -Force -CreatedUtc $fixedTime
}
$clock = { [datetime]::SpecifyKind([datetime]'2026-10-20T10:00:00', [System.DateTimeKind]::Utc) }
$differentVolume = { param($a, $b) $false }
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

HEX12 = re.compile(r"^[0-9a-f]{12}$")


def run_script(workdir: Path, body: str, data: dict, shell: str = "pwsh", module: str = "cleanup_helpers.ps1") -> Any:
    workdir.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex
    data_file = workdir / f"data_{token}.json"
    data_file.write_text(json.dumps(data), encoding="utf-8")
    script = workdir / f"run_{token}.ps1"
    script.write_text("\ufeff" + PRELUDE + body, encoding="utf-8")
    env = {
        **os.environ,
        "EXLOG_DATA": str(data_file),
        "EXLOG_SCRIPTS": str(SCRIPTS),
        "EXLOG_MODULE": module,
        "SKILLS_REPOS_ROOT": str(data.get("base", "")),
    }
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


CATALOG_ENTRY = {
    "id": "c-any",
    "pattern": "%REPOS_ROOT%\\**",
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


def read_entries(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def finals(entries: list[dict]) -> list[dict]:
    return [entry for entry in entries if entry.get("phase") != "attempt"]


def attempts(entries: list[dict]) -> list[dict]:
    return [entry for entry in entries if entry.get("phase") == "attempt"]


def age_tree(path: Path, days: int = 90) -> None:
    stamp = time.time() - days * 86400
    for dirpath, _dirnames, filenames in os.walk(path, topdown=False):
        for name in filenames:
            os.utime(os.path.join(dirpath, name), (stamp, stamp))
        os.utime(dirpath, (stamp, stamp))


@pytest.fixture
def arena(tmp_path):
    base = tmp_path.resolve()
    layout = {
        "base": base,
        "logroot": base / "logroot",
        "work": base / "work",
        "origin": base / "origin",
        "quarantine": base / "quarantine",
        "canary_dir": base / "canary",
        "scratch": base / "scratch",
        "plan_file": base / "scratch" / "plan.json",
        "config_file": base / "scratch" / "maintenance.json",
        "catalog_file": base / "scratch" / "catalog.json",
    }
    for key in ("logroot", "work", "origin", "quarantine", "canary_dir", "scratch"):
        layout[key].mkdir()
    layout["config_file"].write_text(
        json.dumps(
            {"require_execution_log": False, "in_use_guard": False, "catalog_path": str(layout["catalog_file"])}
        ),
        encoding="utf-8",
    )
    layout["catalog_file"].write_text(
        json.dumps({"schemaVersion": 1, "entries": [CATALOG_ENTRY]}),
        encoding="utf-8",
    )
    canary = layout["canary_dir"] / "canary.txt"
    canary.write_bytes(b"canary-content-must-never-change")
    before = (canary.read_bytes(), canary.stat().st_mtime_ns, sorted(p.name for p in layout["canary_dir"].iterdir()))
    layout["log"] = layout["logroot"] / "maintenance" / "run1" / "execution-log.jsonl"
    yield layout
    after = (canary.read_bytes(), canary.stat().st_mtime_ns, sorted(p.name for p in layout["canary_dir"].iterdir()))
    assert after == before


def arena_data(arena: dict, **extra) -> dict:
    data = {key: str(value) for key, value in arena.items()}
    data.update({key: str(value) if isinstance(value, Path) else value for key, value in extra.items()})
    return data


def run(arena: dict, body: str, shell: str = "pwsh", module: str = "cleanup_helpers.ps1", **extra) -> Any:
    return run_script(arena["scratch"], body, arena_data(arena, **extra), shell=shell, module=module)


NEW_LOG = "$log = New-ExecutionLog -Root $data.logroot -RunId 'run1'\n"


@needs_windows
def test_new_log_creates_the_file_under_maintenance_run_and_is_idempotent(arena):
    body = (
        NEW_LOG
        + "Add-ExecutionLogEntry -Log $log -Lot 'a' -Action delete -Path 'x' -Status ok -Clock $clock | Out-Null\n"
        + "$again = New-ExecutionLog -Root $data.logroot -RunId 'run1'\n"
        + "Write-Result @{ path = $log.Path; same = ($again.Path -eq $log.Path) }"
    )
    out = run(arena, body)
    assert Path(out["path"]).resolve() == arena["log"].resolve()
    assert out["same"] is True
    assert len(read_entries(arena["log"])) == 1


@needs_windows
def test_entry_format_fields_encoding_and_line_discipline(arena):
    body = (
        NEW_LOG
        + "Add-ExecutionLogEntry -Log $log -Lot 'lot-a' -Action delete -Path (Join-Path $data.work 'cache') "
        + "-Bytes 1234 -Backup 'bundle-1' -Status ok -Reason 'done' -PlanItemId 'item-1' -Clock $clock | Out-Null\n"
        + "Add-ExecutionLogEntry -Log $log -Lot 'lot-a' -Action skip -Status skipped -Reason 'accent \u00e7\u00e3o' "
        + "-Clock $clock | Out-Null\n"
        + "Write-Result @{ done = $true }"
    )
    run(arena, body)
    raw = arena["log"].read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")
    assert raw.endswith(b"\n")
    assert b"\r" not in raw
    assert raw.isascii()
    first, second = read_entries(arena["log"])
    assert first == {
        "schema": 1,
        "utc": "2026-10-20T10:00:00.0000000Z",
        "run_id": "run1",
        "lot": "lot-a",
        "action": "delete",
        "status": "ok",
        "plan_item_id": "item-1",
        "bytes": 1234,
        "path": str(arena["work"] / "cache"),
        "path_redacted": False,
        "backup": "bundle-1",
        "backup_redacted": False,
        "reason": "done",
    }
    assert second["action"] == "skip"
    assert second["bytes"] is None
    assert second["path"] is None
    assert second["plan_item_id"] is None
    assert second["reason"] == "accent \u00e7\u00e3o"


@needs_windows
def test_entries_are_only_appended_and_earlier_bytes_never_change(arena):
    first = (
        NEW_LOG
        + "1..3 | ForEach-Object { Add-ExecutionLogEntry -Log $log -Lot 'a' -Action delete -Path \"p$_\" -Status ok "
        + "-Clock $clock | Out-Null }\nWrite-Result @{ done = $true }"
    )
    run(arena, first)
    snapshot = arena["log"].read_bytes()
    second = (
        NEW_LOG
        + "Add-ExecutionLogEntry -Log $log -Lot 'a' -Action delete -Path 'p4' -Status failed -Clock $clock | Out-Null\n"
        + "Write-Result @{ done = $true }"
    )
    run(arena, second)
    grown = arena["log"].read_bytes()
    assert grown.startswith(snapshot)
    assert len(grown) > len(snapshot)
    assert [entry["path"] for entry in read_entries(arena["log"])] == ["p1", "p2", "p3", "p4"]


@needs_windows
def test_a_truncated_last_line_is_repaired_on_the_next_write_without_losing_earlier_lines(arena):
    seed = (
        NEW_LOG
        + "1..2 | ForEach-Object { Add-ExecutionLogEntry -Log $log -Lot 'a' -Action delete -Path \"p$_\" -Status ok "
        + "-Clock $clock | Out-Null }\nWrite-Result @{ done = $true }"
    )
    run(arena, seed)
    intact = arena["log"].read_bytes()
    with arena["log"].open("ab") as handle:
        handle.write(b'{"schema":1,"lot":"a","stat')
    body = (
        NEW_LOG
        + "$before = Read-ExecutionLog -Log $log\n"
        + "$stop = Test-BatchShouldStop -Log $log -Lot 'a'\n"
        + "Add-ExecutionLogEntry -Log $log -Lot 'a' -Action delete -Path 'p3' -Status ok -Clock $clock | Out-Null\n"
        + "$after = Read-ExecutionLog -Log $log\n"
        + "Write-Result @{ tail = $before.TruncatedTail; stop = $stop; tailAfter = $after.TruncatedTail; "
        + "corrupt = $after.Corrupt }"
    )
    out = run(arena, body)
    assert out == {"tail": True, "stop": True, "tailAfter": False, "corrupt": 0}
    assert arena["log"].read_bytes().startswith(intact)
    entries = read_entries(arena["log"])
    assert [entry["path"] for entry in entries] == ["p1", "p2", None, "p3"]
    assert entries[2]["status"] == "unknown"
    assert entries[2]["reason"] == "truncated-tail-discarded"


@needs_windows
def test_a_complete_last_line_missing_only_its_newline_is_kept(arena):
    seed = (
        NEW_LOG
        + "Add-ExecutionLogEntry -Log $log -Lot 'a' -Action delete -Path 'p1' -Status ok -Clock $clock | Out-Null\n"
    )
    run(arena, seed + "Write-Result @{ done = $true }")
    arena["log"].write_bytes(arena["log"].read_bytes().rstrip(b"\n"))
    body = (
        NEW_LOG
        + "Add-ExecutionLogEntry -Log $log -Lot 'a' -Action delete -Path 'p2' -Status ok -Clock $clock | Out-Null\n"
        + "Write-Result @{ done = $true }"
    )
    run(arena, body)
    entries = read_entries(arena["log"])
    assert [entry["path"] for entry in entries] == ["p1", "p2"]


@needs_windows
def test_secret_shaped_paths_are_recorded_as_count_and_short_hash_only(arena):
    secret = str(arena["work"] / ".ssh" / "id_rsa")
    key_backup = str(arena["scratch"] / "server.pem")
    body = (
        NEW_LOG
        + "Add-ExecutionLogEntry -Log $log -Lot 'a' -Action delete -Path $data.secret -Backup $data.key_backup "
        + "-Status refused -Reason ('denied ' + $data.secret + ' and ' + $data.key_backup) -Clock $clock | Out-Null\n"
        + "Add-ExecutionLogEntry -Log $log -Lot 'a' -Action delete -Path (Join-Path $data.work 'plain.txt') "
        + "-Status ok -Clock $clock | Out-Null\n"
        + "Write-Result @{ done = $true }"
    )
    run(arena, body, secret=secret, key_backup=key_backup)
    text = arena["log"].read_text(encoding="utf-8")
    for fragment in (".ssh", "id_rsa", "server.pem"):
        assert fragment not in text
    redacted, plain = read_entries(arena["log"])
    assert redacted["path"] is None
    assert redacted["path_redacted"] is True
    assert redacted["path_segments"] == len(Path(secret).parts)
    assert HEX12.match(redacted["path_sha256_12"])
    assert redacted["backup"] is None
    assert redacted["backup_redacted"] is True
    assert HEX12.match(redacted["backup_sha256_12"])
    assert redacted["reason"] == "denied <path> and <path>"
    assert plain["path"] == str(arena["work"] / "plain.txt")
    assert plain["path_redacted"] is False
    assert "path_sha256_12" not in plain


@needs_windows
def test_a_failed_or_unknown_entry_stops_only_its_own_lot(arena):
    body = (
        NEW_LOG
        + "$states = [ordered]@{}\n"
        + "$states.empty = Test-BatchShouldStop -Log $log -Lot 'a'\n"
        + "Add-ExecutionLogEntry -Log $log -Lot 'a' -Action delete -Path 'p1' -Status ok -Clock $clock | Out-Null\n"
        + "Add-ExecutionLogEntry -Log $log -Lot 'a' -Action delete -Path 'p2' -Status skipped -Clock $clock | Out-Null\n"
        + "Add-ExecutionLogEntry -Log $log -Lot 'a' -Action delete -Path 'p3' -Status refused -Clock $clock | Out-Null\n"
        + "$states.clean = Test-BatchShouldStop -Log $log -Lot 'a'\n"
        + "Add-ExecutionLogEntry -Log $log -Lot 'a' -Action delete -Path 'p4' -Status failed -Clock $clock | Out-Null\n"
        + "Add-ExecutionLogEntry -Log $log -Lot 'b' -Action delete -Path 'p5' -Status unknown -Clock $clock | Out-Null\n"
        + "$states.a_after_failed = Test-BatchShouldStop -Log $log -Lot 'a'\n"
        + "$states.b_after_unknown = Test-BatchShouldStop -Log $log -Lot 'b'\n"
        + "$states.c_other = Test-BatchShouldStop -Log $log -Lot 'c'\n"
        + "Write-Result $states"
    )
    assert run(arena, body) == {
        "empty": False,
        "clean": False,
        "a_after_failed": True,
        "b_after_unknown": True,
        "c_other": False,
    }


@needs_windows
def test_an_unreadable_inner_line_stops_every_lot(arena):
    seed = (
        NEW_LOG
        + "Add-ExecutionLogEntry -Log $log -Lot 'a' -Action delete -Path 'p1' -Status ok -Clock $clock | Out-Null\n"
    )
    run(arena, seed + "Write-Result @{ done = $true }")
    with arena["log"].open("ab") as handle:
        handle.write(b"not json at all\n")
    body = (
        NEW_LOG
        + "Add-ExecutionLogEntry -Log $log -Lot 'a' -Action delete -Path 'p2' -Status ok -Clock $clock | Out-Null\n"
        + "$summary = Get-ExecutionLogSummary -Log $log\n"
        + "Write-Result @{ stop = (Test-BatchShouldStop -Log $log -Lot 'zzz'); corrupt = $summary.Corrupt }"
    )
    assert run(arena, body) == {"stop": True, "corrupt": 1}


@needs_windows
def test_summary_counts_by_lot_and_status_and_sums_bytes_of_ok_entries(arena):
    body = (
        NEW_LOG
        + "Add-ExecutionLogEntry -Log $log -Lot 'a' -Action delete -Path 'p1' -Bytes 100 -Status ok -Clock $clock | Out-Null\n"
        + "Add-ExecutionLogEntry -Log $log -Lot 'a' -Action delete -Path 'p2' -Bytes 50 -Status failed -Clock $clock | Out-Null\n"
        + "Add-ExecutionLogEntry -Log $log -Lot 'b' -Action move -Path 'p3' -Bytes 7 -Status ok -Clock $clock | Out-Null\n"
        + "Add-ExecutionLogEntry -Log $log -Lot 'b' -Action docker-rm -Path 'v1' -Status skipped -Clock $clock | Out-Null\n"
        + "$s = Get-ExecutionLogSummary -Log $log\n"
        + "Write-Result @{ total = $s.Total; bytes = $s.Bytes; by = $s.ByStatus; lots = @($s.Lots) }"
    )
    out = run(arena, body)
    assert out["total"] == 4
    assert out["bytes"] == 107
    assert out["by"] == {"ok": 2, "skipped": 1, "failed": 1, "refused": 0, "unknown": 0}
    lots = {lot["Lot"]: lot for lot in out["lots"]}
    assert lots["a"]["Total"] == 2 and lots["a"]["Bytes"] == 100 and lots["a"]["Stopped"] is True
    assert lots["b"]["Total"] == 2 and lots["b"]["Bytes"] == 7 and lots["b"]["Stopped"] is False
    assert lots["b"]["skipped"] == 1


PLAN_THREE = """
$items = @(
    @{ id = 'i1'; path = 'img-one'; action = 'docker-rmi'; recovery = 'regenerable'; approved_identity = ('sha256:' + ('1' * 64)) },
    @{ id = 'i2'; path = 'img-two'; action = 'docker-rmi'; recovery = 'regenerable'; approved_identity = ('sha256:' + ('2' * 64)) },
    @{ id = 'i3'; path = 'img-three'; action = 'docker-rmi'; recovery = 'regenerable'; approved_identity = ('sha256:' + ('3' * 64)) }
)
$plan = New-TestPlan -Items $items
"""


@needs_windows
def test_plan_completeness_needs_a_final_entry_for_every_item(arena):
    body = (
        NEW_LOG
        + PLAN_THREE
        + "function Add-Item($id, $status) { Add-ExecutionLogEntry -Log $log -Lot 'a' -Action docker-rm -Path $id "
        + "-Status $status -PlanItemId $id -Clock $clock | Out-Null }\n"
        + "$r = [ordered]@{}\n"
        + "$r.none = Test-ExecutionLogComplete -Log $log -Plan $plan\n"
        + "Add-Item 'i1' 'ok'\n"
        + "Add-Item 'i2' 'unknown'\n"
        + "$r.partial = Test-ExecutionLogComplete -Log $log -Plan $plan\n"
        + "Add-Item 'i2' 'failed'\n"
        + "$r.missing = Test-ExecutionLogComplete -Log $log -Plan $plan\n"
        + "Add-Item 'i3' 'refused'\n"
        + "Add-Item 'stranger' 'ok'\n"
        + "$r.full = Test-ExecutionLogComplete -Log $log -Plan $plan\n"
        + "$r.from_path = Test-ExecutionLogComplete -Log $log.Path -Plan $data.plan_file\n"
        + "Write-Result $r"
    )
    out = run(arena, body)
    assert out["none"]["Complete"] is False
    assert out["none"]["Reason"] == "incomplete"
    assert out["none"]["Missing"] == ["i1", "i2", "i3"]
    assert out["partial"]["Complete"] is False
    assert out["partial"]["NotFinal"] == ["i2"]
    assert out["partial"]["Missing"] == ["i3"]
    assert out["missing"]["Complete"] is False
    assert out["missing"]["Missing"] == ["i3"]
    assert out["missing"]["Failed"] == ["i2"]
    assert out["full"]["Complete"] is True
    assert out["full"]["Reason"] is None
    assert out["full"]["Failed"] == ["i2"]
    assert out["full"]["Refused"] == ["i3"]
    assert out["full"]["Unplanned"] == ["stranger"]
    assert out["from_path"]["Complete"] is True


@needs_windows
def test_completeness_refuses_a_tampered_plan(arena):
    body = (
        NEW_LOG
        + PLAN_THREE
        + "$tampered = Get-Content -Raw -LiteralPath $data.plan_file | ConvertFrom-Json\n"
        + "$tampered.items[0].path = 'img-other'\n"
        + "$r = Test-ExecutionLogComplete -Log $log -Plan $tampered\n"
        + "Write-Result @{ complete = $r.Complete; reason = $r.Reason }"
    )
    out = run(arena, body)
    assert out == {"complete": False, "reason": "plan-invalid:plan-hash-mismatch"}


@needs_windows
def test_new_log_refuses_denied_missing_and_invalid_roots(arena):
    ssh_root = arena["base"] / ".ssh"
    ssh_root.mkdir()
    body = (
        "function Probe($root, $run) { try { New-ExecutionLog -Root $root -RunId $run | Out-Null; 'created' } "
        "catch { $_.Exception.Message } }\n"
        "$r = [ordered]@{}\n"
        "$r.profile = Probe $env:USERPROFILE 'run1'\n"
        "$r.drive = Probe ([System.IO.Path]::GetPathRoot($data.base)) 'run1'\n"
        "$r.system = Probe $env:SystemRoot 'run1'\n"
        "$r.secret = Probe $data.ssh_root 'run1'\n"
        "$r.missing = Probe (Join-Path $data.base 'nowhere') 'run1'\n"
        "$r.relative = Probe 'relative\\root' 'run1'\n"
        "$r.bad_run = Probe $data.logroot '..\\escape'\n"
        "$r.empty_run_dot = Probe $data.logroot 'run1.'\n"
        "Write-Result $r"
    )
    out = run(arena, body, ssh_root=ssh_root)
    assert out["profile"] == "execution log refused: root-denied:profile-root"
    assert out["drive"] == "execution log refused: root-denied:drive-root"
    assert out["system"].startswith("execution log refused: root-denied:")
    assert out["secret"] == "execution log refused: root-denied:secret-shape"
    assert out["missing"] == "execution log refused: root-missing"
    assert out["relative"].startswith("execution log refused: root-denied:")
    assert out["bad_run"] == "execution log refused: invalid-run-id"
    assert out["empty_run_dot"] == "execution log refused: invalid-run-id"
    assert not (ssh_root / "maintenance").exists()
    assert not (arena["base"] / "nowhere").exists()
    assert not (arena["logroot"] / "maintenance").exists()


@needs_windows
def test_new_log_refuses_a_junction_in_the_path(arena):
    link = arena["base"] / "linked"
    created = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(arena["logroot"])], capture_output=True, text=True, check=False
    )
    if created.returncode != 0:
        pytest.skip("cannot create a junction here")
    try:
        body = (
            "$message = try { New-ExecutionLog -Root $data.link -RunId 'run1' | Out-Null; 'created' } "
            "catch { $_.Exception.Message }\n"
            "Write-Result @{ message = $message }"
        )
        out = run(arena, body, link=link)
        assert out["message"].startswith("execution log refused: root-denied:reparse")
        assert not (arena["logroot"] / "maintenance").exists()
    finally:
        os.rmdir(link)


@needs_windows
def test_add_entry_rejects_invalid_values(arena):
    body = (
        NEW_LOG
        + "function Attempt($sb) { try { & $sb | Out-Null; 'accepted' } catch { 'rejected' } }\n"
        + "$r = [ordered]@{}\n"
        + "$r.action = Attempt { Add-ExecutionLogEntry -Log $log -Lot 'a' -Action 'purge' -Status ok }\n"
        + "$r.status = Attempt { Add-ExecutionLogEntry -Log $log -Lot 'a' -Action delete -Status 'done' }\n"
        + "$r.lot = Attempt { Add-ExecutionLogEntry -Log $log -Lot '..\\x' -Action delete -Status ok }\n"
        + "$r.bytes = Attempt { Add-ExecutionLogEntry -Log $log -Lot 'a' -Action delete -Status ok -Bytes -5 }\n"
        + "$r.log = Attempt { Add-ExecutionLogEntry -Log 'C:\\x\\y.jsonl' -Lot 'a' -Action delete -Status ok }\n"
        + "$r.valid = Attempt { Add-ExecutionLogEntry -Log $log -Lot 'a' -Action delete -Status ok }\n"
        + "Write-Result $r"
    )
    out = run(arena, body)
    assert out == {
        "action": "rejected",
        "status": "rejected",
        "lot": "rejected",
        "bytes": "rejected",
        "log": "rejected",
        "valid": "accepted",
    }
    assert len(read_entries(arena["log"])) == 1


@needs_windows
def test_safe_delete_without_a_log_is_unchanged_and_with_a_log_records_every_outcome(arena):
    for name in ("a", "b", "c", "keepme"):
        folder = arena["work"] / name
        folder.mkdir()
        (folder / "data.bin").write_bytes(b"x" * 64)
    age_tree(arena["work"] / "c")
    secret = arena["work"] / ".ssh"
    secret.mkdir()
    (secret / "id_rsa").write_text("never", encoding="utf-8")
    body = (
        NEW_LOG
        + "$exempt = @{ Exempt = $true; CatalogId = 'c-any'; CatalogPath = $data.catalog_file }\n"
        + "$items = @(\n"
        + "  @{ id = 'a'; path = (Join-Path $data.work 'a'); action = 'delete'; recovery = 'recoverable'; backup = 'bundle-a' },\n"
        + "  @{ id = 'b'; path = (Join-Path $data.work 'b'); action = 'delete'; recovery = 'regenerable' }\n"
        + ")\n"
        + "$plan = New-TestPlan -Items $items -Current\n"
        + "[IO.File]::WriteAllBytes((Join-Path $data.work 'b\\data.bin'), [byte[]](1..200))\n"
        + "$plain = Invoke-SafeDelete -Path (Join-Path $data.work 'c') @exempt\n"
        + "$r = [ordered]@{}\n"
        + "$r.plain_status = $plain.Status\n"
        + "$r.plain_has_log_fields = ($null -ne $plain.PSObject.Properties['Logged'])\n"
        + "$ok = Invoke-SafeDelete -Path (Join-Path $data.work 'a') -Plan $plan -ItemId 'a' -ExecutionLog $log -Lot 'l1'\n"
        + "$drift = Invoke-SafeDelete -Path (Join-Path $data.work 'b') -Plan $plan -ItemId 'b' -ExecutionLog $log -Lot 'l1'\n"
        + "$gone = Invoke-SafeDelete -Path (Join-Path $data.work 'ghost') @exempt -ExecutionLog $log -Lot 'l1'\n"
        + "$secret = Invoke-SafeDelete -Path (Join-Path $data.work '.ssh') @exempt -ExecutionLog $log -Lot 'l1'\n"
        + "$badlot = Invoke-SafeDelete -Path (Join-Path $data.work 'keepme') @exempt -ExecutionLog $log -Lot '..'\n"
        + "$r.statuses = @($ok.Status, $drift.Status, $gone.Status, $secret.Status, $badlot.Status)\n"
        + "$r.logged = @($ok.Logged, $drift.Logged, $gone.Logged, $secret.Logged)\n"
        + "$r.stopped = @($ok.BatchStopped, $drift.BatchStopped)\n"
        + "Write-Result $r"
    )
    out = run(arena, body)
    assert out["plain_status"] == "removed"
    assert out["plain_has_log_fields"] is False
    assert out["statuses"] == ["removed", "REFUSED", "absent", "PROTECTED", "REFUSED"]
    assert out["logged"] == [True, True, True, True]
    assert out["stopped"] == [False, False]
    entries = read_entries(arena["log"])
    assert [(e["status"], e["plan_item_id"]) for e in finals(entries)] == [
        ("ok", "a"),
        ("refused", "b"),
        ("skipped", None),
        ("refused", None),
    ]
    assert [(e["status"], e["plan_item_id"], e["phase"]) for e in attempts(entries)] == [("unknown", "a", "attempt")]
    assert entries.index(attempts(entries)[0]) < entries.index(finals(entries)[0])
    assert attempts(entries)[0]["attempt_id"] == finals(entries)[0]["attempt_id"]
    assert finals(entries)[0]["bytes"] == 64
    assert finals(entries)[0]["backup"] == "bundle-a"
    assert finals(entries)[0]["action"] == "delete"
    assert "size-changed" in finals(entries)[1]["reason"]
    assert finals(entries)[2]["reason"] == "absent"
    assert finals(entries)[3]["path"] is None and finals(entries)[3]["path_redacted"] is True
    assert ".ssh" not in arena["log"].read_text(encoding="utf-8")
    assert not (arena["work"] / "a").exists()
    assert not (arena["work"] / "c").exists()
    assert (arena["work"] / "b").exists()
    assert (arena["work"] / "keepme" / "data.bin").exists()
    assert (secret / "id_rsa").exists()


@needs_windows
def test_safe_delete_stops_the_lot_after_an_unknown_state_and_leaves_the_target_alone(arena):
    victim = arena["work"] / "victim"
    victim.mkdir()
    (victim / "data.bin").write_bytes(b"x" * 64)
    other = arena["work"] / "other"
    other.mkdir()
    (other / "data.bin").write_bytes(b"x" * 64)
    age_tree(victim)
    age_tree(other)
    body = (
        NEW_LOG
        + "$exempt = @{ Exempt = $true; CatalogId = 'c-any'; CatalogPath = $data.catalog_file }\n"
        + "$real = $script:PathAttributeProvider\n"
        + "$script:PathAttributeProvider = { param($p) throw [System.IO.IOException]::new('simulated') }\n"
        + "$doubt = Invoke-SafeDelete -Path (Join-Path $data.work 'ghost') @exempt -ExecutionLog $log -Lot 'l1'\n"
        + "$script:PathAttributeProvider = $real\n"
        + "$after = Invoke-SafeDelete -Path (Join-Path $data.work 'victim') @exempt -ExecutionLog $log -Lot 'l1'\n"
        + "$elsewhere = Invoke-SafeDelete -Path (Join-Path $data.work 'other') @exempt -ExecutionLog $log -Lot 'l2'\n"
        + "Write-Result @{ doubt = @($doubt.Status, $doubt.BatchStopped); after = @($after.Status, $after.Reason, "
        + "$after.BatchStopped); elsewhere = $elsewhere.Status }"
    )
    out = run(arena, body)
    assert out == {
        "doubt": ["unknown", True],
        "after": ["REFUSED", "batch-stopped", True],
        "elsewhere": "REFUSED",
    }
    entries = read_entries(arena["log"])
    assert [(e["lot"], e["status"], e["reason"], e.get("phase")) for e in entries] == [
        ("l1", "unknown", "unknown", None),
        ("l1", "refused", "batch-stopped", None),
        ("l2", "refused", "batch-stopped", None),
    ]
    assert (victim / "data.bin").exists()
    assert (other / "data.bin").exists()


def make_move_origins(arena: dict, names: list[str]) -> None:
    for name in names:
        folder = arena["origin"] / name
        folder.mkdir()
        (folder / "f.bin").write_bytes(b"q" * 64)


MOVE_PLAN = """
$items = @()
foreach ($name in $data.names) {
    $items += @{ id = $name; path = (Join-Path $data.origin $name); action = 'move'; recovery = 'quarantine'; destination = $data.quarantine }
}
$plan = New-TestPlan -Items $items -Current
function Invoke-Move($index, $lot) {
    Move-ToQuarantine -Path $plan.items[$index].path -QuarantineRoot $data.quarantine -PlanItem $plan.items[$index] -Plan $plan -IsSameVolume $differentVolume -Clock $clock -ExecutionLog $log -Lot $lot
}
"""


@needs_windows
def test_quarantine_move_records_each_result_and_stops_the_lot_after_a_failure(arena):
    names = ["q1", "q2", "q3", "q4", "q5"]
    make_move_origins(arena, names)
    body = (
        NEW_LOG
        + MOVE_PLAN
        + "[IO.File]::WriteAllBytes((Join-Path $data.origin 'q2\\f.bin'), [byte[]](1..200))\n"
        + "$m1 = Invoke-Move 0 'q'\n"
        + "$m2 = Invoke-Move 1 'q'\n"
        + "$script:QuarantineFaultHook = { param($Point, $ItemId) if ($Point -eq 'after-copy') { throw 'simulated' } }\n"
        + "$m3 = Invoke-Move 2 'q'\n"
        + "$script:QuarantineFaultHook = $null\n"
        + "$m4 = Invoke-Move 3 'q'\n"
        + "$m5 = Invoke-Move 4 'other'\n"
        + "$check = Test-ExecutionLogComplete -Log $log -Plan $plan\n"
        + "Write-Result @{ statuses = @($m1.Status, $m2.Status, $m3.Status, $m4.Status, $m5.Status); "
        + "reasons = @($m4.Reason); stopped = @($m1.BatchStopped, $m3.BatchStopped, $m5.BatchStopped); "
        + "complete = $check.Complete; failed = @($check.Failed) }"
    )
    out = run(arena, body, names=names)
    assert out["statuses"] == ["quarantined", "refused", "failed", "refused", "refused"]
    assert out["reasons"] == ["batch-stopped"]
    assert out["stopped"] == [False, True, True]
    assert out["complete"] is True
    assert out["failed"] == ["q3"]
    entries = read_entries(arena["log"])
    assert [(e["plan_item_id"], e["lot"], e["status"], e["action"]) for e in finals(entries)] == [
        ("q1", "q", "ok", "quarantine"),
        ("q2", "q", "refused", "quarantine"),
        ("q3", "q", "failed", "quarantine"),
        ("q4", "q", "refused", "quarantine"),
        ("q5", "other", "refused", "quarantine"),
    ]
    assert [e["plan_item_id"] for e in attempts(entries)] == ["q1", "q3"]
    for attempt in attempts(entries):
        closing = [e for e in finals(entries) if e.get("attempt_id") == attempt["attempt_id"]]
        assert len(closing) == 1 and closing[0]["plan_item_id"] == attempt["plan_item_id"]
        assert entries.index(attempt) < entries.index(closing[0])
    done = finals(entries)
    assert done[0]["bytes"] == 64
    assert done[0]["backup"].startswith(str(arena["quarantine"]))
    assert "size-changed" in done[1]["reason"]
    assert "simulated" in done[2]["reason"]
    assert done[3]["reason"] == "batch-stopped"
    assert done[4]["reason"] == "batch-stopped"
    assert done[4]["plan_sha256"] == done[0]["plan_sha256"]
    for survivor in ("q2", "q3", "q4", "q5"):
        assert (arena["origin"] / survivor).exists()
    assert not (arena["origin"] / "q1").exists()


@needs_windows
def test_quarantine_move_without_a_log_is_unchanged(arena):
    make_move_origins(arena, ["q1"])
    body = (
        MOVE_PLAN.replace("-ExecutionLog $log -Lot $lot", "")
        + "$m = Invoke-Move 0 'q'\n"
        + "Write-Result @{ status = $m.Status; has_log_fields = ($null -ne $m.PSObject.Properties['Logged']) }"
    )
    out = run(arena, body, names=["q1"])
    assert out == {"status": "quarantined", "has_log_fields": False}


@needs_windows
def test_quarantine_batch_logs_the_items_it_did_not_attempt(arena):
    names = ["q1", "q2", "q3"]
    make_move_origins(arena, names)
    body = (
        NEW_LOG
        + MOVE_PLAN
        + "$script:QuarantineFaultHook = { param($Point, $ItemId) if ($ItemId -eq 'q1' -and $Point -eq 'after-copy') { throw 'simulated' } }\n"
        + "$results = Invoke-QuarantineBatch -Plan $plan -QuarantineRoot $data.quarantine -IsSameVolume $differentVolume "
        + "-Clock $clock -ExecutionLog $log -Lot 'batch'\n"
        + "$check = Test-ExecutionLogComplete -Log $log -Plan $plan\n"
        + "Write-Result @{ statuses = @($results | ForEach-Object { $_.Status }); complete = $check.Complete }"
    )
    out = run(arena, body, names=names)
    assert out == {"statuses": ["failed", "not-attempted", "not-attempted"], "complete": True}
    entries = finals(read_entries(arena["log"]))
    assert [(e["plan_item_id"], e["status"], e["reason"]) for e in entries][1:] == [
        ("q2", "skipped", "batch-stopped"),
        ("q3", "skipped", "batch-stopped"),
    ]
    for name in names:
        assert (arena["origin"] / name / "f.bin").exists()


@needs_windows
@pytest.mark.parametrize("shell", ["pwsh", pytest.param("powershell", marks=needs_windows_powershell)])
def test_an_intent_carries_an_optional_reason_and_defaults_to_attempt(arena, shell):
    body = (
        NEW_LOG
        + "$plain = New-ExecutionIntent -Log $log -Lot 'a' -Action delete -Path 'p1' -PlanItemId 'i1'\n"
        + "Write-ExecutionIntent -Intent $plain\n"
        + "$noted = New-ExecutionIntent -Log $log -Lot 'a' -Action docker-rm -Path 'p2' -PlanItemId 'i2' -Reason 'attempt; until=x; du-before total=1GB'\n"
        + "Write-ExecutionIntent -Intent $noted\n"
        + "$legacy = [pscustomobject]@{ Log = $log; Lot = 'a'; Action = 'delete'; AttemptId = 'abcdef0123456789'; Path = 'p3'; Bytes = $null; Backup = ''; PlanItemId = 'i3'; PlanSha256 = ''; Written = $false }\n"
        + "Write-ExecutionIntent -Intent $legacy\n"
        + "Write-Result @{ open = @(Get-ExecutionLogOpenAttempts -Entries (Read-ExecutionLog -Log $log).Entries).Count }"
    )
    out = run(arena, body, shell=shell)
    assert out["open"] == 3
    reasons = [entry["reason"] for entry in read_entries(arena["log"])]
    assert reasons == ["attempt", "attempt; until=x; du-before total=1GB", "attempt"]
    assert {entry["phase"] for entry in read_entries(arena["log"])} == {"attempt"}


@needs_pwsh
def test_script_parses_under_pwsh():
    env = {**os.environ, "PARSE_TARGET": str(TARGET)}
    result = subprocess.run(
        ["pwsh", "-NoProfile", "-Command", PARSE_COMMAND], capture_output=True, text=True, env=env, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr


@needs_windows_powershell
def test_script_parses_under_windows_powershell():
    env = {**os.environ, "PARSE_TARGET": str(TARGET)}
    result = subprocess.run(
        ["powershell", "-NoProfile", "-Command", PARSE_COMMAND], capture_output=True, text=True, env=env, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr


@needs_windows
@needs_windows_powershell
def test_round_trip_under_windows_powershell(arena):
    body = (
        NEW_LOG
        + PLAN_THREE
        + "Add-ExecutionLogEntry -Log $log -Lot 'a' -Action docker-rm -Path 'img-one' -Bytes 10 -Status ok -PlanItemId 'i1' -Clock $clock | Out-Null\n"
        + "Add-ExecutionLogEntry -Log $log -Lot 'a' -Action delete -Path $data.secret -Status refused -PlanItemId 'i2' -Clock $clock | Out-Null\n"
        + "$stream = [System.IO.File]::Open($log.Path, 'Append', 'Write', 'Read')\n"
        + '$junk = [System.Text.Encoding]::UTF8.GetBytes(\'{"lot":"a","sta\')\n'
        + "$stream.Write($junk, 0, $junk.Length); $stream.Dispose()\n"
        + "Add-ExecutionLogEntry -Log $log -Lot 'a' -Action docker-rm -Path 'img-three' -Status failed -PlanItemId 'i3' -Clock $clock | Out-Null\n"
        + "$summary = Get-ExecutionLogSummary -Log $log\n"
        + "$check = Test-ExecutionLogComplete -Log $log -Plan $plan\n"
        + "Write-Result @{ total = $summary.Total; bytes = $summary.Bytes; stop = (Test-BatchShouldStop -Log $log -Lot 'a'); "
        + "complete = $check.Complete; tail = $summary.TruncatedTail }"
    )
    out = run(arena, body, shell="powershell", module="execution_log.ps1", secret=str(arena["work"] / ".ssh" / "k"))
    assert out == {"total": 4, "bytes": 10, "stop": True, "complete": True, "tail": False}
    text = arena["log"].read_text(encoding="utf-8")
    assert ".ssh" not in text
    assert not arena["log"].read_bytes().startswith(b"\xef\xbb\xbf")
    assert [entry["status"] for entry in read_entries(arena["log"])] == ["ok", "refused", "unknown", "failed"]
