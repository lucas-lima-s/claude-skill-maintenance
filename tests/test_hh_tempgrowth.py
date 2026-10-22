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
SCRIPT = ROOT / "scripts" / "hh_tempgrowth.ps1"
VERDICTS = {"keep", "candidate", "review", "unknown", "not covered"}
KEYS = {"check", "verdict", "subject", "detail", "evidence"}
GIB = 1073741824

pytestmark = [
    pytest.mark.skipif(shutil.which("pwsh") is None, reason="pwsh is not installed"),
    pytest.mark.skipif(sys.platform != "win32", reason="needs Windows"),
]

PRELUDE = """$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
. '{script}'
Set-StrictMode -Version Latest
$d = Get-Content -Raw -LiteralPath $env:HH_DATA -Encoding UTF8 | ConvertFrom-Json
"""

FINDINGS = """$roots = @([pscustomobject]@{ Path = $d.root; Label = 'teste' })
$result = @(Get-TempGrowthFindings -Roots $roots -Patterns @($d.patterns) -ProtectedPaths @($d.protected) -MaxEntries ([int]$d.max_entries) -BudgetSeconds 60 -CountThreshold ([int]$d.count_threshold) -BytesThreshold ([long]$d.bytes_threshold))
ConvertTo-Json -InputObject $result -Depth 5
"""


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


def ps_json(tmp_path: Path, body: str, data: dict):
    result = run_ps(tmp_path, body, data)
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


def findings(tmp_path: Path, root: Path, patterns=("cdk.out*",), protected=(), **overrides) -> list[dict]:
    data = {
        "root": str(root),
        "patterns": list(patterns),
        "protected": list(protected),
        "max_entries": 200000,
        "count_threshold": 20,
        "bytes_threshold": GIB,
    }
    data.update(overrides)
    return ps_json(tmp_path, FINDINGS, data)


def make_dirs(root: Path, prefix: str, count: int, payload: int = 10) -> list[Path]:
    root.mkdir(parents=True, exist_ok=True)
    created = []
    for index in range(count):
        folder = root / f"{prefix}{index}"
        (folder / "asset").mkdir(parents=True)
        (folder / "asset" / "file.bin").write_bytes(b"x" * payload)
        created.append(folder)
    return created


@pytest.fixture
def temp_root(tmp_path):
    return tmp_path / "temp"


def test_count_at_threshold_is_a_candidate_with_the_probable_origin(tmp_path, temp_root):
    folders = make_dirs(temp_root, "cdk.out", 20)
    (temp_root / "unrelated").mkdir()
    out = findings(tmp_path, temp_root)
    assert len(out) == 1
    item = out[0]
    assert item["verdict"] == "candidate"
    assert set(item) == KEYS
    assert item["check"] == "temp-growth"
    assert item["subject"].endswith(" :: cdk.out*")
    assert "20 itens (20 pastas, 0 arquivos)" in item["detail"]
    assert "aws-cdk-lib" in item["detail"] and "outdir" in item["detail"] and "disable-asset-staging" in item["detail"]
    assert "Nada foi apagado" in item["detail"]
    assert item["evidence"].startswith("amostra: cdk.out")
    assert all(folder.is_dir() for folder in folders)
    assert (temp_root / "unrelated").is_dir()


def test_count_below_threshold_and_small_size_is_keep(tmp_path, temp_root):
    make_dirs(temp_root, "cdk.out", 19)
    out = findings(tmp_path, temp_root)
    assert [item["verdict"] for item in out] == ["keep"]
    assert "19 itens" in out[0]["detail"]
    assert "Nada foi apagado" not in out[0]["detail"]


def test_size_threshold_alone_makes_a_candidate(tmp_path, temp_root):
    make_dirs(temp_root, "cdk.out", 2, payload=2000)
    below = findings(tmp_path, temp_root, bytes_threshold=5000)
    above = findings(tmp_path, temp_root, bytes_threshold=3000)
    assert [item["verdict"] for item in below] == ["keep"]
    assert [item["verdict"] for item in above] == ["candidate"]
    assert "3.9 KB" in above[0]["detail"]


def test_matching_files_count_too_and_nothing_matching_yields_no_finding(tmp_path, temp_root):
    temp_root.mkdir()
    for index in range(3):
        (temp_root / f"cdk.out-{index}.log").write_bytes(b"y" * 100)
    out = findings(tmp_path, temp_root, count_threshold=3)
    assert [item["verdict"] for item in out] == ["candidate"]
    assert "(0 pastas, 3 arquivos)" in out[0]["detail"]
    assert findings(tmp_path, temp_root, patterns=["nomatch*"]) == []


def test_reparse_points_are_not_followed_when_measuring(tmp_path, temp_root):
    target = tmp_path / "outside"
    target.mkdir()
    (target / "big.bin").write_bytes(b"z" * 5000)
    folder = temp_root / "cdk.out-real"
    folder.mkdir(parents=True)
    (folder / "small.bin").write_bytes(b"s" * 10)
    link = folder / "link"
    created = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, text=True)
    if created.returncode != 0:
        pytest.skip("cannot create a junction here")
    out = findings(tmp_path, temp_root, count_threshold=1, bytes_threshold=1000)
    assert out[0]["verdict"] == "candidate"
    assert "10 B" in out[0]["detail"]
    assert (target / "big.bin").read_bytes() == b"z" * 5000


def test_protected_matches_are_left_out_of_the_count(tmp_path, temp_root):
    make_dirs(temp_root, "cdk.out", 25)
    everything = findings(tmp_path, temp_root, protected=[str(temp_root / "cdk.out*")])
    assert [item["verdict"] for item in everything] == ["keep"]
    assert "protected_paths" in everything[0]["detail"]
    partial = findings(tmp_path, temp_root, protected=[str(temp_root / "cdk.out0"), str(temp_root / "cdk.out1")])
    assert partial[0]["verdict"] == "candidate"
    assert "23 itens" in partial[0]["detail"]
    assert "2 itens em protected_paths" in partial[0]["detail"]


def test_absent_root_yields_nothing(tmp_path, temp_root):
    assert findings(tmp_path, temp_root) == []


def test_partial_measurement_is_unknown_below_the_threshold_and_still_a_candidate_above(tmp_path, temp_root):
    folders = make_dirs(temp_root, "cdk.out", 3)
    for folder in folders:
        for index in range(30):
            (folder / f"extra{index}.bin").write_bytes(b"q" * 10)
    partial = findings(tmp_path, temp_root, max_entries=10)
    assert [item["verdict"] for item in partial] == ["unknown"]
    assert "pelo menos" in partial[0]["detail"]
    forced = findings(tmp_path, temp_root, max_entries=10, count_threshold=3)
    assert [item["verdict"] for item in forced] == ["candidate"]
    assert "pelo menos" in forced[0]["detail"]


def test_pattern_with_a_path_separator_is_unknown(tmp_path, temp_root):
    temp_root.mkdir()
    out = findings(tmp_path, temp_root, patterns=["a\\b*", ""])
    assert [item["verdict"] for item in out] == ["unknown", "unknown"]


@pytest.mark.parametrize(
    ("name", "needle"),
    [
        ("cdk.outAbC123", "aws-cdk-lib"),
        ("vitest-cache", "vitest"),
        ("jest_dx", "jest"),
        ("pip-unpack-1", "pip"),
        ("pytest-of-someone", "pytest"),
        ("whatever", "sem entrada na tabela"),
    ],
)
def test_origin_table(tmp_path, name, needle):
    body = "$result = @([string](Get-TempGrowthOrigin -Name $d.name))\nConvertTo-Json -InputObject $result\n"
    out = ps_json(tmp_path, body, {"name": name})
    assert needle in out[0]


def test_verdict_function_thresholds(tmp_path):
    body = """$cases = @(
    @(0, 0, $false), @(19, 100, $false), @(20, 0, $false), @(1, 1073741824, $false), @(1, 1073741823, $false), @(5, 10, $true)
)
$result = @($cases | ForEach-Object { [string](Get-TempGrowthVerdict -Count $_[0] -Bytes ([long]$_[1]) -Truncated $_[2]) })
ConvertTo-Json -InputObject $result
"""
    out = ps_json(tmp_path, body, {})
    assert out == ["none", "keep", "candidate", "candidate", "keep", "unknown"]


def test_temp_roots_resolve_effective_temp_first_and_deduplicate(tmp_path):
    body = """$roots = @(Resolve-HhTempRoots -HkcuTemp $d.hkcu -ProcessTemp $d.process -LocalAppData $d.local -ScratchRoot $d.scratch)
ConvertTo-Json -InputObject @($roots | ForEach-Object { [pscustomobject]@{ path = $_.Path; label = $_.Label } }) -Depth 3
"""
    same = ps_json(
        tmp_path,
        body,
        {"hkcu": "X:\\scratch\\tmp", "process": "x:\\Scratch\\Tmp\\", "local": "X:\\loc", "scratch": "X:\\scratch"},
    )
    assert [item["path"] for item in same] == ["X:\\scratch\\tmp", "X:\\loc\\Temp", "X:\\scratch"]
    assert same[0]["label"] == "TEMP efetivo (HKCU\\Environment) = TEMP do processo"
    assert same[2]["label"] == "scratch_root"
    fallback = ps_json(tmp_path, body, {"hkcu": "", "process": "X:\\p", "local": "", "scratch": ""})
    assert [item["path"] for item in fallback] == ["X:\\p"]
    assert fallback[0]["label"] == "TEMP efetivo (variável do processo)"


def test_hkcu_temp_is_expanded_from_environment_variables(tmp_path):
    body = """$roots = @(Resolve-HhTempRoots -HkcuTemp '%HH_BASE%\\t' -ProcessTemp '' -LocalAppData '' -ScratchRoot '')
ConvertTo-Json -InputObject @($roots | ForEach-Object { $_.Path })
"""
    data_file = tmp_path / "data.json"
    data_file.write_text("{}", encoding="utf-8")
    script = tmp_path / "case.ps1"
    script.write_text(PRELUDE.format(script=SCRIPT) + body, encoding="utf-8-sig")
    result = subprocess.run(
        ["pwsh", "-NoProfile", "-NonInteractive", "-File", str(script)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        env={**os.environ, "HH_DATA": str(data_file), "HH_BASE": "Q:\\base"},
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout)[0] == "Q:\\base\\t"


def settings_for(tmp_path: Path, config: dict | str | None) -> dict:
    path = tmp_path / "cfg.json"
    if config is not None:
        path.write_text(config if isinstance(config, str) else json.dumps(config), encoding="utf-8")
    body = """$s = Get-HhSettings -ConfigPath $d.path
ConvertTo-Json -InputObject ([pscustomobject]@{ state = $s.ConfigState; patterns = @($s.Patterns); protected = @($s.ProtectedPaths); max = $s.MaxEntries; roots = @($s.ExtraCacheRoots).Count; scratch = $s.ScratchRoot }) -Depth 4
"""
    return ps_json(tmp_path, body, {"path": str(path)})


def test_missing_config_and_missing_keys_use_the_built_in_defaults(tmp_path):
    missing = settings_for(tmp_path, None)
    assert missing["state"] == "defaults"
    assert missing["patterns"] == ["cdk.out*"]
    assert missing["max"] == 200000
    empty = settings_for(tmp_path, {})
    assert empty["state"] == "configured"
    assert empty["patterns"] == ["cdk.out*"]
    assert empty["protected"] == []
    assert empty["max"] == 200000
    assert empty["roots"] == 0


def test_configured_keys_are_read_and_snapshot_limit_is_validated(tmp_path):
    valid = settings_for(
        tmp_path,
        {
            "temp_growth_patterns": ["zz-*", "vitest*"],
            "protected_paths": ["Q:\\keep"],
            "snapshot_max_entries": 1500,
            "scratch_root": "Q:\\s",
        },
    )
    assert valid["patterns"] == ["zz-*", "vitest*"]
    assert valid["protected"] == ["Q:\\keep"]
    assert valid["max"] == 1500
    assert valid["scratch"] == "Q:\\s"
    invalid = settings_for(tmp_path, {"snapshot_max_entries": 5})
    assert invalid["max"] == 200000


def test_invalid_config_is_reported_as_invalid(tmp_path):
    assert settings_for(tmp_path, "{not json")["state"] == "invalid"


def test_script_end_to_end_reports_a_candidate_without_deleting_anything(tmp_path):
    local = tmp_path / "local"
    folders = make_dirs(local / "Temp", "zz-hh-test-", 21)
    config = tmp_path / "config.json"
    config.write_text(
        json.dumps({"temp_growth_patterns": ["zz-hh-test-*"], "scratch_root": str(tmp_path / "missing-scratch")}),
        encoding="utf-8",
    )
    result = subprocess.run(
        ["pwsh", "-NoProfile", "-File", str(SCRIPT), "-ConfigPath", str(config)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        cwd=str(ROOT),
        env={**os.environ, "LOCALAPPDATA": str(local)},
    )
    assert result.returncode == 0, result.stdout + result.stderr
    out = json.loads(result.stdout)
    for item in out:
        assert set(item) == KEYS
        assert item["verdict"] in VERDICTS
    candidates = [item for item in out if item["verdict"] == "candidate"]
    assert len(candidates) == 1
    assert candidates[0]["subject"] == f"{local / 'Temp'} :: zz-hh-test-*"
    assert "21 itens" in candidates[0]["detail"]
    assert all(folder.is_dir() for folder in folders)
