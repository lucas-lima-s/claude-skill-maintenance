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
SCRIPT = ROOT / "scripts" / "hh_onedrive.ps1"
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
$config = (Get-OneDriveConfig -Path $data.config_path).Values
function Out-Json($Value) { ConvertTo-Json -InputObject $Value -Depth 8 -Compress }
"""

FINDINGS_BODY = r"""
$accounts = $null
if ($null -ne $data.accounts) { $accounts = @($data.accounts) }
$mounts = $null
if ($null -ne $data.mounts) { $mounts = @($data.mounts) }
$lines = $null
if ($null -ne $data.credentials) { $lines = @($data.credentials) }
$all = @(Get-OneDriveFindings -Data @{
        Accounts        = $accounts
        Mounts          = $mounts
        CredentialLines = $lines
        Errors          = @($data.errors)
    } -Config $config -Exists $exists)
Out-Json @($all)
"""

PERSONAL_DIR = "E:\\Cloud\\OneDrive"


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


def findings(tmp_path: Path, **data) -> list[dict]:
    base = {"accounts": [], "mounts": [], "credentials": [], "errors": []}
    base.update(data)
    return run_ps(tmp_path, FINDINGS_BODY, base)


def account(name: str, folder: str = "", email: str = "") -> dict:
    return {
        "Name": name,
        "UserFolder": folder,
        "UserEmail": email,
        "KeyPath": f"HKCU\\Software\\Microsoft\\OneDrive\\Accounts\\{name}",
    }


def mount(identifier: str, point: str) -> dict:
    return {
        "Id": identifier,
        "MountPoint": point,
        "KeyPath": f"HKCU\\Software\\SyncEngines\\Providers\\OneDrive\\{identifier}",
    }


def cred(target: str) -> str:
    return f"    Target: LegacyGeneric:target={target}"


def by_check(items: list[dict], check: str, verdict: str | None = None) -> list[dict]:
    return [f for f in items if f["check"] == check and (verdict is None or f["verdict"] == verdict)]


def test_an_account_with_an_empty_user_folder_is_a_candidate(tmp_path):
    items = findings(tmp_path, accounts=[account("Business1", "", "ana@empresa.com")])
    found = by_check(items, "onedrive-account")
    assert [(f["subject"], f["verdict"]) for f in found] == [("Business1", "candidate")]
    assert "ana@empresa.com" in found[0]["detail"]
    assert "ação manual do usuário" in found[0]["detail"]


def test_an_account_whose_folder_is_gone_from_an_existing_drive_is_a_candidate(tmp_path):
    items = findings(
        tmp_path,
        present=["E:\\"],
        accounts=[account("Business2", "E:\\Cloud\\OneDrive - Empresa")],
    )
    assert [(f["subject"], f["verdict"]) for f in by_check(items, "onedrive-account")] == [("Business2", "candidate")]


def test_an_account_on_a_drive_that_is_not_there_is_a_candidate_with_a_disconnected_disk_note(tmp_path):
    items = findings(tmp_path, accounts=[account("Business3", "Z:\\OneDrive - Empresa")])
    found = by_check(items, "onedrive-account")
    assert [(f["subject"], f["verdict"]) for f in found] == [("Business3", "candidate")]
    assert "desconectado" in found[0]["detail"]


def test_a_valid_personal_account_is_kept_and_file_co_auth_is_ignored(tmp_path):
    items = findings(
        tmp_path,
        present=["E:\\", PERSONAL_DIR],
        accounts=[account("Personal", PERSONAL_DIR, "eu@outlook.com"), account("FileCoAuth", "")],
    )
    found = by_check(items, "onedrive-account")
    assert [(f["subject"], f["verdict"]) for f in found] == [("Personal", "keep")]
    assert not by_check(items, "onedrive-account", "candidate")


def test_a_personal_account_that_is_not_valid_is_not_ignored(tmp_path):
    items = findings(tmp_path, accounts=[account("Personal", "")])
    assert [(f["subject"], f["verdict"]) for f in by_check(items, "onedrive-account")] == [("Personal", "candidate")]


def test_the_ignored_account_list_comes_from_the_configuration(tmp_path):
    config_file = tmp_path / "cfg.json"
    config_file.write_text(json.dumps({"onedrive_ignored_accounts": ["Business9"]}), encoding="utf-8")
    items = findings(
        tmp_path,
        config_path=str(config_file),
        accounts=[account("Business9", ""), account("FileCoAuth", "")],
    )
    assert [(f["subject"], f["verdict"]) for f in by_check(items, "onedrive-account")] == [("FileCoAuth", "candidate")]


def test_a_mount_point_that_does_not_exist_is_a_candidate_and_valid_ones_are_one_keep(tmp_path):
    items = findings(
        tmp_path,
        present=["E:\\", PERSONAL_DIR],
        mounts=[
            mount("Personal", PERSONAL_DIR),
            mount("Business1|abc", "E:\\Cloud\\OneDrive - Empresa"),
            mount("Business2|def", "Z:\\Elsewhere"),
        ],
    )
    mounts = by_check(items, "onedrive-mountpoint")
    verdicts = {f["subject"]: f["verdict"] for f in mounts}
    assert verdicts == {
        "Business1|abc": "candidate",
        "Business2|def": "candidate",
        "Pontos de montagem válidos": "keep",
    }
    assert "Personal=" + PERSONAL_DIR in next(f for f in mounts if f["verdict"] == "keep")["detail"]


def test_a_credential_without_its_account_in_the_registry_is_an_orphan_candidate(tmp_path):
    items = findings(
        tmp_path,
        present=["E:\\", PERSONAL_DIR],
        accounts=[account("Personal", PERSONAL_DIR)],
        credentials=[
            cred("OneDrive Cached Credential Business - Business1"),
            cred("Microsoft_OneDrive_Cookies_Business1"),
            cred("OneDrive Cached Credential"),
            cred("git:https://github.com"),
        ],
    )
    creds = by_check(items, "onedrive-credential")
    orphans = [f for f in creds if f["verdict"] == "candidate"]
    assert [f["subject"] for f in orphans] == ["Business1"]
    assert "2 credencial(is)" in orphans[0]["detail"]
    assert "git:https" not in json.dumps(creds)
    assert [f["verdict"] for f in creds if f["verdict"] != "candidate"] == ["keep"]


def test_a_credential_whose_account_exists_is_not_an_orphan(tmp_path):
    items = findings(
        tmp_path,
        present=["E:\\", "E:\\Work"],
        accounts=[account("Business2", "E:\\Work")],
        credentials=["    Destino: LegacyGeneric:target=OneDrive Cached Credential Business - Business2"],
    )
    creds = by_check(items, "onedrive-credential")
    assert [f["verdict"] for f in creds] == ["keep"]
    assert not by_check(items, "onedrive-account", "candidate")


def test_orphan_credentials_of_several_accounts_get_one_finding_each(tmp_path):
    items = findings(
        tmp_path,
        credentials=[
            cred("OneDrive Cached Credential Business - Business1"),
            cred("OneDrive Cached Credential Business - Business4"),
            cred("Microsoft_OneDrive_Cookies_Business4"),
        ],
    )
    orphans = by_check(items, "onedrive-credential", "candidate")
    assert sorted(f["subject"] for f in orphans) == ["Business1", "Business4"]


def test_without_the_account_list_the_credentials_are_unknown_not_orphans(tmp_path):
    items = findings(
        tmp_path,
        accounts=None,
        credentials=[cred("OneDrive Cached Credential Business - Business1")],
        errors=[{"Collector": "Contas do OneDrive", "Message": "acesso negado"}],
    )
    assert [f["verdict"] for f in by_check(items, "onedrive-credential")] == ["unknown"]
    problems = by_check(items, "onedrive-collector")
    assert [(f["verdict"], f["subject"]) for f in problems] == [("unknown", "Contas do OneDrive")]


def test_without_the_credential_list_the_credentials_are_unknown(tmp_path):
    items = findings(tmp_path, accounts=[account("Business1", "")], credentials=None)
    assert [f["verdict"] for f in by_check(items, "onedrive-credential")] == ["unknown"]


def test_the_folder_state_distinguishes_ok_empty_missing_folder_and_missing_drive(tmp_path):
    body = r"""
Out-Json ([ordered]@{
    ok      = (Get-OneDriveFolderState -Path 'E:\a' -Exists $exists)
    empty   = (Get-OneDriveFolderState -Path '  ' -Exists $exists)
    folder  = (Get-OneDriveFolderState -Path 'E:\b' -Exists $exists)
    drive   = (Get-OneDriveFolderState -Path 'Z:\c' -Exists $exists)
})
"""
    out = run_ps(tmp_path, body, {"present": ["E:\\", "E:\\a"]})
    assert out == {"ok": "ok", "empty": "empty", "folder": "missing-folder", "drive": "missing-drive"}


def test_the_configuration_has_defaults_and_reports_a_broken_file(tmp_path):
    broken = tmp_path / "broken.json"
    broken.write_text("{oops", encoding="utf-8")
    body = r"""
$none = Get-OneDriveConfig -Path ''
$broken = Get-OneDriveConfig -Path $data.broken
Out-Json ([ordered]@{
    none        = @($none.Values.onedrive_ignored_accounts)
    broken_flag = [bool]$broken.Problem
    broken      = @($broken.Values.onedrive_ignored_accounts)
})
"""
    out = run_ps(tmp_path, body, {"broken": str(broken)})
    assert out["none"] == ["FileCoAuth"]
    assert out["broken_flag"] is True
    assert out["broken"] == ["FileCoAuth"]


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
    assert isinstance(parsed, list)
    for finding in parsed:
        assert set(finding) == SCHEMA
        assert finding["verdict"] in VERDICTS


def test_the_script_never_writes_to_the_registry_or_the_credential_store():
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
        r"cmdkey(\.exe)?\s+/(delete|add|generic|pass)",
        r"vaultcmd",
        r"CredDelete|CredWrite",
    ]
    for pattern in forbidden:
        assert not re.search(pattern, text, re.IGNORECASE), pattern
