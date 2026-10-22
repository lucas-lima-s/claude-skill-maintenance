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
SCRIPT = ROOT / "scripts" / "hh_storebg.ps1"
VERDICTS = {"keep", "candidate", "review", "unknown", "not covered"}
SCHEMA = {"check", "verdict", "subject", "detail", "evidence"}

pytestmark = [
    pytest.mark.skipif(shutil.which("pwsh") is None, reason="pwsh is not installed"),
    pytest.mark.skipif(sys.platform != "win32", reason="needs Windows"),
]

TEAMS = "MSTeams_8wekyb3d8bbwe"
WHATSAPP = "5319275A.WhatsAppDesktop_cv1g1gvanyjgm"
PHONE = "Microsoft.YourPhone_8wekyb3d8bbwe"
OUTLOOK = "Microsoft.OutlookForWindows_8wekyb3d8bbwe"
UNRELATED = "Microsoft.WindowsCalculator_8wekyb3d8bbwe"

PRELUDE = r"""Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
. $env:HH_SCRIPT
$data = Get-Content -Raw -LiteralPath $env:HH_DATA -Encoding UTF8 | ConvertFrom-Json
$config = (Get-StoreBgConfig -Path $data.config_path).Values
function Out-Json($Value) { ConvertTo-Json -InputObject $Value -Depth 8 -Compress }
"""

FINDINGS_BODY = r"""
$policy = $null
if ($null -ne $data.policy) {
    $policy = [pscustomobject]@{
        Value       = $data.policy.Value
        ForceAllow  = @($data.policy.ForceAllow)
        ForceDeny   = @($data.policy.ForceDeny)
        UserControl = @($data.policy.UserControl)
    }
}
$packages = $null
if ($null -ne $data.packages) { $packages = @($data.packages) }
$all = @(Get-StoreBgFindings -Data @{
        Policy             = $policy
        GlobalUserDisabled = $data.user_disabled
        Packages           = $packages
        Errors             = @($data.errors)
    } -Config $config)
Out-Json @($all)
"""


def run_ps(tmp_path: Path, body: str, data: dict | None = None) -> object:
    token = uuid.uuid4().hex
    data_file = tmp_path / f"data_{token}.json"
    payload = {"config_path": ""}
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


def pkg(family: str) -> dict:
    return {"Name": family.split("_")[0], "PackageFamilyName": family}


def policy(value=None, allow=(), deny=(), control=()) -> dict:
    return {"Value": value, "ForceAllow": list(allow), "ForceDeny": list(deny), "UserControl": list(control)}


def findings(tmp_path: Path, **data) -> list[dict]:
    base = {"policy": policy(), "user_disabled": None, "packages": [], "errors": []}
    base.update(data)
    return run_ps(tmp_path, FINDINGS_BODY, base)


def by_check(items: list[dict], check: str) -> list[dict]:
    return [f for f in items if f["check"] == check]


def test_policy_deny_without_any_exception_flags_every_installed_dependent(tmp_path):
    items = findings(
        tmp_path,
        policy=policy(2),
        packages=[pkg(TEAMS), pkg(WHATSAPP), pkg(PHONE), pkg(OUTLOOK), pkg(UNRELATED)],
    )
    head = by_check(items, "storebg-policy")
    assert [f["verdict"] for f in head] == ["review"]
    assert "LetAppsRunInBackground está em 2 (forçar negar)" in head[0]["detail"]
    assert "Exceções ForceAllow: nenhuma" in head[0]["detail"]
    assert head[0]["evidence"].startswith("LetAppsRunInBackground=2")
    packages = by_check(items, "storebg-packages")
    assert [f["verdict"] for f in packages] == ["review"]
    for family in (TEAMS, WHATSAPP, PHONE, OUTLOOK):
        assert family in packages[0]["detail"]
    assert UNRELATED not in packages[0]["detail"]
    assert "sem_excecao=4" in packages[0]["evidence"]


def test_policy_deny_lists_the_exceptions_and_only_flags_dependents_outside_them(tmp_path):
    items = findings(
        tmp_path,
        policy=policy(2, allow=[TEAMS, PHONE]),
        packages=[pkg(TEAMS), pkg(WHATSAPP), pkg(PHONE), pkg(OUTLOOK)],
    )
    head = by_check(items, "storebg-policy")[0]
    assert head["verdict"] == "review"
    assert f"Exceções ForceAllow (2): {TEAMS}, {PHONE}" in head["detail"]
    packages = by_check(items, "storebg-packages")[0]
    assert packages["verdict"] == "review"
    assert WHATSAPP in packages["detail"] and OUTLOOK in packages["detail"]
    assert TEAMS not in packages["detail"] and PHONE not in packages["detail"]
    assert "sem_excecao=2 com_excecao=2" in packages["evidence"]


def test_policy_deny_with_every_dependent_in_force_allow_keeps_the_package_finding(tmp_path):
    items = findings(
        tmp_path,
        policy=policy(2, allow=[TEAMS.upper(), WHATSAPP, PHONE, OUTLOOK]),
        packages=[pkg(TEAMS), pkg(WHATSAPP), pkg(PHONE), pkg(OUTLOOK), pkg(UNRELATED)],
    )
    assert by_check(items, "storebg-policy")[0]["verdict"] == "review"
    packages = by_check(items, "storebg-packages")
    assert [f["verdict"] for f in packages] == ["keep"]
    assert "sem_excecao=0" in packages[0]["evidence"]


def test_dependent_packages_that_are_not_installed_are_not_reported(tmp_path):
    items = findings(tmp_path, policy=policy(2, allow=[TEAMS]), packages=[pkg(TEAMS), pkg(UNRELATED)])
    packages = by_check(items, "storebg-packages")
    assert [f["verdict"] for f in packages] == ["keep"]
    assert "instalados=1" in packages[0]["evidence"]


def test_a_dependent_in_force_deny_is_called_out(tmp_path):
    items = findings(tmp_path, policy=policy(2, deny=[WHATSAPP]), packages=[pkg(WHATSAPP)])
    packages = by_check(items, "storebg-packages")[0]
    assert packages["verdict"] == "review"
    assert f"Em ForceDeny: {WHATSAPP}" in packages["detail"]


def test_global_user_disabled_alone_is_a_review(tmp_path):
    items = findings(tmp_path, policy=policy(None), user_disabled=1, packages=[pkg(TEAMS)])
    head = by_check(items, "storebg-policy")[0]
    assert head["verdict"] == "review"
    assert "GlobalUserDisabled está em 1" in head["detail"]
    assert "LetAppsRunInBackground está em 2" not in head["detail"]
    assert by_check(items, "storebg-packages")[0]["verdict"] == "review"


def test_both_switches_are_reported_together(tmp_path):
    items = findings(tmp_path, policy=policy(2), user_disabled=1)
    detail = by_check(items, "storebg-policy")[0]["detail"]
    assert "LetAppsRunInBackground está em 2" in detail and "GlobalUserDisabled está em 1" in detail


@pytest.mark.parametrize("value", [None, 0, 1])
def test_a_policy_that_does_not_deny_is_only_informational(tmp_path, value):
    items = findings(tmp_path, policy=policy(value), user_disabled=0, packages=[pkg(TEAMS)])
    assert [(f["check"], f["verdict"]) for f in items] == [("storebg-policy", "keep")]


def test_a_missing_policy_key_is_informational(tmp_path):
    items = findings(tmp_path, policy=None)
    assert [(f["check"], f["verdict"]) for f in items] == [("storebg-policy", "keep")]
    assert "sem política" in items[0]["detail"]


def test_a_package_list_that_could_not_be_read_is_unknown_not_clean(tmp_path):
    items = findings(
        tmp_path,
        policy=policy(2),
        packages=None,
        errors=[{"Collector": "Get-AppxPackage", "Message": "acesso negado"}],
    )
    assert [f["verdict"] for f in by_check(items, "storebg-packages")] == ["unknown"]
    problems = by_check(items, "storebg-collector")
    assert [(f["verdict"], f["subject"], f["evidence"]) for f in problems] == [
        ("unknown", "Get-AppxPackage", "acesso negado")
    ]


def test_the_dependent_package_list_comes_from_the_configuration(tmp_path):
    config_file = tmp_path / "cfg.json"
    config_file.write_text(json.dumps({"store_background_dependent_packages": [UNRELATED]}), encoding="utf-8")
    items = findings(
        tmp_path,
        config_path=str(config_file),
        policy=policy(2),
        packages=[pkg(TEAMS), pkg(UNRELATED)],
    )
    packages = by_check(items, "storebg-packages")[0]
    assert packages["verdict"] == "review"
    assert UNRELATED in packages["detail"] and TEAMS not in packages["detail"]


def test_the_configuration_has_defaults_and_reports_a_broken_file(tmp_path):
    broken = tmp_path / "broken.json"
    broken.write_text("[1, 2]", encoding="utf-8")
    body = r"""
$none = Get-StoreBgConfig -Path ''
$broken = Get-StoreBgConfig -Path $data.broken
Out-Json ([ordered]@{
    none_list   = @($none.Values.store_background_dependent_packages)
    broken_flag = [bool]$broken.Problem
    broken_list = @($broken.Values.store_background_dependent_packages)
})
"""
    out = run_ps(tmp_path, body, {"broken": str(broken)})
    assert TEAMS in out["none_list"] and PHONE in out["none_list"] and OUTLOOK in out["none_list"]
    assert any("cv1g1gvanyjgm" in item for item in out["none_list"])
    assert out["broken_flag"] is True
    assert out["broken_list"] == out["none_list"]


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
        r"Remove-AppxPackage",
        r"Add-AppxPackage",
    ]
    for pattern in forbidden:
        assert not re.search(pattern, text, re.IGNORECASE), pattern
