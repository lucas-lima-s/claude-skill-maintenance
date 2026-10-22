# ruff: noqa: E501
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "hh_profile.ps1"
VERDICTS = {"keep", "candidate", "review", "unknown", "not covered"}
KEYS = {"check", "verdict", "subject", "detail", "evidence"}
PWSH = shutil.which("pwsh")

pytestmark = pytest.mark.skipif(PWSH is None, reason="pwsh is not installed")
needs_windows = pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")


def run_script(tmp_path: Path, body: str) -> object:
    wrapper = tmp_path / "wrapper.ps1"
    wrapper.write_text(
        "$ErrorActionPreference = 'Stop'\n"
        "Set-StrictMode -Version Latest\n"
        "[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)\n"
        f". '{SCRIPT}'\n" + body + "\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        [PWSH, "-NoProfile", "-File", str(wrapper)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        cwd=str(ROOT),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


def one(tmp_path: Path, expression: str) -> object:
    return run_script(tmp_path, f"ConvertTo-Json -InputObject ({expression}) -Depth 4")


def measurement(seconds: float, timed_out: bool = False) -> str:
    flag = "$true" if timed_out else "$false"
    return f"[pscustomobject]@{{ Seconds = [double]{seconds}; TimedOut = {flag} }}"


def exit_times(with_profile: str, no_profile: str, warn: float = 5, timeout: int = 60) -> str:
    return (
        f"Test-ProfileExitTimes -WithProfile ({with_profile}) -NoProfile ({no_profile}) "
        f"-ProfilePath 'C:\\p\\profile.ps1' -WarnSeconds {warn} -TimeoutSeconds {timeout}"
    )


def assert_schema(finding: dict) -> None:
    assert set(finding) == KEYS
    assert finding["verdict"] in VERDICTS
    assert all(isinstance(finding[key], str) for key in KEYS)


def test_exit_time_below_the_limit_is_kept(tmp_path):
    finding = one(tmp_path, exit_times(measurement(1.3), measurement(0.2)))
    assert_schema(finding)
    assert finding["check"] == "profile-exit-time"
    assert finding["verdict"] == "keep"
    assert "profile.ps1" in finding["subject"]


def test_exit_time_above_the_limit_is_a_review_finding_with_both_times(tmp_path):
    finding = one(tmp_path, exit_times(measurement(32.4), measurement(0.4)))
    assert finding["verdict"] == "review"
    assert "32,4 s" in finding["detail"] or "32.4 s" in finding["detail"]
    assert "com_perfil=" in finding["evidence"]
    assert "sem_perfil=" in finding["evidence"]
    assert "-Bisect" in finding["detail"]


def test_exit_time_exactly_at_the_limit_is_a_review_finding(tmp_path):
    finding = one(tmp_path, exit_times(measurement(5.0), measurement(0.3), warn=5))
    assert finding["verdict"] == "review"


def test_exit_time_just_below_the_limit_is_kept(tmp_path):
    finding = one(tmp_path, exit_times(measurement(4.9), measurement(0.3), warn=5))
    assert finding["verdict"] == "keep"


def test_timeout_is_a_review_finding(tmp_path):
    finding = one(tmp_path, exit_times(measurement(60, timed_out=True), measurement(0.3), timeout=60))
    assert finding["verdict"] == "review"
    assert "60 s" in finding["detail"]
    assert "estourou" in finding["evidence"]


def test_slow_baseline_points_outside_the_profile(tmp_path):
    finding = one(tmp_path, exit_times(measurement(20), measurement(18)))
    assert finding["verdict"] == "review"
    assert "sem perfil também está lento" in finding["detail"]


def test_missing_measurement_is_unknown(tmp_path):
    finding = one(tmp_path, "Test-ProfileExitTimes -WithProfile $null -NoProfile $null -WarnSeconds 5")
    assert finding["verdict"] == "unknown"


def test_config_defaults_and_partial_override(tmp_path):
    config = tmp_path / "partial.json"
    config.write_text(json.dumps({"profile_exit_warn_seconds": 9, "other": 1}), encoding="utf-8")
    values = one(tmp_path, f"(Get-ProfileConfig -Path '{config}').Values")
    assert values["profile_exit_warn_seconds"] == 9
    assert values["profile_exit_timeout_seconds"] == 60
    assert values["profile_bisect_slow_seconds"] == 2


def test_missing_config_uses_the_defaults(tmp_path):
    values = one(tmp_path, f"(Get-ProfileConfig -Path '{tmp_path / 'absent.json'}').Values")
    assert values["profile_exit_warn_seconds"] == 5


def test_timed_process_measures_a_fast_fake_process_and_captures_its_output(tmp_path):
    result = one(
        tmp_path,
        f"Invoke-ProfileProcess -FilePath '{PWSH}' -ArgumentList '-NoLogo -NoProfile -Command Write-Output hello' "
        "-TimeoutSeconds 30",
    )
    assert result["TimedOut"] is False
    assert result["ExitCode"] == 0
    assert "hello" in result["Output"]
    assert 0 < result["Seconds"] < 30


def test_timed_process_measures_a_slow_fake_process(tmp_path):
    result = one(
        tmp_path,
        f"Invoke-ProfileProcess -FilePath '{PWSH}' -ArgumentList '-NoLogo -NoProfile -Command Start-Sleep -Seconds 2' "
        "-TimeoutSeconds 30",
    )
    assert result["TimedOut"] is False
    assert result["Seconds"] >= 1.9


def test_timed_process_kills_a_process_that_exceeds_the_timeout(tmp_path):
    started = time.monotonic()
    result = one(
        tmp_path,
        f"Invoke-ProfileProcess -FilePath '{PWSH}' -ArgumentList '-NoLogo -NoProfile -Command Start-Sleep -Seconds 120' "
        "-TimeoutSeconds 2",
    )
    assert result["TimedOut"] is True
    assert result["ExitCode"] is None
    assert time.monotonic() - started < 60


def test_timed_process_leaves_no_temporary_files_behind(tmp_path):
    temp = tmp_path / "tmp"
    temp.mkdir()
    previous = {key: os.environ.get(key) for key in ("TEMP", "TMP")}
    os.environ["TEMP"] = os.environ["TMP"] = str(temp)
    try:
        one(
            tmp_path,
            f"Invoke-ProfileProcess -FilePath '{PWSH}' -ArgumentList '-NoLogo -NoProfile -Command exit 0' "
            "-TimeoutSeconds 30",
        )
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    assert list(temp.glob("hh_profile_*")) == []


def test_fake_slow_process_feeds_the_threshold_decision(tmp_path):
    body = (
        f"$pwsh = '{PWSH}'\n"
        "$slow = Invoke-ProfileProcess -FilePath $pwsh -ArgumentList '-NoLogo -NoProfile -Command Start-Sleep -Seconds 2' "
        "-TimeoutSeconds 30\n"
        "$fast = Invoke-ProfileProcess -FilePath $pwsh -ArgumentList '-NoLogo -NoProfile -Command exit 0' "
        "-TimeoutSeconds 30\n"
        "$review = Test-ProfileExitTimes -WithProfile $slow -NoProfile $fast -WarnSeconds 1.5 -TimeoutSeconds 30\n"
        "$keep = Test-ProfileExitTimes -WithProfile $fast -NoProfile $fast -WarnSeconds 100 -TimeoutSeconds 30\n"
        "ConvertTo-Json -InputObject @($review, $keep) -Depth 4"
    )
    review, keep = run_script(tmp_path, body)
    assert review["verdict"] == "review"
    assert keep["verdict"] == "keep"


SAMPLE_PROFILE = [
    "# Import-Module Commented",
    "$env:X = 1",
    "oh-my-posh init pwsh --config theme.json | Invoke-Expression",
    "if ($true) {",
    "    Import-Module CompletionPredictor -ErrorAction SilentlyContinue",
    "}",
    "Import-Module PSFzf",
    "Invoke-Expression (& { (zoxide init powershell | Out-String) })",
    "Set-Alias ls 'C:\\x\\ls.exe'",
]


def test_init_lines_are_extracted_with_line_numbers_and_indentation(tmp_path):
    lines = ", ".join("'" + line.replace("'", "''") + "'" for line in SAMPLE_PROFILE)
    found = run_script(tmp_path, f"ConvertTo-Json -InputObject @(Get-ProfileInitLine -Lines @({lines})) -Depth 3")
    assert [(item["LineNumber"], item["Indented"]) for item in found] == [
        (3, False),
        (5, True),
        (7, False),
        (8, False),
    ]
    assert found[1]["Text"].startswith("Import-Module CompletionPredictor")


def results_expression(rows: list[tuple[int, str, float, bool, bool]]) -> str:
    items = ", ".join(
        f"[pscustomobject]@{{ LineNumber = {number}; Text = '{text}'; Seconds = [double]{seconds}; "
        f"TimedOut = {'$true' if timed_out else '$false'}; Indented = {'$true' if indented else '$false'} }}"
        for number, text, seconds, timed_out, indented in rows
    )
    return f"@({items})"


def bisect(results: str, baseline: str, slow: float = 2, timeout: int = 60) -> str:
    return (
        f"@(Test-ProfileBisectResult -Results {results} -Baseline ({baseline}) -SlowSeconds {slow} "
        f"-TimeoutSeconds {timeout})"
    )


def test_bisect_lists_the_culprit_first_and_skips_fast_lines(tmp_path):
    rows = [
        (3, "oh-my-posh init", 0.6, False, False),
        (5, "Import-Module CompletionPredictor", 31.0, False, True),
        (7, "Import-Module PSFzf", 4.5, False, False),
        (8, "zoxide", 0.4, False, False),
    ]
    findings = one(tmp_path, bisect(results_expression(rows), measurement(0.3)))
    assert [finding["subject"] for finding in findings] == ["linha 5", "linha 7"]
    for finding in findings:
        assert_schema(finding)
        assert finding["verdict"] == "review"
        assert finding["check"] == "profile-bisect"
    assert "CompletionPredictor" in findings[0]["detail"]
    assert "dentro de um bloco" in findings[0]["detail"]
    assert "dentro de um bloco" not in findings[1]["detail"]


def test_bisect_marks_a_timed_out_line_as_the_culprit(tmp_path):
    rows = [(3, "a", 9.0, False, False), (4, "b", 60.0, True, False)]
    findings = one(tmp_path, bisect(results_expression(rows), measurement(0.3), timeout=60))
    assert findings[0]["subject"] == "linha 4"
    assert "60 s" in findings[0]["detail"]


def test_bisect_with_no_slow_line_is_kept(tmp_path):
    rows = [(3, "a", 0.5, False, False), (4, "b", 1.0, False, False)]
    findings = one(tmp_path, bisect(results_expression(rows), measurement(0.3)))
    assert len(findings) == 1
    assert findings[0]["verdict"] == "keep"


def test_bisect_without_candidate_lines_is_kept(tmp_path):
    findings = one(tmp_path, bisect("@()", measurement(0.3)))
    assert len(findings) == 1
    assert findings[0]["verdict"] == "keep"


FAKE_PWSH = """@echo off
echo %* | findstr /C:"PROFILE.CurrentUserCurrentHost" >nul && (echo {profile}& exit /b 0)
echo %* | findstr /C:"-EncodedCommand" >nul && goto bisect
echo %* | findstr /C:"-NoProfile" >nul && exit /b 0
ping -n {pings} 127.0.0.1 >nul
exit /b 0
:bisect
ping -n {bisect_pings} 127.0.0.1 >nul
exit /b 0
"""


def make_fake_pwsh(tmp_path: Path, pings: int, bisect_pings: int = 1) -> tuple[Path, Path]:
    fake_dir = tmp_path / "fakebin"
    fake_dir.mkdir()
    profile = tmp_path / "profile.ps1"
    profile.write_text("\n".join(SAMPLE_PROFILE) + "\n", encoding="utf-8")
    (fake_dir / "pwsh.cmd").write_text(
        FAKE_PWSH.format(profile=profile, pings=pings, bisect_pings=bisect_pings), encoding="utf-8"
    )
    return fake_dir, profile


def run_main(tmp_path: Path, fake_dir: Path, config: dict, *extra: str) -> list[dict]:
    config_file = tmp_path / "config.json"
    config_file.write_text(json.dumps(config), encoding="utf-8")
    fake = str(fake_dir / "pwsh.cmd")
    result = subprocess.run(
        [PWSH, "-NoProfile", "-File", str(SCRIPT), "-ConfigPath", str(config_file), "-PwshPath", fake, *extra],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        cwd=str(ROOT),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    parsed = json.loads(result.stdout)
    assert isinstance(parsed, list)
    for finding in parsed:
        assert_schema(finding)
    return parsed


@needs_windows
def test_main_block_reviews_a_slow_fake_pwsh(tmp_path):
    fake_dir, profile = make_fake_pwsh(tmp_path, pings=4)
    findings = run_main(tmp_path, fake_dir, {"profile_exit_warn_seconds": 1, "profile_exit_timeout_seconds": 30})
    assert len(findings) == 1
    assert findings[0]["check"] == "profile-exit-time"
    assert findings[0]["verdict"] == "review"
    assert findings[0]["subject"] == str(profile)
    assert "com_perfil=" in findings[0]["evidence"]


@needs_windows
def test_main_block_keeps_a_fast_fake_pwsh(tmp_path):
    fake_dir, _ = make_fake_pwsh(tmp_path, pings=1)
    findings = run_main(tmp_path, fake_dir, {"profile_exit_warn_seconds": 30, "profile_exit_timeout_seconds": 30})
    assert [finding["verdict"] for finding in findings] == ["keep"]


@needs_windows
def test_main_block_reports_a_timeout_of_the_fake_pwsh(tmp_path):
    fake_dir, _ = make_fake_pwsh(tmp_path, pings=30)
    findings = run_main(tmp_path, fake_dir, {"profile_exit_warn_seconds": 5, "profile_exit_timeout_seconds": 2})
    assert findings[0]["verdict"] == "review"
    assert "estourou o limite de 2 s" in findings[0]["evidence"]


@needs_windows
def test_main_block_does_not_bisect_without_the_switch(tmp_path):
    fake_dir, _ = make_fake_pwsh(tmp_path, pings=4, bisect_pings=4)
    findings = run_main(tmp_path, fake_dir, {"profile_exit_warn_seconds": 1})
    assert {finding["check"] for finding in findings} == {"profile-exit-time"}


@needs_windows
def test_main_block_bisects_with_the_switch_and_lists_the_slow_lines(tmp_path):
    fake_dir, _ = make_fake_pwsh(tmp_path, pings=4, bisect_pings=4)
    config = {"profile_exit_warn_seconds": 1, "profile_bisect_slow_seconds": 1, "profile_bisect_parallel": 2}
    findings = run_main(tmp_path, fake_dir, config, "-Bisect")
    bisected = [finding for finding in findings if finding["check"] == "profile-bisect"]
    assert findings[0]["check"] == "profile-exit-time"
    assert {finding["subject"] for finding in bisected} == {"linha 3", "linha 5", "linha 7", "linha 8"}
    assert all(finding["verdict"] == "review" for finding in bisected)


@needs_windows
def test_main_block_bisect_keeps_when_no_line_is_slow(tmp_path):
    fake_dir, _ = make_fake_pwsh(tmp_path, pings=4, bisect_pings=1)
    config = {"profile_exit_warn_seconds": 1, "profile_bisect_slow_seconds": 30}
    findings = run_main(tmp_path, fake_dir, config, "-Bisect")
    bisected = [finding for finding in findings if finding["check"] == "profile-bisect"]
    assert [finding["verdict"] for finding in bisected] == ["keep"]


@needs_windows
def test_main_block_without_a_profile_file_is_kept(tmp_path):
    fake_dir, profile = make_fake_pwsh(tmp_path, pings=4)
    profile.unlink()
    findings = run_main(tmp_path, fake_dir, {"profile_exit_warn_seconds": 1})
    assert [finding["verdict"] for finding in findings] == ["keep"]
    assert "perfil ausente" in findings[0]["evidence"]


def test_main_block_reports_not_covered_when_the_pwsh_override_does_not_exist(tmp_path):
    config_file = tmp_path / "config.json"
    config_file.write_text("{}", encoding="utf-8")
    missing = str(tmp_path / "missing-pwsh.exe")
    result = subprocess.run(
        [PWSH, "-NoProfile", "-File", str(SCRIPT), "-ConfigPath", str(config_file), "-PwshPath", missing],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        cwd=str(ROOT),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    findings = json.loads(result.stdout)
    assert [finding["verdict"] for finding in findings] == ["not covered"]
