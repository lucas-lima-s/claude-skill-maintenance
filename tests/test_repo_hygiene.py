from __future__ import annotations

import ast
import os
import re
import subprocess
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
EXCLUDED_DIRS = {".git", ".venv", "__pycache__", ".ruff_cache", ".pytest_cache", "node_modules"}
LOCAL_DENYLIST = ROOT / "hygiene.local.toml"
DENYLIST_ENV = "HYGIENE_DENYLIST"
DENYLIST_REGEX_ENV = "HYGIENE_DENYLIST_REGEX"

HARDCODED_HOME_PATTERN = re.compile(r"[A-Za-z]:[\\/]+Users[\\/]+[A-Za-z0-9._-]+|/home/[A-Za-z0-9._-]+")


def _split_env(name: str, separator: str) -> list[str]:
    return [part.strip() for part in os.environ.get(name, "").split(separator) if part.strip()]


def load_denylist() -> re.Pattern[str] | None:
    terms = _split_env(DENYLIST_ENV, ",")
    regexes = _split_env(DENYLIST_REGEX_ENV, ";;")
    if LOCAL_DENYLIST.is_file():
        data = tomllib.loads(LOCAL_DENYLIST.read_text(encoding="utf-8"))
        terms.extend(str(item) for item in data.get("patterns") or [])
        regexes.extend(str(item) for item in data.get("regexes") or [])
    parts = [re.escape(term) for term in terms] + regexes
    if not parts:
        return None
    return re.compile("|".join(parts), re.IGNORECASE)


SECRET_PATTERN = re.compile(
    r"sk-[A-Za-z0-9]{16,}|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|xox[baprs]-|-----BEGIN [A-Z ]*PRIVATE KEY-----"
)

PORTUGUESE_PATTERN = re.compile(
    r"\b(lidos a partir|enumerar dinamicamente|caso contrário|sobrescrever|limpar caches|reportar tamanho|varre)\b",
    re.IGNORECASE,
)


def iter_repo_files():
    result = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode == 0:
        for name in result.stdout.split("\0"):
            path = ROOT / name
            if name and path.is_file():
                yield path
        return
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


def test_no_local_denylist_terms():
    pattern = load_denylist()
    if pattern is None:
        pytest.skip(f"no local deny-list: create {LOCAL_DENYLIST.name} or set {DENYLIST_ENV}")
    hits = []
    for path in iter_repo_files():
        text = read_text(path)
        if text and pattern.search(text):
            hits.append(path)
    assert not hits, f"local deny-list terms found in: {hits}"


def test_local_denylist_file_is_gitignored():
    result = subprocess.run(
        ["git", "-C", str(ROOT), "check-ignore", "-q", LOCAL_DENYLIST.name],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode == 128:
        pytest.skip("not a git repository")
    assert result.returncode == 0, f"{LOCAL_DENYLIST.name} must be gitignored"


def test_tests_do_not_embed_encoded_term_lists():
    for path in (ROOT / "tests").glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = [alias.name for alias in node.names]
                module = getattr(node, "module", None) or ""
                assert "base64" not in names and module != "base64", f"{path.name} imports base64"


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


REQUIRED_SCANNED = (
    "references/discovery.md",
    "references/catalog.md",
    "references/docker.md",
    "references/optimize.md",
    "config/catalog.json",
    "config/maintenance.example.json",
    "data/repos.example.json",
    "scripts/denycore.json",
)


def test_no_portuguese_prose_in_docs():
    hits = []
    names = ["SKILL.md", "SETUP.md", "README.md", "CHANGELOG.md", "CONTRIBUTING.md", "docs/design-notes.md"]
    names += [f"references/{path.name}" for path in sorted((ROOT / "references").glob("*.md"))]
    names = [name for name in names if name != "references/output-template.md"]
    for name in names + ["config/catalog.json"]:
        path = ROOT / name
        text = read_text(path)
        if text and PORTUGUESE_PATTERN.search(text):
            hits.append(path)
    assert not hits, f"Portuguese prose found in: {hits}"


def test_no_em_dashes_in_any_markdown_file():
    hits = [path for path in iter_repo_files() if path.suffix == ".md" and "—" in (read_text(path) or "")]
    assert not hits, f"em dashes found in: {hits}"


def test_documentation_names_no_machine_specific_drive_or_user_path():
    pattern = re.compile(r"\b[E-WY-Z]:[\\/](?!<)|[A-Za-z]:[\\/]Users[\\/](?!<)")
    hits = []
    for name in ("SKILL.md", "SETUP.md", "README.md", "CHANGELOG.md", "CONTRIBUTING.md", "docs/design-notes.md"):
        text = read_text(ROOT / name) or ""
        if pattern.search(text):
            hits.append(name)
    for path in sorted((ROOT / "references").glob("*.md")):
        if pattern.search(read_text(path) or ""):
            hits.append(f"references/{path.name}")
    assert not hits, f"machine-specific paths in: {hits}"


def test_the_hygiene_scan_covers_the_new_references_and_data_files():
    scanned = {path.relative_to(ROOT).as_posix() for path in iter_repo_files()}
    for name in REQUIRED_SCANNED:
        assert name in scanned, f"{name} is not covered by the hygiene scan"


def test_denylist_mechanism_flags_a_term_in_any_scanned_file(monkeypatch):
    monkeypatch.setenv(DENYLIST_ENV, "zz-canary-term")
    monkeypatch.setenv(DENYLIST_REGEX_ENV, "")
    pattern = load_denylist()
    assert pattern is not None
    assert pattern.search("a line with ZZ-CANARY-TERM inside")
    assert not pattern.search("a clean line")


def test_denylist_gate_is_active_when_a_local_file_exists():
    if not LOCAL_DENYLIST.is_file():
        pytest.skip("no local deny-list on this machine")
    assert load_denylist() is not None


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
    assert "config/catalog.local.json" not in tracked
    assert "data/repos.json" not in tracked
    assert "hygiene.local.toml" not in tracked
    assert {f for f in tracked if f.startswith("data/")} <= {"data/repos.example.json", "data/.gitkeep"}
    assert "config/maintenance.example.json" in tracked


def test_local_runtime_files_are_gitignored():
    for name in ("config/maintenance.json", "config/catalog.local.json", "data/repos.json", "hygiene.local.toml"):
        result = subprocess.run(
            ["git", "-C", str(ROOT), "check-ignore", "-q", name],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode == 128:
            pytest.skip("not a git repository")
        assert result.returncode == 0, f"{name} must be gitignored"
    for name in ("data/repos.example.json", "config/maintenance.example.json"):
        result = subprocess.run(
            ["git", "-C", str(ROOT), "check-ignore", "-q", name],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 1, f"{name} must not be gitignored"
