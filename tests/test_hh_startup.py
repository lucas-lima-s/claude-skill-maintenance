from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "hh_startup.ps1"
VERDICTS = {"keep", "candidate", "review", "unknown", "not covered"}
SCHEMA = {"check", "verdict", "subject", "detail", "evidence"}

pytestmark = [
    pytest.mark.skipif(shutil.which("pwsh") is None, reason="pwsh is not installed"),
    pytest.mark.skipif(sys.platform != "win32", reason="needs Windows"),
]

PRELUDE = r"""Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
. $env:HH_SCRIPT
$data = Get-Content -Raw -LiteralPath $env:HH_DATA -Encoding UTF8 | ConvertFrom-Json
$present = @($data.present)
$exists = { param($p) $present -contains $p }.GetNewClosure()
$config = (Get-StartupConfig -Path $data.config_path).Values
function Out-Json($Value) { ConvertTo-Json -InputObject $Value -Depth 8 -Compress }
"""


def run_ps(tmp_path: Path, body: str, data: dict | None = None) -> object:
    token = uuid.uuid4().hex
    data_file = tmp_path / f"data_{token}.json"
    payload = {"present": [], "config_path": ""}
    payload.update(data or {})
    data_file.write_text(json.dumps(payload), encoding="utf-8")
    runner = tmp_path / f"run_{token}.ps1"
    runner.write_text(PRELUDE + body, encoding="utf-8")
    env = {**os.environ, "HH_SCRIPT": str(SCRIPT), "HH_DATA": str(data_file)}
    result = subprocess.run(
        ["pwsh", "-NoProfile", "-NonInteractive", "-File", str(runner)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=False,
        cwd=str(ROOT),
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout.strip().splitlines()[-1])


FINDINGS_BODY = r"""
$all = @(Get-StartupFindings -Data @{
        RunEntries   = @($data.run)
        StartupFiles = @($data.files)
        StoreTasks   = $(if ($null -eq $data.tasks) { $null } else { @($data.tasks) })
        IfeoEntries  = @($data.ifeo)
        Errors       = @($data.errors)
    } -Config $config -Exists $exists)
Out-Json @($all)
"""


def findings(tmp_path: Path, **data) -> list[dict]:
    base = {"run": [], "files": [], "tasks": None, "ifeo": [], "errors": []}
    base.update(data)
    return run_ps(tmp_path, FINDINGS_BODY, base)


def by_check(items: list[dict], check: str, verdict: str | None = None) -> list[dict]:
    return [f for f in items if f["check"] == check and (verdict is None or f["verdict"] == verdict)]


def run_entry(name, command, byte=None, source="HKCU Run"):
    return {
        "Source": source,
        "Name": name,
        "Command": command,
        "ApprovedByte": byte,
        "KeyPath": f"HKCU\\...\\Run\\{name} = {command}",
    }


def ifeo_entry(exe, debugger):
    return {"Exe": exe, "Debugger": debugger, "KeyPath": f"HKLM\\...\\Image File Execution Options\\{exe}"}


def test_startup_approved_first_byte_maps_to_the_real_state(tmp_path):
    body = r"""
$cases = [ordered]@{
    absent = (Get-StartupApprovedState -FirstByte $null)
    b02    = (Get-StartupApprovedState -FirstByte 2)
    b03    = (Get-StartupApprovedState -FirstByte 3)
    b06    = (Get-StartupApprovedState -FirstByte 6)
    b07    = (Get-StartupApprovedState -FirstByte 7)
    other  = (Get-StartupApprovedState -FirstByte 9)
}
Out-Json $cases
"""
    out = run_ps(tmp_path, body)
    assert out == {
        "absent": "enabled",
        "b02": "enabled",
        "b03": "disabled",
        "b06": "enabled",
        "b07": "disabled",
        "other": "unknown",
    }


def test_the_command_target_is_extracted_with_or_without_quotes(tmp_path):
    body = r"""
$env:HH_TEST_ROOT = 'C:\HhRoot'
$cases = [ordered]@{
    quoted    = (Get-StartupCommandTarget -Command '"C:\Program Files\App One\app.exe" --minimized')
    unquoted  = (Get-StartupCommandTarget -Command 'C:\Program Files\App One\app.exe --autorun')
    bare      = (Get-StartupCommandTarget -Command 'C:\Tools\tool.exe')
    envvar    = (Get-StartupCommandTarget -Command '%HH_TEST_ROOT%\sub\app.exe /s')
    relative  = (Get-StartupCommandTarget -Command 'rundll32.exe shell32.dll,Control_RunDLL')
    openquote = (Get-StartupCommandTarget -Command '"C:\Broken\app.exe')
    empty     = (Get-StartupCommandTarget -Command '  ')
}
Out-Json $cases
"""
    out = run_ps(tmp_path, body)
    assert out["quoted"] == "C:\\Program Files\\App One\\app.exe"
    assert out["unquoted"] == "C:\\Program Files\\App One\\app.exe"
    assert out["bare"] == "C:\\Tools\\tool.exe"
    assert out["envvar"] == "C:\\HhRoot\\sub\\app.exe"
    assert out["relative"] == "rundll32.exe"
    assert out["openquote"] == "C:\\Broken\\app.exe"
    assert out["empty"] is None


def test_a_missing_run_executable_is_a_candidate_whatever_its_startup_state(tmp_path):
    items = findings(
        tmp_path,
        present=["C:\\Apps\\ok.exe", "C:\\Apps\\off.exe"],
        run=[
            run_entry("Ok", '"C:\\Apps\\ok.exe" /bg', 2),
            run_entry("Off", "C:\\Apps\\off.exe", 3),
            run_entry("Gone", '"C:\\Apps\\gone.exe" /bg', None),
            run_entry("GoneOff", "C:\\Apps\\gone off\\x.exe --a", 3),
        ],
    )
    candidates = by_check(items, "startup-run", "candidate")
    assert sorted(c["subject"] for c in candidates) == ["HKCU Run\\Gone", "HKCU Run\\GoneOff"]
    assert all("não existe" in c["detail"] for c in candidates)
    assert "(desabilitada)" in next(c for c in candidates if c["subject"].endswith("GoneOff"))["detail"]
    assert "(habilitada)" in next(c for c in candidates if c["subject"].endswith("\\Gone"))["detail"]
    assert not by_check(items, "startup-run", "unknown")


def test_the_run_inventory_counts_enabled_disabled_and_absent_as_enabled(tmp_path):
    items = findings(
        tmp_path,
        present=["C:\\Apps\\a.exe", "C:\\Apps\\b.exe", "C:\\Apps\\c.exe"],
        run=[
            run_entry("A", "C:\\Apps\\a.exe", 2),
            run_entry("B", "C:\\Apps\\b.exe", 3),
            run_entry("C", "C:\\Apps\\c.exe", None),
        ],
    )
    keep = by_check(items, "startup-run", "keep")
    assert len(keep) == 1
    assert keep[0]["subject"] == "HKCU Run"
    assert "3 entrada(s): 2 habilitada(s), 1 desabilitada(s)" in keep[0]["detail"]
    assert "B (desabilitada)" in keep[0]["detail"]
    assert "C (habilitada)" in keep[0]["detail"]
    assert not by_check(items, "startup-run", "candidate")


def test_an_unresolvable_run_command_is_unknown_and_never_a_candidate(tmp_path):
    items = findings(
        tmp_path,
        run=[run_entry("Env", "%HH_UNSET_VARIABLE_XYZ%\\app.exe", 2)],
    )
    assert [f["verdict"] for f in by_check(items, "startup-run") if f["subject"] != "HKCU Run"] == ["unknown"]
    assert not by_check(items, "startup-run", "candidate")


def test_a_relative_command_is_resolved_through_the_search_path(tmp_path):
    system32 = Path(os.environ.get("SystemRoot", "C:\\Windows")) / "System32"
    items = findings(
        tmp_path,
        present=[str(system32 / "rundll32.exe")],
        run=[
            run_entry("Rundll", "rundll32.exe shell32.dll,Entry", 2),
            run_entry("Nope", "hh-no-such-tool-xyz.exe /s", 2),
        ],
    )
    candidates = by_check(items, "startup-run", "candidate")
    assert [c["subject"] for c in candidates] == ["HKCU Run\\Nope"]


def test_an_ignored_entry_name_is_not_flagged_but_is_still_counted(tmp_path):
    config_file = tmp_path / "cfg.json"
    config_file.write_text(json.dumps({"startup_ignored_entries": ["Legacy*"]}), encoding="utf-8")
    items = findings(
        tmp_path,
        config_path=str(config_file),
        run=[run_entry("LegacyTool", "C:\\Gone\\x.exe", 2), run_entry("Other", "C:\\Gone\\y.exe", 2)],
    )
    assert [c["subject"] for c in by_check(items, "startup-run", "candidate")] == ["HKCU Run\\Other"]
    assert "2 entrada(s)" in by_check(items, "startup-run", "keep")[0]["detail"]


def test_each_run_source_gets_its_own_inventory(tmp_path):
    items = findings(
        tmp_path,
        present=["C:\\Apps\\a.exe", "C:\\Apps\\b.exe"],
        run=[
            run_entry("A", "C:\\Apps\\a.exe", 2, source="HKCU Run"),
            run_entry("B", "C:\\Apps\\b.exe", 3, source="HKLM Run (32 bits)"),
        ],
    )
    assert sorted(f["subject"] for f in by_check(items, "startup-run", "keep")) == ["HKCU Run", "HKLM Run (32 bits)"]


def test_a_debugger_whose_target_exists_is_a_review(tmp_path):
    debugger = '"C:\\Program Files\\Ccleaner\\CCleanerReactivator.exe" /x'
    items = findings(
        tmp_path,
        present=["C:\\Program Files\\Ccleaner\\CCleanerReactivator.exe"],
        ifeo=[ifeo_entry("brave.exe", debugger)],
    )
    ifeo = by_check(items, "startup-ifeo")
    assert [(f["subject"], f["verdict"]) for f in ifeo] == [("brave.exe", "review")]
    assert "CCleanerReactivator.exe" in ifeo[0]["detail"]
    assert "Debugger=" in ifeo[0]["evidence"]
    assert "1060" in ifeo[0]["detail"]


def test_the_same_redirection_seen_in_both_registry_views_is_one_finding(tmp_path):
    debugger = '"C:\\Tools\\SystemInformer.exe"'
    first = ifeo_entry("taskmgr.exe", debugger)
    second = ifeo_entry("TaskMgr.exe", debugger.upper())
    second["KeyPath"] = "HKLM\\...\\WOW6432Node\\...\\Image File Execution Options\\taskmgr.exe"
    items = findings(tmp_path, present=["C:\\Tools\\SystemInformer.exe"], ifeo=[first, second])
    ifeo = by_check(items, "startup-ifeo")
    assert len(ifeo) == 1
    assert ifeo[0]["verdict"] == "review"
    assert first["KeyPath"] in ifeo[0]["evidence"]
    assert "WOW6432Node" in ifeo[0]["evidence"]


def test_a_debugger_whose_target_is_missing_is_a_candidate(tmp_path):
    items = findings(
        tmp_path,
        ifeo=[
            ifeo_entry("Docker Desktop.exe", "CCleanerReactivator.exe"),
            ifeo_entry("brave.exe", "C:\\Gone\\dbg.exe"),
        ],
    )
    ifeo = by_check(items, "startup-ifeo")
    assert sorted((f["subject"], f["verdict"]) for f in ifeo) == [
        ("Docker Desktop.exe", "candidate"),
        ("brave.exe", "candidate"),
    ]
    assert all("provavelmente não abre" in f["detail"] for f in ifeo)


def test_known_debuggers_are_ignored(tmp_path):
    items = findings(
        tmp_path,
        present=["C:\\Windows\\System32\\ntsd.exe"],
        ifeo=[
            ifeo_entry("app.exe", "vsjitdebugger.exe -p %ld -e %ld"),
            ifeo_entry("other.exe", '"C:\\Windows\\System32\\VSJITDEBUGGER.EXE" -p %ld'),
            ifeo_entry("sys.exe", "C:\\Windows\\System32\\ntsd.exe -d"),
            ifeo_entry("odd.exe", ""),
        ],
    )
    assert by_check(items, "startup-ifeo") == []


def test_the_known_debugger_list_comes_from_the_configuration(tmp_path):
    config_file = tmp_path / "cfg.json"
    config_file.write_text(json.dumps({"startup_known_debuggers": ["procexp64.exe"]}), encoding="utf-8")
    items = findings(
        tmp_path,
        config_path=str(config_file),
        present=["C:\\Tools\\procexp64.exe", "C:\\Tools\\other.exe"],
        ifeo=[ifeo_entry("taskmgr.exe", '"C:\\Tools\\procexp64.exe" /e'), ifeo_entry("x.exe", "C:\\Tools\\other.exe")],
    )
    assert [(f["subject"], f["verdict"]) for f in by_check(items, "startup-ifeo")] == [("x.exe", "review")]


def test_an_unresolvable_debugger_target_is_unknown(tmp_path):
    items = findings(tmp_path, ifeo=[ifeo_entry("x.exe", "%HH_UNSET_VARIABLE_XYZ%\\dbg.exe")])
    assert [f["verdict"] for f in by_check(items, "startup-ifeo")] == ["unknown"]


def test_enabled_store_tasks_are_one_aggregated_keep_with_count_and_names(tmp_path):
    tasks = [
        {"Family": "MSTeams_8wekyb3d8bbwe", "TaskId": "TeamsTfwStartupTask", "State": 2},
        {"Family": "Microsoft.YourPhone_8wekyb3d8bbwe", "TaskId": "YourPhone.Start", "State": 2},
        {"Family": "Claude_pzs8sxrjxfjjc", "TaskId": "ClaudeStartup", "State": 1},
        {"Family": "Microsoft.M365Companions_8wekyb3d8bbwe", "TaskId": "CalendarStartupId", "State": 0},
    ]
    items = findings(tmp_path, tasks=tasks)
    store = by_check(items, "startup-store-tasks")
    assert len(store) == 1
    assert store[0]["verdict"] == "keep"
    assert "2 tarefa(s) de pacote da Store habilitada(s) em 2 pacote(s), 2 desabilitada(s)" in store[0]["detail"]
    assert "MSTeams_8wekyb3d8bbwe\\TeamsTfwStartupTask" in store[0]["detail"]
    assert "ClaudeStartup" not in store[0]["detail"]
    assert "CalendarStartupId" not in store[0]["detail"]


def test_a_startup_folder_shortcut_with_a_missing_target_is_a_candidate(tmp_path):
    files = [
        {
            "Scope": "Pasta Inicializar do usuário",
            "Name": "ok.lnk",
            "Path": "p1",
            "Target": "C:\\Apps\\ok.exe",
            "ApprovedByte": 2,
            "KeyPath": "p1",
        },
        {
            "Scope": "Pasta Inicializar do usuário",
            "Name": "gone.lnk",
            "Path": "p2",
            "Target": "C:\\Apps\\gone.exe",
            "ApprovedByte": 3,
            "KeyPath": "p2",
        },
        {
            "Scope": "Pasta Inicializar do usuário",
            "Name": "alias.lnk",
            "Path": "p3",
            "Target": None,
            "ApprovedByte": None,
            "KeyPath": "p3",
        },
    ]
    items = findings(tmp_path, present=["C:\\Apps\\ok.exe"], files=files)
    folder = by_check(items, "startup-folder")
    assert [f["subject"] for f in folder if f["verdict"] == "candidate"] == ["Pasta Inicializar do usuário\\gone.lnk"]
    assert [f["subject"] for f in folder if f["verdict"] == "unknown"] == ["Pasta Inicializar do usuário\\alias.lnk"]
    inventory = next(f for f in folder if f["verdict"] == "keep")
    assert "3 entrada(s): 2 habilitada(s), 1 desabilitada(s)" in inventory["detail"]


def test_a_collector_failure_becomes_an_unknown_finding(tmp_path):
    items = findings(tmp_path, errors=[{"Collector": "HKLM Run", "Message": "Acesso negado"}])
    problems = by_check(items, "startup-collector")
    assert [(f["verdict"], f["subject"], f["evidence"]) for f in problems] == [("unknown", "HKLM Run", "Acesso negado")]


def test_the_configuration_has_defaults_overrides_and_reports_a_broken_file(tmp_path):
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    partial = tmp_path / "partial.json"
    partial.write_text(json.dumps({"startup_ignored_entries": ["A*"]}), encoding="utf-8")
    body = r"""
$none = Get-StartupConfig -Path ''
$missing = Get-StartupConfig -Path 'C:\hh-no-such-config.json'
$broken = Get-StartupConfig -Path $data.broken
$partial = Get-StartupConfig -Path $data.partial
Out-Json ([ordered]@{
    none_debuggers = @($none.Values.startup_known_debuggers)
    none_problem   = $none.Problem
    missing_ignored = @($missing.Values.startup_ignored_entries)
    broken_problem = [bool]$broken.Problem
    broken_debuggers = @($broken.Values.startup_known_debuggers)
    partial_ignored = @($partial.Values.startup_ignored_entries)
    partial_debuggers = @($partial.Values.startup_known_debuggers)
})
"""
    out = run_ps(tmp_path, body, {"broken": str(broken), "partial": str(partial)})
    assert "vsjitdebugger.exe" in out["none_debuggers"]
    assert out["none_problem"] is None
    assert out["missing_ignored"] == []
    assert out["broken_problem"] is True
    assert "vsjitdebugger.exe" in out["broken_debuggers"]
    assert out["partial_ignored"] == ["A*"]
    assert "vsjitdebugger.exe" in out["partial_debuggers"]


def test_the_script_runs_for_real_and_prints_a_json_array_of_well_formed_findings():
    result = subprocess.run(
        [
            "pwsh",
            "-NoProfile",
            "-NonInteractive",
            "-File",
            str(SCRIPT),
            "-ConfigPath",
            str(ROOT / "config" / "maintenance.example.json"),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        cwd=str(ROOT),
        timeout=180,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    parsed = json.loads(result.stdout)
    assert isinstance(parsed, list) and parsed
    for finding in parsed:
        assert set(finding) == SCHEMA
        assert finding["verdict"] in VERDICTS


def test_the_script_never_writes_to_the_system():
    text = SCRIPT.read_text(encoding="utf-8")
    forbidden = [
        r"Remove-Item",
        r"Set-ItemProperty",
        r"New-ItemProperty",
        r"Remove-ItemProperty",
        r"Set-Content",
        r"\.SetValue\(",
        r"\.DeleteValue",
        r"\.DeleteSubKey",
        r"\.CreateSubKey",
        r"OpenSubKey\([^)]*\$true",
        r"\breg(\.exe)?\s+(add|delete|import)",
        r"Unregister-ScheduledTask",
        r"Disable-ScheduledTask",
    ]
    for pattern in forbidden:
        assert not re.search(pattern, text, re.IGNORECASE), pattern
