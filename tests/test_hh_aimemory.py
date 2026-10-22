from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "hh_aimemory.ps1"
VERDICTS = {"keep", "candidate", "review", "unknown", "not covered"}
KEYS = {"check", "verdict", "subject", "detail", "evidence"}

pytestmark = pytest.mark.skipif(shutil.which("pwsh") is None, reason="pwsh is not installed")
needs_windows = pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")


def run_script(tmp_path: Path, body: str) -> object:
    wrapper = tmp_path / "wrapper.ps1"
    wrapper.write_text(
        "$ErrorActionPreference = 'Stop'\n"
        "Set-StrictMode -Version Latest\n"
        "[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)\n"
        f". '{SCRIPT}'\n"
        "$utc = [System.DateTimeKind]::Utc\n"
        "$now = New-Object DateTime -ArgumentList 2026, 10, 22, 12, 0, 0, $utc\n" + body + "\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        ["pwsh", "-NoProfile", "-File", str(wrapper)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        cwd=str(ROOT),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


def one(tmp_path: Path, expression: str) -> dict:
    return run_script(tmp_path, f"ConvertTo-Json -InputObject ({expression}) -Depth 4")


def assert_schema(finding: dict) -> None:
    assert set(finding) == KEYS
    assert finding["verdict"] in VERDICTS
    assert all(isinstance(finding[key], str) for key in KEYS)


def test_large_wal_is_a_review_finding(tmp_path):
    finding = one(tmp_path, "Test-AiMemoryWal -WalBytes ([long]8GB) -DatabaseFound $true -WarnMb 512")
    assert_schema(finding)
    assert finding["check"] == "ai-memory-wal"
    assert finding["verdict"] == "review"
    assert "512 MB" in finding["detail"]
    assert "wal_checkpoint" in finding["detail"]
    assert "não executada" in finding["detail"]


def test_small_wal_is_kept(tmp_path):
    finding = one(tmp_path, "Test-AiMemoryWal -WalBytes ([long]11362992) -DatabaseFound $true -WarnMb 512")
    assert finding["verdict"] == "keep"


def test_wal_exactly_at_the_limit_is_kept(tmp_path):
    finding = one(tmp_path, "Test-AiMemoryWal -WalBytes ([long](512MB)) -DatabaseFound $true -WarnMb 512")
    assert finding["verdict"] == "keep"


def test_missing_wal_with_database_is_kept(tmp_path):
    finding = one(tmp_path, "Test-AiMemoryWal -WalBytes $null -DatabaseFound $true -WarnMb 512")
    assert finding["verdict"] == "keep"


def test_missing_wal_without_database_is_unknown(tmp_path):
    finding = one(tmp_path, "Test-AiMemoryWal -WalBytes $null -DatabaseFound $false -WarnMb 512")
    assert finding["verdict"] == "unknown"


def test_wal_threshold_follows_the_configured_limit(tmp_path):
    finding = one(tmp_path, "Test-AiMemoryWal -WalBytes ([long](3MB)) -DatabaseFound $true -WarnMb 2")
    assert finding["verdict"] == "review"


def test_no_listener_is_a_review_finding(tmp_path):
    finding = one(tmp_path, "Test-AiMemoryListener -Listeners @() -Port 49374")
    assert finding["verdict"] == "review"
    assert "49374" in finding["detail"]


def test_listener_present_is_kept(tmp_path):
    expression = (
        "Test-AiMemoryListener -Port 49374 -Listeners @([pscustomobject]@{ LocalAddress = '127.0.0.1'; "
        "LocalPort = 49374; OwningProcess = 4328; ProcessName = 'ai-memory' })"
    )
    finding = one(tmp_path, expression)
    assert finding["verdict"] == "keep"
    assert "4328" in finding["detail"]
    assert "ai-memory" in finding["detail"]


def test_netsh_output_is_parsed_including_the_administered_marker(tmp_path):
    text = (
        "'Protocol tcp Port Exclusion Ranges','','Start Port    End Port      ','----------    --------      ',"
        "'        80          80      ','     49374       49374     *','     50000       50059     *',"
        "'     51686       51785      ','','* - Administered port exclusions.'"
    )
    ranges = run_script(
        tmp_path,
        f"ConvertTo-Json -InputObject @(ConvertFrom-AiMemoryPortRange -Lines @({text})) -Depth 3",
    )
    assert [(item["Start"], item["End"], item["Administered"]) for item in ranges] == [
        (80, 80, False),
        (49374, 49374, True),
        (50000, 50059, True),
        (51686, 51785, False),
    ]


def test_port_in_a_multi_port_dynamic_range_is_a_review_with_the_netsh_suggestion(tmp_path):
    ranges = "@([pscustomobject]@{ Start = 49300; End = 49399; Administered = $false })"
    finding = one(tmp_path, f"Test-AiMemoryPortRange -Ranges {ranges} -Port 49374")
    assert finding["verdict"] == "review"
    assert "netsh int ipv4 add excludedportrange protocol=tcp startport=49374 numberofports=1" in finding["detail"]
    assert "não executada" in finding["detail"]
    assert "49300-49399" in finding["detail"]


def test_port_with_its_own_single_port_reservation_is_kept(tmp_path):
    ranges = (
        "@([pscustomobject]@{ Start = 80; End = 80; Administered = $false }, "
        "[pscustomobject]@{ Start = 49374; End = 49374; Administered = $true })"
    )
    finding = one(tmp_path, f"Test-AiMemoryPortRange -Ranges {ranges} -Port 49374")
    assert finding["verdict"] == "keep"
    assert "reserva própria" in finding["detail"]


def test_port_in_a_single_port_range_not_administered_by_us_is_a_review_finding(tmp_path):
    ranges = "@([pscustomobject]@{ Start = 49374; End = 49374; Administered = $false })"
    finding = one(tmp_path, f"Test-AiMemoryPortRange -Ranges {ranges} -Port 49374")
    assert finding["verdict"] == "review"
    assert "não administrada" in finding["detail"]
    assert "administrada=False" in finding["evidence"]


def test_port_outside_every_excluded_range_is_kept(tmp_path):
    ranges = "@([pscustomobject]@{ Start = 50000; End = 50059; Administered = $true })"
    finding = one(tmp_path, f"Test-AiMemoryPortRange -Ranges {ranges} -Port 49374")
    assert finding["verdict"] == "keep"


def test_port_range_suggestion_uses_the_configured_port(tmp_path):
    ranges = "@([pscustomobject]@{ Start = 50000; End = 50059; Administered = $false })"
    finding = one(tmp_path, f"Test-AiMemoryPortRange -Ranges {ranges} -Port 50010")
    assert finding["verdict"] == "review"
    assert "startport=50010" in finding["detail"]


def task_expression(found: str, state: str, result: int) -> str:
    task = (
        f"[pscustomobject]@{{ Found = {found}; State = '{state}'; LastResult = [long]{result}; "
        "LastRunTime = (New-Object DateTime -ArgumentList 2026, 10, 22, 11, 44, 58) }"
    )
    return f"Test-AiMemoryTask -Task ({task}) -Name 'ai-memory serve'"


def test_missing_task_is_a_review_finding(tmp_path):
    finding = one(tmp_path, "Test-AiMemoryTask -Task ([pscustomobject]@{ Found = $false }) -Name 'ai-memory serve'")
    assert finding["verdict"] == "review"
    assert "não existe" in finding["detail"]


def test_null_task_is_a_review_finding(tmp_path):
    finding = one(tmp_path, "Test-AiMemoryTask -Task $null -Name 'ai-memory serve'")
    assert finding["verdict"] == "review"


@pytest.mark.parametrize(("state", "result"), [("Running", 267009), ("Ready", 0), ("Ready", 267014)])
def test_healthy_task_results_are_kept(tmp_path, state, result):
    finding = one(tmp_path, task_expression("$true", state, result))
    assert finding["verdict"] == "keep"
    assert str(result) in finding["evidence"]


@pytest.mark.parametrize(("state", "result"), [("Ready", 267011), ("Ready", 2147942402), ("Ready", 1), ("Disabled", 0)])
def test_unhealthy_task_results_are_reviewed(tmp_path, state, result):
    finding = one(tmp_path, task_expression("$true", state, result))
    assert finding["verdict"] == "review"


def spool_expression(old: int, fresh: int, warn_files: int = 10, warn_hours: int = 24, found: str = "$true") -> str:
    return (
        "$files = @(); "
        f'for ($i = 0; $i -lt {old}; $i++) {{ $files += [pscustomobject]@{{ Name = "old$i.json"; Length = [long]100; '
        "LastWriteTimeUtc = $now.AddDays(-5) } }; "
        f'for ($i = 0; $i -lt {fresh}; $i++) {{ $files += [pscustomobject]@{{ Name = "new$i.json"; Length = [long]10; '
        "LastWriteTimeUtc = $now.AddMinutes(-3) } }; "
        f"Test-AiMemorySpool -Files $files -NowUtc $now -DirectoryFound {found} -WarnFiles {warn_files} "
        f"-WarnHours {warn_hours}"
    )


def test_many_old_spool_files_are_a_review_finding(tmp_path):
    finding = one(tmp_path, f"& {{ {spool_expression(old=25, fresh=2)} }}")
    assert finding["verdict"] == "review"
    assert "25 arquivos" in finding["detail"]
    assert "fora do ar" in finding["detail"]
    assert "antigos=25" in finding["evidence"]


def test_few_old_spool_files_are_kept(tmp_path):
    finding = one(tmp_path, f"& {{ {spool_expression(old=3, fresh=29)} }}")
    assert finding["verdict"] == "keep"
    assert "3 com mais de 24 h" in finding["detail"]


def test_fresh_spool_is_kept(tmp_path):
    finding = one(tmp_path, f"& {{ {spool_expression(old=0, fresh=40)} }}")
    assert finding["verdict"] == "keep"
    assert "antigos=0" in finding["evidence"]


def test_empty_spool_is_kept(tmp_path):
    finding = one(tmp_path, f"& {{ {spool_expression(old=0, fresh=0)} }}")
    assert finding["verdict"] == "keep"


def test_absent_spool_directory_is_kept(tmp_path):
    finding = one(tmp_path, "Test-AiMemorySpool -Files @() -DirectoryFound $false")
    assert finding["verdict"] == "keep"


def test_spool_threshold_follows_the_configured_values(tmp_path):
    finding = one(tmp_path, f"& {{ {spool_expression(old=2, fresh=0, warn_files=2, warn_hours=48)} }}")
    assert finding["verdict"] == "review"


def test_config_defaults_and_partial_override(tmp_path):
    config = tmp_path / "partial.json"
    config.write_text(
        json.dumps({"ai_memory_port": 50123, "ai_memory_wal_warn_mb": 7, "unrelated": 1}), encoding="utf-8"
    )
    values = one(tmp_path, f"(Get-AiMemoryConfig -Path '{config}').Values")
    assert values["ai_memory_port"] == 50123
    assert values["ai_memory_wal_warn_mb"] == 7
    assert values["ai_memory_task"] == "ai-memory serve"
    assert values["ai_memory_data_dir"].lower().endswith("ai-memory")
    assert "%" not in values["ai_memory_data_dir"]


def test_missing_config_file_uses_the_defaults(tmp_path):
    missing = tmp_path / "absent.json"
    values = one(tmp_path, f"(Get-AiMemoryConfig -Path '{missing}').Values")
    assert values["ai_memory_port"] == 49374
    assert values["ai_memory_wal_warn_mb"] == 512


def test_broken_config_reports_the_problem_and_keeps_the_defaults(tmp_path):
    config = tmp_path / "broken.json"
    config.write_text("{not json", encoding="utf-8")
    loaded = one(tmp_path, f"Get-AiMemoryConfig -Path '{config}'")
    assert loaded["Problem"]
    assert loaded["Values"]["ai_memory_port"] == 49374


def test_find_database_prefers_the_db_subfolder_and_reads_the_wal_size(tmp_path):
    data = tmp_path / "data"
    (data / "db").mkdir(parents=True)
    (data / "db" / "memory.sqlite").write_bytes(b"x")
    (data / "db" / "memory.sqlite-wal").write_bytes(b"y" * 1234)
    found = one(tmp_path, f"Find-AiMemoryDatabase -DataDir '{data}'")
    assert found["DatabaseFound"] is True
    assert found["WalBytes"] == 1234


def test_find_database_reports_absence(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    found = one(tmp_path, f"Find-AiMemoryDatabase -DataDir '{data}'")
    assert found["DatabaseFound"] is False
    assert found["WalBytes"] is None


def run_main(config: Path) -> list[dict]:
    result = subprocess.run(
        ["pwsh", "-NoProfile", "-File", str(SCRIPT), "-ConfigPath", str(config)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        cwd=str(ROOT),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    parsed = json.loads(result.stdout)
    assert isinstance(parsed, list)
    return parsed


def test_absent_data_directory_is_reported_as_not_installed(tmp_path):
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"ai_memory_data_dir": str(tmp_path / "no-such-dir")}), encoding="utf-8")
    findings = run_main(config)
    assert len(findings) == 1
    assert_schema(findings[0])
    assert findings[0]["verdict"] == "not covered"
    assert "ai-memory não instalado" in findings[0]["detail"]


@needs_windows
def test_main_block_emits_one_schema_valid_finding_per_check_on_a_synthetic_data_dir(tmp_path):
    data = tmp_path / "data"
    (data / "db").mkdir(parents=True)
    (data / "db" / "memory.sqlite").write_bytes(b"x")
    (data / "db" / "memory.sqlite-wal").write_bytes(b"w" * (3 * 1024 * 1024))
    spool = data / "hook-spool"
    spool.mkdir()
    (spool / ".drain.lock").write_bytes(b"")
    (spool / "event.json").write_bytes(b"{}")
    config = tmp_path / "config.json"
    config.write_text(
        json.dumps(
            {
                "ai_memory_data_dir": str(data),
                "ai_memory_port": 1,
                "ai_memory_wal_warn_mb": 1,
                "ai_memory_task": "no-such-task-for-the-maintenance-test",
            }
        ),
        encoding="utf-8",
    )
    findings = run_main(config)
    for finding in findings:
        assert_schema(finding)
    by_check = {finding["check"]: finding for finding in findings}
    assert set(by_check) == {
        "ai-memory-wal",
        "ai-memory-listener",
        "ai-memory-port-range",
        "ai-memory-task",
        "ai-memory-spool",
    }
    assert by_check["ai-memory-wal"]["verdict"] == "review"
    assert by_check["ai-memory-listener"]["verdict"] == "review"
    assert by_check["ai-memory-task"]["verdict"] == "review"
    assert by_check["ai-memory-spool"]["verdict"] == "keep"
    assert "arquivos=1 " in by_check["ai-memory-spool"]["evidence"]
