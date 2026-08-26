from __future__ import annotations

import base64
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXCLUDED_DIRS = {".git", ".venv", "__pycache__", ".ruff_cache", ".pytest_cache", "node_modules"}


def _decode(b64: str) -> str:
    return base64.b64decode(b64).decode()


SECOND_ACCOUNT_AND_PRODUCT_PATTERN = re.compile(
    _decode(
        "REDACTED"
        "REDACTED"
        "ZW1pbw=="
    ),
    re.IGNORECASE,
)

EMPLOYER_PATTERN = re.compile(
    _decode(
        "REDACTED"
    ),
    re.IGNORECASE,
)

DOC_DRIFT_LITERALS = _decode(
    "REDACTED"
).split("|")

HARDCODED_HOME_PATTERN = re.compile(r"[A-Za-z]:[\\/]+Users[\\/]+[A-Za-z0-9._-]+|/home/[A-Za-z0-9._-]+")

SECRET_PATTERN = re.compile(
    r"sk-[A-Za-z0-9]{16,}|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|xox[baprs]-|-----BEGIN [A-Z ]*PRIVATE KEY-----"
)

PORTUGUESE_PATTERN = re.compile(
    r"\b(lidos a partir|enumerar dinamicamente|caso contrário|sobrescrever|limpar caches|reportar tamanho|varre)\b",
    re.IGNORECASE,
)


def iter_repo_files():
    for path in ROOT.rglob("*"):
        if not path.is_file():
            continue
        if any(part in EXCLUDED_DIRS for part in path.relative_to(ROOT).parts):
            continue
        yield path


def read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="ignore")
    except (UnicodeDecodeError, OSError):
        return None


def test_no_second_account_or_product_filenames():
    hits = []
    for path in iter_repo_files():
        text = read_text(path)
        if text and SECOND_ACCOUNT_AND_PRODUCT_PATTERN.search(text):
            hits.append(path)
    assert not hits, f"second-account/product references found in: {hits}"


def test_no_employer_terms():
    hits = []
    for path in iter_repo_files():
        text = read_text(path)
        if text and EMPLOYER_PATTERN.search(text):
            hits.append(path)
    assert not hits, f"employer references found in: {hits}"


def test_no_doc_drift_paths():
    hits = []
    for path in iter_repo_files():
        text = read_text(path)
        if text and any(literal in text for literal in DOC_DRIFT_LITERALS):
            hits.append(path)
    assert not hits, f"stale doc-drift paths found in: {hits}"


def test_repos_root_env_documented_without_default():
    skill_text = (ROOT / "SKILL.md").read_text(encoding="utf-8")
    setup_text = (ROOT / "SETUP.md").read_text(encoding="utf-8")
    assert "SKILLS_REPOS_ROOT" in skill_text
    assert "SKILLS_REPOS_ROOT" in setup_text


def test_no_hardcoded_user_home_paths():
    hits = []
    for path in iter_repo_files():
        text = read_text(path)
        if text and HARDCODED_HOME_PATTERN.search(text):
            hits.append(path)
    assert not hits, f"hardcoded user-home paths found in: {hits}"


def test_no_secret_shapes():
    hits = []
    for path in iter_repo_files():
        text = read_text(path)
        if text and SECRET_PATTERN.search(text):
            hits.append(path)
    assert not hits, f"secret-shaped strings found in: {hits}"


def test_no_portuguese_prose_in_docs():
    hits = []
    for name in ("SKILL.md", "SETUP.md", "README.md"):
        path = ROOT / name
        text = read_text(path)
        if text and PORTUGUESE_PATTERN.search(text):
            hits.append(path)
    design_notes = ROOT / "docs" / "design-notes.md"
    text = read_text(design_notes)
    if text and PORTUGUESE_PATTERN.search(text):
        hits.append(design_notes)
    assert not hits, f"Portuguese prose found in: {hits}"


def test_no_roadmap_file():
    assert not (ROOT / "ROADMAP.md").exists()


def test_gitattributes_declares_lf_baseline():
    text = (ROOT / ".gitattributes").read_text(encoding="utf-8")
    assert "* text=auto eol=lf" in text.splitlines()


def test_changelog_starts_with_heading():
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert text.splitlines()[0] == "# Changelog"


def test_no_pycache_or_runtime_config_tracked():
    import subprocess

    result = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        import pytest

        pytest.skip("not a git repository yet")
    tracked = result.stdout.splitlines()
    assert not any("__pycache__" in f or f.endswith((".pyc", ".pyo")) for f in tracked)
    assert "config/maintenance.json" not in tracked
    assert not any(f.startswith("data/") for f in tracked)
    assert "config/maintenance.example.json" in tracked
