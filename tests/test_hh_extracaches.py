# ruff: noqa: E501
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "hh_extracaches.ps1"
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
"""

FINDINGS = """$entries = @(ConvertTo-HhExtraCacheEntries -Value $d.entries)
$result = @(Get-ExtraCacheFindings -Entries $entries -ProtectedPaths @($d.protected) -MaxEntries ([int]$d.max_entries) -BudgetSeconds 60)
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


def findings(tmp_path: Path, entries: list, protected=(), max_entries: int = 200000) -> list[dict]:
    return ps_json(tmp_path, FINDINGS, {"entries": entries, "protected": list(protected), "max_entries": max_entries})


def make_store(root: Path, files: int = 3, size: int = 1024) -> Path:
    (root / "v3" / "files").mkdir(parents=True)
    for index in range(files):
        (root / "v3" / "files" / f"f{index}").write_bytes(b"p" * size)
    return root


def test_entries_accept_objects_and_strings_and_default_the_kind(tmp_path):
    body = """$entries = @(ConvertTo-HhExtraCacheEntries -Value $d.entries)
ConvertTo-Json -InputObject @($entries | ForEach-Object { [pscustomobject]@{ path = $_.Path; kind = $_.Kind } }) -Depth 3
"""
    out = ps_json(
        tmp_path,
        body,
        {
            "entries": [
                {"path": "Q:\\a", "kind": "pnpm-store"},
                "Q:\\b",
                {"path": "Q:\\c"},
                {"kind": "x"},
                {"path": "  "},
            ]
        },
    )
    assert out == [
        {"path": "Q:\\a", "kind": "pnpm-store"},
        {"path": "Q:\\b", "kind": "unknown"},
        {"path": "Q:\\c", "kind": "unknown"},
        {"path": None, "kind": "x"},
        {"path": None, "kind": "unknown"},
    ]


def test_pnpm_store_is_review_with_apparent_size_and_the_prune_advice(tmp_path):
    store = make_store(tmp_path / "pnpm-store")
    out = findings(tmp_path, [{"path": str(store), "kind": "pnpm-store"}])
    assert len(out) == 1
    item = out[0]
    assert item["verdict"] == "review"
    assert set(item) == KEYS
    assert item["check"] == "extra-cache-root"
    assert item["subject"] == f"{store} (pnpm-store)"
    assert "Tamanho aparente: 3 KB (3 arquivos, 2 pastas)" in item["detail"]
    assert "hardlinks podem inflar" in item["detail"]
    assert "pnpm store prune" in item["detail"]
    assert "nunca candidato automático" in item["detail"]
    assert "erros de leitura: 0" in item["evidence"]
    assert (store / "v3" / "files" / "f0").is_file()


def test_hardlinked_files_are_counted_at_their_apparent_size(tmp_path):
    store = tmp_path / "store"
    store.mkdir()
    (store / "a").write_bytes(b"h" * 1024)
    try:
        os.link(store / "a", store / "b")
        os.link(store / "a", store / "c")
    except OSError:
        pytest.skip("cannot create hardlinks here")
    out = findings(tmp_path, [{"path": str(store), "kind": "pnpm-store"}])
    assert "Tamanho aparente: 3 KB (3 arquivos" in out[0]["detail"]


def test_other_kinds_get_the_generic_advice_and_no_hardlink_warning(tmp_path):
    cache = make_store(tmp_path / "cache")
    out = findings(tmp_path, [{"path": str(cache), "kind": "pip-cache"}])
    assert out[0]["verdict"] == "review"
    assert "hardlinks" not in out[0]["detail"]
    assert "item de plano" in out[0]["detail"]
    assert "pnpm store prune" not in out[0]["detail"]


def test_no_verdict_is_ever_candidate(tmp_path):
    store = make_store(tmp_path / "s")
    entries = [
        {"path": str(store), "kind": "pnpm-store"},
        {"path": str(tmp_path / "absent"), "kind": "x"},
        {"path": str(store), "kind": "pnpm-store"},
    ]
    out = findings(tmp_path, entries, protected=[str(store)])
    assert out
    assert all(item["verdict"] != "candidate" for item in out)


def test_absent_root_is_keep_and_ignored(tmp_path):
    out = findings(tmp_path, [{"path": str(tmp_path / "nowhere"), "kind": "pnpm-store"}])
    assert [item["verdict"] for item in out] == ["keep"]
    assert "não existe" in out[0]["detail"]


def test_root_inside_protected_paths_is_keep(tmp_path):
    protected = tmp_path / "protected"
    store = make_store(protected / "inner")
    out = findings(tmp_path, [{"path": str(store), "kind": "pnpm-store"}], protected=[str(protected)])
    assert [item["verdict"] for item in out] == ["keep"]
    assert "dentro de protected_paths" in out[0]["detail"]
    exact = findings(tmp_path, [{"path": str(store), "kind": "pnpm-store"}], protected=[str(store)])
    assert exact[0]["verdict"] == "keep"
    wildcard = findings(tmp_path, [{"path": str(store), "kind": "pnpm-store"}], protected=[str(protected / "*")])
    assert wildcard[0]["verdict"] == "keep"


def test_protected_path_inside_the_root_is_flagged_but_root_stays_review(tmp_path):
    store = make_store(tmp_path / "store")
    inner = store / "v3"
    out = findings(tmp_path, [{"path": str(store), "kind": "pnpm-store"}], protected=[str(inner)])
    assert out[0]["verdict"] == "review"
    assert "contém caminhos protegidos" in out[0]["detail"]
    assert str(inner) in out[0]["detail"]


def test_newest_file_age_is_reported(tmp_path):
    store = make_store(tmp_path / "store", files=2)
    old = time.time() - 10 * 86400
    for path in (store / "v3" / "files").iterdir():
        os.utime(path, (old, old))
    os.utime(store / "v3" / "files", (old, old))
    os.utime(store / "v3", (old, old))
    os.utime(store, (old, old))
    out = findings(tmp_path, [{"path": str(store), "kind": "pnpm-store"}])
    assert re.search(r"arquivo mais recente: há 10(\.\d)? dias", out[0]["detail"])


def test_empty_root_reports_no_files(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    out = findings(tmp_path, [{"path": str(empty), "kind": "x"}])
    assert out[0]["verdict"] == "review"
    assert "sem arquivos" in out[0]["detail"]


def test_root_that_is_a_link_is_unknown_and_not_followed(tmp_path):
    target = make_store(tmp_path / "real")
    link = tmp_path / "link"
    created = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, text=True)
    if created.returncode != 0:
        pytest.skip("cannot create a junction here")
    out = findings(tmp_path, [{"path": str(link), "kind": "pnpm-store"}])
    assert [item["verdict"] for item in out] == ["unknown"]
    assert "links não são seguidos" in out[0]["detail"]


def test_root_that_is_a_file_is_unknown(tmp_path):
    path = tmp_path / "file.bin"
    path.write_bytes(b"x")
    out = findings(tmp_path, [{"path": str(path), "kind": "x"}])
    assert [item["verdict"] for item in out] == ["unknown"]


def test_partial_measurement_is_unknown_with_a_minimum_size(tmp_path):
    store = make_store(tmp_path / "store", files=40)
    out = findings(tmp_path, [{"path": str(store), "kind": "pnpm-store"}], max_entries=5)
    assert [item["verdict"] for item in out] == ["unknown"]
    assert "medição é parcial" in out[0]["detail"]
    assert "mínimo" in out[0]["detail"]


def test_invalid_entries_are_unknown(tmp_path):
    out = findings(tmp_path, [{"kind": "x"}, {"path": "relative\\dir", "kind": "x"}])
    assert [item["verdict"] for item in out] == ["unknown", "unknown"]


def run_script(tmp_path: Path, config: dict) -> list[dict]:
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    result = subprocess.run(
        ["pwsh", "-NoProfile", "-File", str(SCRIPT), "-ConfigPath", str(path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        cwd=str(ROOT),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


def test_script_without_extra_roots_says_none_is_configured(tmp_path):
    out = run_script(tmp_path, {})
    assert [item["verdict"] for item in out] == ["keep"]
    assert "Nenhuma raiz" in out[0]["detail"]
    for item in out:
        assert set(item) == KEYS


def test_script_end_to_end_reads_roots_and_protected_paths_from_the_config(tmp_path):
    store = make_store(tmp_path / "store")
    kept = make_store(tmp_path / "kept")
    out = run_script(
        tmp_path,
        {
            "extra_cache_roots": [
                {"path": str(store), "kind": "pnpm-store"},
                {"path": str(kept), "kind": "pnpm-store"},
                {"path": str(tmp_path / "absent"), "kind": "x"},
            ],
            "protected_paths": [str(kept)],
        },
    )
    by_subject = {item["subject"]: item["verdict"] for item in out}
    assert by_subject == {
        f"{store} (pnpm-store)": "review",
        f"{kept} (pnpm-store)": "keep",
        f"{tmp_path / 'absent'} (x)": "keep",
    }
    for item in out:
        assert item["verdict"] in VERDICTS
    assert (store / "v3" / "files" / "f0").is_file()


def test_script_with_an_unreadable_config_is_unknown(tmp_path):
    path = tmp_path / "config.json"
    path.write_text("{broken", encoding="utf-8")
    result = subprocess.run(
        ["pwsh", "-NoProfile", "-File", str(SCRIPT), "-ConfigPath", str(path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        cwd=str(ROOT),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert [item["verdict"] for item in json.loads(result.stdout)] == ["unknown"]
