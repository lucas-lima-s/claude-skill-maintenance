from __future__ import annotations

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
SCRIPT = SCRIPTS / "hh_tasks.ps1"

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

VERDICTS = {"keep", "candidate", "review", "unknown", "not covered"}
FINDING_KEYS = {"check", "verdict", "subject", "detail", "evidence"}

PRELUDE = r"""$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$data = Get-Content -Raw -LiteralPath $env:HH_DATA -Encoding UTF8 | ConvertFrom-Json
. (Join-Path $env:HH_SCRIPTS 'hh_tasks.ps1')
$now = [datetime]'2026-10-22T12:00:00'
$exists = { param($path) @($data.existing) -contains $path }
function Emit($value) {
    $items = @($value | Where-Object { $null -ne $_ })
    if ($items.Count -eq 0) { '[]' } else { ConvertTo-Json -InputObject $items -Depth 6 -Compress }
}
"""

PWSH_EXE = "C:\\Tools\\WindowsApps\\pwsh.exe"
PURGE_SCRIPT = "D:\\scratch\\keep\\tools\\scratch_purge.ps1"
CONHOST = "C:\\Windows\\System32\\conhost.exe"
PURGE_ARGUMENTS = f'--headless "{PWSH_EXE}" -NoProfile -NonInteractive -File "{PURGE_SCRIPT}" -Apply'
HEALTHY_EXISTING = [CONHOST, PWSH_EXE, PURGE_SCRIPT]

SID_BASE = "S-1-5-21-3043839541-2845231698-3519891272"


def run_ps(shell: str, workdir: Path, body: str, data: dict | None = None):
    workdir.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex
    data_file = workdir / f"data_{token}.json"
    data_file.write_text(json.dumps(data or {}), encoding="utf-8")
    script = workdir / f"run_{token}.ps1"
    script.write_text(PRELUDE + body, encoding="utf-8")
    env = {**os.environ, "HH_DATA": str(data_file), "HH_SCRIPTS": str(SCRIPTS)}
    result = subprocess.run(
        [shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script)],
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


def task(**overrides) -> dict:
    base = {
        "Path": "\\",
        "Name": "scratch-purge",
        "Enabled": True,
        "LastTaskResult": 0,
        "LastRunTime": "2026-10-22T10:00:00",
        "Actions": [{"Execute": CONHOST, "Arguments": PURGE_ARGUMENTS, "IsCom": False}],
    }
    base.update(overrides)
    return base


def temp_values(temp: str | None, tmp: str | None) -> dict:
    values = {}
    for name, value in (("TEMP", temp), ("TMP", tmp)):
        if value is not None:
            values[name] = {"Raw": value, "Expanded": value}
    return values


def temp_check(shell, tmp_path, values, scratch_root="D:\\scratch"):
    body = "Emit (Test-HhTempEnvironment -Values $data.values -ScratchRoot $data.root)"
    return run_ps(shell, tmp_path, body, {"values": values, "root": scratch_root})


def scratch_check(shell, tmp_path, scratch_task, existing=None, elevated=True, recent_days=2):
    body = (
        "Emit (Test-HhScratchTask -Task $data.task -TaskName 'scratch-purge' -Now $now "
        "-RecentDays $data.days -Elevated $data.elevated -Exists $exists)"
    )
    data = {
        "task": scratch_task,
        "existing": HEALTHY_EXISTING if existing is None else existing,
        "elevated": elevated,
        "days": recent_days,
    }
    return run_ps(shell, tmp_path, body, data)


def health_check(shell, tmp_path, tasks, known_sids, existing=None, elevated=True):
    body = (
        "Emit (Test-HhTaskHealth -Tasks @($data.tasks) -KnownSids @($data.sids) "
        "-Elevated $data.elevated -Now $now -Exists $exists)"
    )
    data = {
        "tasks": tasks,
        "sids": known_sids,
        "existing": HEALTHY_EXISTING if existing is None else existing,
        "elevated": elevated,
    }
    return run_ps(shell, tmp_path, body, data)


pytestmark = pytest.mark.skipif(not (HAS_PWSH and WINDOWS), reason="needs pwsh on Windows")


@pytest.mark.parametrize("shell", SHELLS)
def test_dot_sourcing_defines_the_functions_without_running_the_main_block(shell, tmp_path):
    body = "if (-not (Get-Command Invoke-HhTasksMain -ErrorAction SilentlyContinue)) { exit 3 }\n'sentinel'\n"
    workdir = tmp_path
    workdir.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex
    data_file = workdir / f"data_{token}.json"
    data_file.write_text("{}", encoding="utf-8")
    script = workdir / f"run_{token}.ps1"
    script.write_text(PRELUDE + body, encoding="utf-8")
    env = {**os.environ, "HH_DATA": str(data_file), "HH_SCRIPTS": str(SCRIPTS)}
    result = subprocess.run(
        [shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=False,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == "sentinel"


@pytest.mark.parametrize("shell", SHELLS)
def test_config_defaults_and_partial_overrides(shell, tmp_path):
    partial = tmp_path / "partial.json"
    partial.write_text(json.dumps({"scratch_root": "E:\\other", "unrelated": 1}), encoding="utf-8")
    body = (
        "$a = Get-HhTaskConfig -Path $null\n"
        f"$b = Get-HhTaskConfig -Path '{partial}'\n"
        "$c = Get-HhTaskConfig -Path 'Z:\\does\\not\\exist.json'\n"
        "Emit ([pscustomobject]@{ a = $a; b = $b; c = $c })"
    )
    result = run_ps(shell, tmp_path, body)[0]
    for key in ("a", "c"):
        assert result[key] == {
            "scratch_root": "D:\\scratch",
            "scratch_purge_task": "scratch-purge",
            "task_recent_run_days": 2,
        }
    assert result["b"]["scratch_root"] == "E:\\other"
    assert result["b"]["scratch_purge_task"] == "scratch-purge"
    assert result["b"]["task_recent_run_days"] == 2


@pytest.mark.parametrize("shell", SHELLS)
def test_temp_pointing_at_the_scratch_tmp_is_clean(shell, tmp_path):
    assert temp_check(shell, tmp_path, temp_values("D:\\scratch\\tmp", "D:\\scratch\\tmp")) == []


@pytest.mark.parametrize("shell", SHELLS)
def test_temp_comparison_ignores_case_and_trailing_separators(shell, tmp_path):
    assert temp_check(shell, tmp_path, temp_values("d:\\SCRATCH\\Tmp\\", "D:/scratch/tmp")) == []


@pytest.mark.parametrize("shell", SHELLS)
def test_temp_defined_through_a_variable_is_judged_by_its_expansion(shell, tmp_path):
    values = {name: {"Raw": "%HH_SCRATCH%\\tmp", "Expanded": "D:\\scratch\\tmp"} for name in ("TEMP", "TMP")}
    assert temp_check(shell, tmp_path, values) == []


@pytest.mark.parametrize("shell", SHELLS)
def test_temp_outside_the_scratch_is_a_review_finding_for_that_variable_only(shell, tmp_path):
    wrong = "C:\\Elsewhere\\Temp"
    findings = temp_check(shell, tmp_path, temp_values(wrong, "D:\\scratch\\tmp"))
    assert len(findings) == 1
    finding = findings[0]
    assert set(finding) == FINDING_KEYS
    assert finding["verdict"] == "review"
    assert finding["subject"].endswith("\\TEMP")
    assert wrong in finding["detail"] and "D:\\scratch\\tmp" in finding["detail"]
    assert wrong in finding["evidence"]


@pytest.mark.parametrize("shell", SHELLS)
def test_both_temp_variables_wrong_give_two_findings(shell, tmp_path):
    findings = temp_check(shell, tmp_path, temp_values("C:\\Windows\\Temp", "C:\\Windows\\Temp"))
    assert sorted(item["subject"] for item in findings) == ["HKCU\\Environment\\TEMP", "HKCU\\Environment\\TMP"]


@pytest.mark.parametrize("shell", SHELLS)
def test_a_missing_temp_value_is_a_review_finding(shell, tmp_path):
    findings = temp_check(shell, tmp_path, temp_values("D:\\scratch\\tmp", None))
    assert len(findings) == 1
    assert findings[0]["subject"].endswith("\\TMP")
    assert findings[0]["verdict"] == "review"
    assert "não está definido" in findings[0]["detail"]


@pytest.mark.parametrize("shell", SHELLS)
def test_temp_without_a_configured_scratch_root_is_not_covered(shell, tmp_path):
    findings = temp_check(shell, tmp_path, temp_values("D:\\scratch\\tmp", "D:\\scratch\\tmp"), scratch_root="")
    assert [item["verdict"] for item in findings] == ["not covered"]


@pytest.mark.parametrize("shell", SHELLS)
def test_a_healthy_scratch_task_has_no_findings(shell, tmp_path):
    assert scratch_check(shell, tmp_path, task()) == []


@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize("running_code", [267009, 267011, 267045])
def test_still_running_or_queued_codes_are_not_failures(shell, tmp_path, running_code):
    assert scratch_check(shell, tmp_path, task(LastTaskResult=running_code)) == []


@pytest.mark.parametrize("shell", SHELLS)
def test_a_missing_interpreter_in_the_action_is_reported_with_its_path(shell, tmp_path):
    existing = [CONHOST, PURGE_SCRIPT]
    findings = scratch_check(shell, tmp_path, task(), existing=existing)
    assert len(findings) == 1
    assert findings[0]["verdict"] == "review"
    assert PWSH_EXE in findings[0]["detail"]
    assert findings[0]["evidence"] == "missing=" + PWSH_EXE


@pytest.mark.parametrize("shell", SHELLS)
def test_a_missing_purge_script_is_reported(shell, tmp_path):
    findings = scratch_check(shell, tmp_path, task(), existing=[CONHOST, PWSH_EXE])
    assert [item["evidence"] for item in findings] == ["missing=" + PURGE_SCRIPT]


@pytest.mark.parametrize("shell", SHELLS)
def test_a_missing_host_executable_is_reported(shell, tmp_path):
    findings = scratch_check(shell, tmp_path, task(), existing=[PWSH_EXE, PURGE_SCRIPT])
    assert [item["evidence"] for item in findings] == ["missing=" + CONHOST]


@pytest.mark.parametrize("shell", SHELLS)
def test_operator_refused_result_is_a_finding(shell, tmp_path):
    findings = scratch_check(shell, tmp_path, task(LastTaskResult=2147946720))
    assert len(findings) == 1
    assert findings[0]["verdict"] == "review"
    assert "0x800710E0" in findings[0]["detail"]
    assert "0x800710E0" in findings[0]["evidence"]


@pytest.mark.parametrize("shell", SHELLS)
def test_a_signed_negative_result_is_formatted_as_the_unsigned_code(shell, tmp_path):
    findings = scratch_check(shell, tmp_path, task(LastTaskResult=-2147024894))
    assert len(findings) == 1
    assert "0x80070002" in findings[0]["detail"]


@pytest.mark.parametrize("shell", SHELLS)
def test_a_disabled_scratch_task_is_reported(shell, tmp_path):
    findings = scratch_check(shell, tmp_path, task(Enabled=False))
    assert len(findings) == 1
    assert "desabilitada" in findings[0]["detail"]


@pytest.mark.parametrize("shell", SHELLS)
def test_a_stale_last_run_is_reported_and_the_window_is_configurable(shell, tmp_path):
    stale = task(LastRunTime="2026-10-18T10:00:00")
    findings = scratch_check(shell, tmp_path, stale)
    assert len(findings) == 1
    assert "mais de 2 dias" in findings[0]["detail"]
    assert scratch_check(shell, tmp_path, stale, recent_days=7) == []


@pytest.mark.parametrize("shell", SHELLS)
def test_a_task_that_never_ran_is_reported(shell, tmp_path):
    findings = scratch_check(shell, tmp_path, task(LastRunTime="1999-11-30T00:00:00", LastTaskResult=267011))
    assert len(findings) == 1
    assert "nunca executou" in findings[0]["detail"]


@pytest.mark.parametrize("shell", SHELLS)
def test_a_missing_scratch_task_is_review_when_elevated_and_unknown_otherwise(shell, tmp_path):
    elevated = scratch_check(shell, tmp_path, None, elevated=True)
    assert [item["verdict"] for item in elevated] == ["review"]
    limited = scratch_check(shell, tmp_path, None, elevated=False)
    assert [item["verdict"] for item in limited] == ["unknown"]


@pytest.mark.parametrize("shell", SHELLS)
def test_a_healthy_task_list_has_no_findings(shell, tmp_path):
    tasks = [
        task(),
        task(Name="Other", Path="\\Vendor\\", Actions=[{"Execute": "cmd.exe", "Arguments": "/c exit", "IsCom": False}]),
    ]
    known = [SID_BASE + "-1001"]
    assert health_check(shell, tmp_path, tasks, known, existing=[*HEALTHY_EXISTING, "cmd.exe"]) == []


@pytest.mark.parametrize("shell", SHELLS)
def test_without_elevation_the_scan_is_not_covered_and_never_claims_everything_is_fine(shell, tmp_path):
    broken = [
        task(LastTaskResult=2147946720),
        task(Name="Gone", Actions=[{"Execute": "D:\\gone.exe", "Arguments": "", "IsCom": False}]),
    ]
    findings = health_check(shell, tmp_path, broken, [SID_BASE + "-1001"], elevated=False)
    assert len(findings) == 1
    assert findings[0]["verdict"] == "not covered"
    assert "elevação" in findings[0]["detail"]
    assert set(findings[0]) == FINDING_KEYS


@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize("code", [2147946720, 2147942402, 1, 2147500037])
def test_enabled_task_with_a_failing_result_is_a_review_finding(shell, tmp_path, code):
    findings = health_check(shell, tmp_path, [task(Name="Failing", LastTaskResult=code)], [SID_BASE + "-1001"])
    assert len(findings) == 1
    assert findings[0]["verdict"] == "review"
    assert findings[0]["check"].endswith("last-result")
    assert findings[0]["subject"] == "\\Failing"
    assert f"0x{code:08X}" in findings[0]["detail"]


@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize("code", [267009, 267011, 267045])
def test_running_never_run_and_queued_codes_are_ignored(shell, tmp_path, code):
    assert health_check(shell, tmp_path, [task(LastTaskResult=code)], [SID_BASE + "-1001"]) == []


@pytest.mark.parametrize("shell", SHELLS)
def test_a_disabled_task_is_not_reported_for_a_failure_or_a_missing_executable(shell, tmp_path):
    broken = task(
        Enabled=False,
        LastTaskResult=2147946720,
        Actions=[{"Execute": "D:\\gone.exe", "Arguments": "", "IsCom": False}],
    )
    assert health_check(shell, tmp_path, [broken], [SID_BASE + "-1001"]) == []


@pytest.mark.parametrize("shell", SHELLS)
def test_enabled_task_with_a_missing_executable_is_a_candidate(shell, tmp_path):
    gone = task(
        Name="Gone",
        Path="\\ASUS\\",
        Actions=[{"Execute": "C:\\Program Files\\Gone\\gone.exe", "Arguments": "", "IsCom": False}],
    )
    findings = health_check(shell, tmp_path, [gone], [SID_BASE + "-1001"])
    assert len(findings) == 1
    assert findings[0]["verdict"] == "candidate"
    assert findings[0]["subject"] == "\\ASUS\\Gone"
    assert findings[0]["evidence"] == "missing=C:\\Program Files\\Gone\\gone.exe"


@pytest.mark.parametrize("shell", SHELLS)
def test_missing_argument_target_is_found_but_bare_and_unrooted_arguments_are_not_checked(shell, tmp_path):
    arguments = '-File "D:\\tools\\gone.ps1" -Mode fast other.exe'
    action = {"Execute": "cmd.exe", "Arguments": arguments, "IsCom": False}
    findings = health_check(shell, tmp_path, [task(Actions=[action])], [SID_BASE + "-1001"], existing=["cmd.exe"])
    assert [item["evidence"] for item in findings] == ["missing=D:\\tools\\gone.ps1"]


@pytest.mark.parametrize("shell", SHELLS)
def test_environment_variables_are_expanded_and_unresolvable_ones_are_skipped(shell, tmp_path):
    system_root = os.environ.get("SystemRoot", "C:\\Windows")
    expanded = system_root + "\\System32\\tool.exe"
    actions = [
        {"Execute": "%SystemRoot%\\System32\\tool.exe", "Arguments": "", "IsCom": False},
        {"Execute": "%HH_UNDEFINED_VARIABLE_XYZ%\\ghost.exe", "Arguments": "", "IsCom": False},
    ]
    assert health_check(shell, tmp_path, [task(Actions=actions)], [SID_BASE + "-1001"], existing=[expanded]) == []
    findings = health_check(shell, tmp_path, [task(Actions=actions)], [SID_BASE + "-1001"], existing=[])
    assert [item["evidence"] for item in findings] == ["missing=" + expanded]


@pytest.mark.parametrize("shell", SHELLS)
def test_com_handler_actions_are_ignored(shell, tmp_path):
    com = task(Actions=[{"Execute": "", "Arguments": "", "IsCom": True}])
    assert health_check(shell, tmp_path, [com], [SID_BASE + "-1001"]) == []


@pytest.mark.parametrize("shell", SHELLS)
def test_a_sid_without_a_local_account_is_an_orphan(shell, tmp_path):
    ghost = task(Name="CCleaner 7 - S-1-5-21-1-2-3-1019", Path="\\Piriform\\")
    findings = health_check(shell, tmp_path, [ghost], [SID_BASE + "-1001", SID_BASE + "-500"])
    assert len(findings) == 1
    assert findings[0]["verdict"] == "review"
    assert findings[0]["check"].endswith("orphan-sid")
    assert "S-1-5-21-1-2-3-1019" in findings[0]["detail"]
    assert findings[0]["subject"] == "\\Piriform\\CCleaner 7 - S-1-5-21-1-2-3-1019"


@pytest.mark.parametrize("shell", SHELLS)
def test_a_sid_of_an_existing_local_account_or_the_current_user_is_not_an_orphan(shell, tmp_path):
    local = task(Name="CCleaner 7 - " + SID_BASE + "-1019", Path="\\Piriform\\")
    current = task(Name="OneDrive Reporting Task-" + SID_BASE + "-1001")
    nested = task(Name="Creative", Path="\\SoftLanding\\" + SID_BASE + "-1001\\")
    known = [SID_BASE + "-1019", SID_BASE + "-1001"]
    assert health_check(shell, tmp_path, [local, current, nested], known) == []


@pytest.mark.parametrize("shell", SHELLS)
def test_orphan_sid_comparison_uses_the_whole_sid_not_only_the_rid(shell, tmp_path):
    foreign = task(Name="Updater-S-1-5-21-9-9-9-1001")
    findings = health_check(shell, tmp_path, [foreign], [SID_BASE + "-1001"])
    assert len(findings) == 1
    assert findings[0]["check"].endswith("orphan-sid")


@pytest.mark.parametrize("shell", SHELLS)
def test_orphan_sid_inside_a_disabled_task_is_still_reported(shell, tmp_path):
    ghost = task(Name="Old-" + SID_BASE + "-1500", Enabled=False)
    findings = health_check(shell, tmp_path, [ghost], [SID_BASE + "-1001"])
    assert len(findings) == 1


@pytest.mark.parametrize("shell", SHELLS)
def test_unavailable_account_list_is_unknown_and_other_checks_still_run(shell, tmp_path):
    ghost = task(Name="Old-" + SID_BASE + "-1500", LastTaskResult=2147946720)
    findings = health_check(shell, tmp_path, [ghost], [])
    verdict_by_check = {item["check"].rsplit(".", 1)[-1]: item["verdict"] for item in findings}
    assert verdict_by_check == {"orphan-sid": "unknown", "last-result": "review"}


@pytest.mark.parametrize("shell", SHELLS)
def test_scheduled_task_conversion_marks_com_handlers_and_unsigned_results(shell, tmp_path):
    body = (
        "$exec = [pscustomobject]@{ Execute = 'C:\\x.exe'; Arguments = '-a' }\n"
        "$com = [pscustomobject]@{ ClassId = '{00000000-0000-0000-0000-000000000001}' }\n"
        "$cim = [pscustomobject]@{ TaskPath = '\\V\\'; TaskName = 'T'; Actions = @($exec, $com); "
        "Settings = [pscustomobject]@{ Enabled = $false } }\n"
        "$info = [pscustomobject]@{ LastTaskResult = -2147024894; LastRunTime = [datetime]'2026-10-22T01:02:03' }\n"
        "Emit (Convert-HhScheduledTask -Task $cim -Info $info)"
    )
    record = run_ps(shell, tmp_path, body)[0]
    assert record["Path"] == "\\V\\" and record["Name"] == "T"
    assert record["Enabled"] is False
    assert record["LastTaskResult"] == 2147942402
    assert [action["IsCom"] for action in record["Actions"]] == [False, True]
    assert record["Actions"][0]["Execute"] == "C:\\x.exe"


@pytest.mark.skipif(not (HAS_PWSH and WINDOWS), reason="needs pwsh on Windows")
def test_the_main_block_prints_a_json_array_of_well_formed_findings(tmp_path):
    config = tmp_path / "maintenance.json"
    config.write_text(
        json.dumps({"scratch_root": str(tmp_path / "no-scratch"), "scratch_purge_task": "hh-test-no-such-task"}),
        encoding="utf-8",
    )
    result = subprocess.run(
        ["pwsh", "-NoProfile", "-NonInteractive", "-File", str(SCRIPT), "-ConfigPath", str(config)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=600,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    findings = json.loads(result.stdout)
    assert isinstance(findings, list)
    for finding in findings:
        assert set(finding) == FINDING_KEYS
        assert finding["verdict"] in VERDICTS
    subjects = [item["subject"] for item in findings if item["check"] == "task-health.scratch-purge"]
    assert "hh-test-no-such-task" in subjects
