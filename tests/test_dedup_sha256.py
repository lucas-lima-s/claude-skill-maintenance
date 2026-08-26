from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "dedup_sha256.py"


def run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def test_finds_byte_identical_duplicates(tmp_path: Path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    (tmp_path / "a" / "f1").write_text("same")
    (tmp_path / "b" / "f2").write_text("same")
    (tmp_path / "a" / "f3").write_text("unique")

    result = run(str(tmp_path), "--json")
    assert result.returncode == 0
    plan = json.loads(result.stdout)

    assert plan["duplicate_groups"] == 1
    assert len(plan["delete"]) == 1
    assert len(plan["keep"]) == 1

    unique_path = str(tmp_path / "a" / "f3")
    assert unique_path not in plan["keep"]
    assert unique_path not in plan["delete"]


def test_never_deletes(tmp_path: Path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    f1 = tmp_path / "a" / "f1"
    f2 = tmp_path / "b" / "f2"
    f3 = tmp_path / "a" / "f3"
    f1.write_text("same")
    f2.write_text("same")
    f3.write_text("unique")

    run(str(tmp_path), "--json")

    assert f1.exists()
    assert f2.exists()
    assert f3.exists()


def test_keep_prefix_selects_survivor(tmp_path: Path):
    dir_a = tmp_path / "dir-a"
    dir_b = tmp_path / "dir-b"
    dir_a.mkdir()
    dir_b.mkdir()
    (dir_a / "f1").write_text("same")
    (dir_b / "f2").write_text("same")

    result = run(str(tmp_path), "--json", "--keep-prefix", str(dir_a))
    plan = json.loads(result.stdout)

    assert len(plan["keep"]) == 1
    assert plan["keep"][0].startswith(str(dir_a))
    assert len(plan["delete"]) == 1
    assert not plan["delete"][0].startswith(str(dir_a))


def test_same_size_different_content_not_grouped(tmp_path: Path):
    (tmp_path / "f1").write_text("aaaa")
    (tmp_path / "f2").write_text("bbbb")

    result = run(str(tmp_path), "--json")
    plan = json.loads(result.stdout)

    assert plan["duplicate_groups"] == 0


def test_unreadable_file_is_skipped_not_fatal(tmp_path: Path):
    f1 = tmp_path / "f1"
    f2 = tmp_path / "f2"
    f1.write_text("same-size-x")
    f2.write_text("same-size-x")

    try:
        os.chmod(f2, 0o000)
    except OSError:
        pytest.skip("cannot change file permissions on this platform")

    try:
        if os.access(f2, os.R_OK):
            pytest.skip("current process can still read a chmod-0000 file; cannot simulate")

        result = run(str(tmp_path), "--json")
        assert result.returncode == 0
        assert "SKIP" in result.stderr
    finally:
        os.chmod(f2, 0o644)


def test_reclaim_reported(tmp_path: Path):
    (tmp_path / "f1").write_text("same-content")
    (tmp_path / "f2").write_text("same-content")

    result = run(str(tmp_path), "--json")
    plan = json.loads(result.stdout)

    assert "reclaim_gb" in plan
    assert plan["reclaim_gb"] >= 0
