# ruff: noqa: E501
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "hh_driveletters.ps1"
CONFIG_EXAMPLE = ROOT / "config" / "maintenance.example.json"
VERDICTS = {"keep", "candidate", "review", "unknown", "not covered"}
KEYS = {"check", "verdict", "subject", "detail", "evidence"}

pytestmark = [
    pytest.mark.skipif(shutil.which("pwsh") is None, reason="pwsh is not installed"),
    pytest.mark.skipif(sys.platform != "win32", reason="needs Windows"),
]

PRELUDE = """$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
. '{script}'
Set-StrictMode -Version Latest
$d = Get-Content -Raw -LiteralPath $env:HH_DATA -Encoding UTF8 | ConvertFrom-Json
$recs = @($d.records | ForEach-Object {{
    New-HhReferenceRecord -Location $_.location -Name $_.name -Value ([string]$_.value) -Role $_.role -Dormant ([bool]$_.dormant)
}})
"""

FINDINGS = """$result = @(Get-DriveLetterFindings -Records $recs -PresentLetters @($d.present))
ConvertTo-Json -InputObject $result -Depth 5
"""


def rec(location: str, name: str, value: str, role: str = "path", dormant: bool = False) -> dict:
    return {"location": location, "name": name, "value": value, "role": role, "dormant": dormant}


def run_ps(tmp_path: Path, body: str, data: dict) -> subprocess.CompletedProcess:
    data_file = tmp_path / "data.json"
    data_file.write_text(json.dumps(data), encoding="utf-8")
    script = tmp_path / "case.ps1"
    script.write_text(PRELUDE.format(script=SCRIPT) + body, encoding="utf-8-sig")
    return subprocess.run(
        ["pwsh", "-NoProfile", "-NonInteractive", "-File", str(script)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        cwd=str(ROOT),
        env={**os.environ, "HH_DATA": str(data_file)},
    )


def findings(tmp_path: Path, records: list[dict], present: list[str] | None = None) -> list[dict]:
    result = run_ps(tmp_path, FINDINGS, {"records": records, "present": present or ["C", "D", "E"]})
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


def test_absent_letter_is_a_functional_candidate_and_present_letter_is_ignored(tmp_path):
    out = findings(
        tmp_path,
        [
            rec("HKCU\\Environment", "TOOLS_HOME", "F:\\Tools"),
            rec("HKCU\\Environment", "OK_HOME", "E:\\Tools"),
            rec("HKCU\\Environment", "LOWER", "f:\\lower"),
        ],
    )
    assert [(item["verdict"], item["subject"]) for item in out] == [
        ("candidate", "HKCU\\Environment: TOOLS_HOME"),
        ("candidate", "HKCU\\Environment: LOWER"),
    ]
    assert "F:" in out[0]["detail"]
    assert out[0]["evidence"] == "F:\\Tools"
    assert set(out[0]) == KEYS


def test_present_letters_accept_mixed_forms(tmp_path):
    out = findings(
        tmp_path,
        [rec("L", "a", "E:\\x"), rec("L", "b", "D:\\y"), rec("L", "c", "G:\\z")],
        present=["c:\\", "D", "e"],
    )
    assert [item["subject"] for item in out] == ["L: c"]
    assert "G:" in out[0]["detail"]


def test_path_with_mixed_entries_reports_only_the_dangling_ones_with_their_position(tmp_path):
    value = 'C:\\Windows;F:\\Tools;E:\\bin;;"F:\\quoted";%SystemRoot%\\system32;C:\\a;F:'
    out = findings(tmp_path, [rec("HKLM\\Session Manager\\Environment", "Path", value, role="auto")])
    assert [(item["verdict"], item["subject"]) for item in out] == [
        ("candidate", "HKLM\\Session Manager\\Environment: Path[2]"),
        ("candidate", "HKLM\\Session Manager\\Environment: Path[4]"),
        ("candidate", "HKLM\\Session Manager\\Environment: Path[7]"),
    ]
    assert out[1]["evidence"] == '"F:\\quoted"'


def test_all_present_path_has_no_findings(tmp_path):
    out = findings(tmp_path, [rec("L", "Path", "C:\\a;D:\\b;E:\\c", role="auto")])
    assert out == []


def test_arguments_and_embedded_references_are_review(tmp_path):
    out = findings(
        tmp_path,
        [
            rec("Tarefas agendadas", "t1 Arguments", "-File F:\\jobs\\run.ps1", role="arguments"),
            rec("HKCU\\Run", "tool", '"C:\\Tools\\tool.exe" --data F:\\data', role="command-line"),
            rec("HKCU\\Run", "tool2", '"F:\\Tools\\tool.exe" --data C:\\data', role="command-line"),
            rec("Tarefas agendadas", "t1 Execute", "F:\\jobs\\run.exe", role="command-line"),
        ],
    )
    verdicts = {item["subject"]: item["verdict"] for item in out}
    assert verdicts == {
        "Tarefas agendadas: t1 Arguments": "review",
        "HKCU\\Run: tool": "review",
        "HKCU\\Run: tool2": "candidate",
        "Tarefas agendadas: t1 Execute": "candidate",
    }


def test_disabled_item_is_downgraded_to_review(tmp_path):
    out = findings(tmp_path, [rec("Tarefas agendadas", "t Execute", "F:\\x.exe", role="command-line", dormant=True)])
    assert out[0]["verdict"] == "review"
    assert "desabilitado" in out[0]["detail"]


def test_urls_and_non_drive_colons_are_not_references(tmp_path):
    out = findings(
        tmp_path,
        [
            rec("L", "url", "https://example.com/a/b"),
            rec("L", "conn", "postgresql://user:pass@host:5432/db"),
            rec("L", "label", "Note: Foo is not a drive; Bar:baz"),
            rec("L", "unc", "\\\\server\\share\\F:\\odd"),
        ],
    )
    assert [item["subject"] for item in out] == ["L: unc"]


def test_secret_shaped_names_never_echo_the_value(tmp_path):
    out = findings(tmp_path, [rec("HKCU\\Environment", "BACKUP_API_KEY", "F:\\vault\\key.txt")])
    assert out[0]["verdict"] == "candidate"
    assert "F:\\vault" not in out[0]["evidence"]
    assert "omitido" in out[0]["evidence"]


def test_findings_are_grouped_by_location_in_first_seen_order(tmp_path):
    out = findings(
        tmp_path,
        [
            rec("B", "b1", "F:\\1"),
            rec("A", "a1", "F:\\2"),
            rec("B", "b2", "F:\\3"),
            rec("A", "a2", "F:\\4"),
        ],
    )
    assert [item["subject"] for item in out] == ["B: b1", "B: b2", "A: a1", "A: a2"]


def test_long_values_are_truncated_in_evidence(tmp_path):
    out = findings(tmp_path, [rec("L", "big", "F:\\" + "x" * 1000)])
    assert len(out[0]["evidence"]) <= 304
    assert out[0]["evidence"].endswith("...")


def test_no_records_yield_an_empty_array(tmp_path):
    assert findings(tmp_path, []) == []


def test_reference_scan_matches_letters_followed_by_separator_or_end_only(tmp_path):
    body = """$hits = @(Get-DriveLetterReferences -Text 'a F:\\x and g:/y and H: and J:z and k:')
$result = @($hits | ForEach-Object { $_.Letter })
ConvertTo-Json -InputObject $result
"""
    result = run_ps(tmp_path, body, {"records": []})
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout) == ["F", "G", "K"]


def test_script_prints_a_json_array_of_well_formed_findings_on_this_machine(tmp_path):
    result = subprocess.run(
        ["pwsh", "-NoProfile", "-File", str(SCRIPT), "-ConfigPath", str(CONFIG_EXAMPLE)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        cwd=str(ROOT),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    out = json.loads(result.stdout)
    assert isinstance(out, list) and out
    for item in out:
        assert set(item) == KEYS
        assert item["verdict"] in VERDICTS
        assert item["check"] == "drive-letter-reference"
