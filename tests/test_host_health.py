# ruff: noqa: E501
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "host_health.ps1"
PWSH = shutil.which("pwsh")

pytestmark = pytest.mark.skipif(PWSH is None, reason="pwsh is required")


def run_ps(body: str) -> subprocess.CompletedProcess:
    command = f". '{SCRIPT}'\n{body}"
    return subprocess.run(
        [PWSH, "-NoProfile", "-NonInteractive", "-Command", command],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_dot_sourcing_runs_nothing():
    result = run_ps("'loaded'")
    assert result.returncode == 0
    assert result.stdout.strip() == "loaded"


def test_missing_check_script_becomes_unknown(tmp_path):
    body = f"$f = @(Get-HostHealthFindings -ScriptsRoot '{tmp_path}' -ConfigPath '' -HostPath '{PWSH}' -Bisect $false); ConvertTo-Json -InputObject $f -Depth 4"
    result = run_ps(body)
    assert result.returncode == 0, result.stderr
    findings = json.loads(result.stdout)
    assert len(findings) == 9
    assert {f["verdict"] for f in findings} == {"unknown"}


def test_failing_and_valid_checks_are_merged_and_ranked(tmp_path):
    for name in (
        "hh_tasks.ps1",
        "hh_aimemory.ps1",
        "hh_profile.ps1",
        "hh_startup.ps1",
        "hh_storebg.ps1",
        "hh_onedrive.ps1",
        "hh_driveletters.ps1",
        "hh_tempgrowth.ps1",
        "hh_extracaches.ps1",
    ):
        (tmp_path / name).write_text(
            'ConvertTo-Json -InputObject @([pscustomobject]@{check="x";verdict="keep";subject="s";detail="d";evidence="e"}) -Depth 3\n',
            encoding="utf-8",
        )
    (tmp_path / "hh_tasks.ps1").write_text("exit 3\n", encoding="utf-8")
    (tmp_path / "hh_aimemory.ps1").write_text(
        'ConvertTo-Json -InputObject @([pscustomobject]@{check="a";verdict="candidate";subject="s";detail="d";evidence="e"}) -Depth 3\n',
        encoding="utf-8",
    )
    body = f"$f = @(Get-HostHealthFindings -ScriptsRoot '{tmp_path}' -ConfigPath '' -HostPath '{PWSH}' -Bisect $false); ConvertTo-Json -InputObject $f -Depth 4"
    result = run_ps(body)
    assert result.returncode == 0, result.stderr
    findings = json.loads(result.stdout)
    verdicts = [f["verdict"] for f in findings]
    assert verdicts[0] == "candidate"
    assert "unknown" in verdicts
    assert verdicts == sorted(verdicts, key=["candidate", "review", "unknown", "not covered", "keep"].index)
