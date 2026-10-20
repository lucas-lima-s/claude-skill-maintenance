from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
SKILL = ROOT / "SKILL.md"
SETUP = ROOT / "SETUP.md"
README = ROOT / "README.md"
REFERENCES = ROOT / "references"

_spec = importlib.util.spec_from_file_location("maintenance_report_scopes", ROOT / "scripts" / "report.py")
assert _spec is not None and _spec.loader is not None
report = importlib.util.module_from_spec(_spec)
sys.modules["maintenance_report_scopes"] = report
_spec.loader.exec_module(report)

KEY_PHRASE = (
    "git branch -D is allowed only in the squash-merge section of projects.md, "
    "after a verified git bundle, rules 1 to 3 and the R rule"
)

CLOSED_LIST_FORBIDDEN = [
    r"git clean",
    r"git gc\b",
    r"git reflog expire",
    r"git remote prune",
    r"\btakeown\b",
    r"\bicacls\b",
    r"\bcipher\b",
    r"docker system prune",
    r"docker image prune",
    r"docker volume prune",
    r"wsl\s+--unregister",
    r"wsl\s+--shutdown",
]

RAW_DELETE_FORBIDDEN = [
    r"\brm\s+-[a-zA-Z]*[rf]",
    r"(?<![-\w])-delete\b",
    r"Remove-Item",
    r"\bxargs\b",
]

EXPECTED_NOT_IN_ALL = (
    "projects",
    "branches",
    "worktrees",
    "docker",
    "system",
    "onedrive",
    "registry",
    "organize",
    "update-tools",
    "optimize",
    "report",
)

FORBIDDEN_IN_PROCEDURES = [
    re.compile(r"git clean -[a-z]*x", re.IGNORECASE),
    re.compile(r"reflog expire --expire"),
    re.compile(r"xargs -r git branch"),
    re.compile(r"git gc --aggressive --prune=now"),
    re.compile(r"git stash -u"),
    re.compile(r"winget upgrade --all"),
    re.compile(r"find ~/\.claude/skills -type d"),
]


def reference_files() -> list[Path]:
    return sorted(REFERENCES.glob("*.md"))


def frontmatter(text: str) -> dict[str, str]:
    block = text.split("---", 2)[1]
    fields = {}
    for line in block.splitlines():
        if ":" in line and not line.startswith(" "):
            key, value = line.split(":", 1)
            fields[key.strip()] = value.strip()
    return fields


def test_skill_md_is_a_short_router():
    lines = SKILL.read_text(encoding="utf-8").splitlines()
    assert len(lines) <= 200


def test_description_fits_listing_budget():
    description = frontmatter(SKILL.read_text(encoding="utf-8"))["description"]
    assert len(description) <= 300


def test_every_reference_in_skill_md_exists():
    text = SKILL.read_text(encoding="utf-8")
    for name in set(re.findall(r"references/([a-z-]+\.md)", text)):
        assert (REFERENCES / name).is_file(), name


def test_procedures_contain_no_destructive_defaults():
    for path in reference_files():
        text = path.read_text(encoding="utf-8")
        for pattern in FORBIDDEN_IN_PROCEDURES:
            assert not pattern.search(text), f"{path.name}: {pattern.pattern}"


def test_no_argument_run_asks_instead_of_running():
    text = SKILL.read_text(encoding="utf-8")
    assert "**No argument, or a vague request**" in text
    assert "run nothing" in text
    for scope in EXPECTED_NOT_IN_ALL:
        row = next(line for line in text.splitlines() if line.startswith(f"| `{scope}` |"))
        assert row.rstrip().endswith("| no |"), scope
    for scope in ("appdata", "app-residue"):
        row = next(line for line in text.splitlines() if line.startswith(f"| `{scope}` |"))
        assert row.rstrip().endswith("| yes |"), scope
    all_bullet = text.split("- **`all` / `full`:**", 1)[1].split("- **`report`:**", 1)[0]
    for scope in EXPECTED_NOT_IN_ALL:
        assert f"`{scope}`" in all_bullet, scope


def test_skills_root_is_report_only_and_link_safe():
    text = (REFERENCES / "claude.md").read_text(encoding="utf-8")
    section = text.split("## 2.4", 1)[1].split("## 2.5", 1)[0]
    assert "skills_sync.py" in section
    assert "--apply" in section
    assert "synced/" in section
    assert '[IO.Directory]::Delete("<path>", $false)' in section


def test_projects_scope_skips_worktrees_and_keeps_unmerged_branches():
    text = (REFERENCES / "projects.md").read_text(encoding="utf-8")
    assert "Linked worktrees are skipped" in text
    assert "git branch --merged <target>" in text
    assert "git branch -d <name>" in text
    assert "git clean" not in text
    assert "pyright-envs.toml" in text


def test_no_em_dashes_in_router_or_references():
    for path in [SKILL, *reference_files()]:
        assert "\u2014" not in path.read_text(encoding="utf-8"), path.name


def reference_sections(path: Path) -> dict[str, str]:
    parts = re.split(r"^## ", path.read_text(encoding="utf-8"), flags=re.MULTILINE)
    return {part.splitlines()[0]: part for part in parts[1:]}


def squash_section() -> str:
    sections = reference_sections(REFERENCES / "projects.md")
    return next(body for title, body in sections.items() if title.startswith("Step 5b"))


def scope_table() -> dict[str, dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    for line in SKILL.read_text(encoding="utf-8").splitlines():
        match = re.match(r"^\| `([a-z-]+)` \| (.*?) \| (.*?) \| (yes|no) \|$", line)
        if not match:
            continue
        name, aliases, reference, in_all = match.groups()
        rows[name] = {
            "aliases": re.findall(r"`([^`]+)`", aliases),
            "references": re.findall(r"references/([a-z-]+\.md)", reference),
            "in_all": in_all == "yes",
        }
    return rows


def test_closed_action_list_is_absent_from_every_reference():
    for path in reference_files():
        text = path.read_text(encoding="utf-8")
        for pattern in CLOSED_LIST_FORBIDDEN:
            assert not re.search(pattern, text), f"{path.name}: {pattern}"


def test_raw_deletion_commands_are_absent_from_every_reference():
    for path in reference_files():
        text = path.read_text(encoding="utf-8")
        for pattern in RAW_DELETE_FORBIDDEN:
            assert not re.search(pattern, text), f"{path.name}: {pattern}"


def test_only_the_builder_prune_with_an_age_filter_survives_the_ban_on_prune():
    docker = (REFERENCES / "docker.md").read_text(encoding="utf-8")
    assert re.search(r"docker builder prune --filter until=", docker)
    assert "docker system df" in docker
    for path in reference_files():
        text = path.read_text(encoding="utf-8")
        for match in re.finditer(r"docker\s+\w+\s+prune", text):
            assert match.group(0).split()[1] == "builder", f"{path.name}: {match.group(0)}"
        if path.name not in ("docker.md", "machine.md"):
            assert "builder prune" not in text, path.name


def test_dash_d_is_allowed_only_in_the_squash_section_and_is_locked():
    squash = squash_section()
    for required in ("git cherry", "git bundle", "R rule", "update-ref -d", KEY_PHRASE):
        assert required in squash, required
    assert squash.index("git bundle") < squash.index("update-ref -d")
    projects = (REFERENCES / "projects.md").read_text(encoding="utf-8")
    assert projects.count("git branch -D") == squash.count("git branch -D") >= 1
    for path in reference_files():
        if path.name != "projects.md":
            assert "git branch -D" not in path.read_text(encoding="utf-8"), path.name


def test_the_key_phrase_is_identical_in_skill_setup_and_readme():
    for path in (SKILL, SETUP, README):
        text = path.read_text(encoding="utf-8")
        assert text.count(KEY_PHRASE) == 1, path.name
        assert text.count("git branch -D") == 1, path.name
        assert any(line.strip() == KEY_PHRASE + "." for line in text.splitlines()), path.name
    assert any(
        line.strip() == KEY_PHRASE + "."
        for line in (REFERENCES / "projects.md").read_text(encoding="utf-8").splitlines()
    )


def test_fetch_does_not_prune():
    text = (REFERENCES / "projects.md").read_text(encoding="utf-8")
    assert "git fetch --all" not in text
    assert not re.search(r"git fetch[^\n]*--prune", text)
    assert "`git fetch`, with no prune option" in text


def test_router_carries_the_new_safety_rules():
    text = SKILL.read_text(encoding="utf-8")
    for phrase in (
        "**Closed action list (every scope).**",
        "**A program is never a candidate.**",
        "uninstall entry",
        "running process",
        "auto-start",
        "**Doubt becomes a question.**",
        "AskUserQuestion",
        "refuses to execute while any candidate has none",
        "`not covered`",
        "`config.stale_owner_days`",
        "Invoke-SafeDelete -Plan <plan> -ItemId <id>",
    ):
        assert phrase in text, phrase


def test_scope_matrix_names_aliases_and_references_are_closed_and_consistent():
    table = scope_table()
    assert set(report.SCOPES) <= set(table)
    seen: dict[str, str] = {}
    for name, row in table.items():
        for token in [name, *row["aliases"]]:
            assert token == token.lower(), token
            assert token not in seen, f"{token} is used by {seen[token]} and {name}"
            seen[token] = name
        assert row["references"], name
        for reference in row["references"]:
            assert (REFERENCES / reference).is_file(), f"{name}: {reference}"
    for scope in report.SCOPES:
        assert report.canonical_scope(scope) == scope, scope
        for alias in table[scope]["aliases"]:
            assert report.canonical_scope(alias) == scope, f"{scope}: {alias}"
    for alias, scope in report.SCOPE_ALIASES.items():
        assert alias in table[scope]["aliases"], f"{alias} is accepted by report.py but not listed for {scope}"


def test_scope_matrix_has_the_new_scopes_with_the_agreed_aliases():
    table = scope_table()
    expected = {
        "appdata": ["app"],
        "app-residue": ["residue", "app-cache"],
        "docker": ["containers"],
        "report": ["dry-run", "survey"],
        "worktrees": ["worktree"],
        "branches": ["branch"],
        "optimize": ["optimise", "trim"],
    }
    for scope, aliases in expected.items():
        assert table[scope]["aliases"] == aliases, scope
    assert table["docker"]["in_all"] is False
    assert table["optimize"]["in_all"] is False
    assert table["report"]["in_all"] is False


def test_unavailable_docker_and_missing_admin_are_not_covered_never_empty():
    matrix = report.build_coverage(
        {
            "docker_available": False,
            "admin": False,
            "partial_scopes": set(),
            "scopes_run": set(report.SCOPES),
        }
    )
    state = {row["scope"]: row["state"] for row in matrix}
    assert state["docker"] == "not covered"
    assert state["optimize"] == "not covered"
    assert state["report"] == "covered"
    full = report.build_coverage(
        {"docker_available": True, "admin": True, "partial_scopes": set(), "scopes_run": set(report.SCOPES)}
    )
    assert all(row["state"] == "covered" for row in full)
    nothing_ran = report.build_coverage(
        {"docker_available": True, "admin": True, "partial_scopes": set(), "scopes_run": set()}
    )
    assert {row["scope"]: row["state"] for row in nothing_ran}["appdata"] == "not covered"


def test_docker_reference_never_collectively_prunes_and_works_by_identifier():
    text = (REFERENCES / "docker.md").read_text(encoding="utf-8")
    for phrase in (
        "docker rmi <id>",
        "docker volume rm <id>",
        "--profile '*' config --images",
        "minus the images of every container, stopped ones included",
        "config.docker_keep_images",
        "dump and a restore",
        "Optimize-VHD",
        "not covered (engine unavailable)",
        "database",
    ):
        assert phrase in text, phrase
    assert "docker rmi -f" not in text
    assert "never `--all` unless the user asks" in " ".join(text.split())


def test_optimize_reference_is_analyze_first_and_media_aware():
    text = (REFERENCES / "optimize.md").read_text(encoding="utf-8")
    for phrase in (
        "-Analyze",
        "-ReTrim",
        "-Defrag",
        "config.defrag_threshold_percent",
        "IsInRole",
        "elevated terminal",
        "Never defragment it",
        "only volumes that had a removal",
    ):
        assert phrase in " ".join(text.split()), phrase


def test_registry_phase_removes_one_exported_key_and_never_elevates():
    text = reference_sections(REFERENCES / "machine.md")["Phase 11: `registry`"]
    flat = " ".join(text.split())
    for phrase in (
        "one key at a time",
        "reg export",
        "reg delete",
        "Never touch system, driver or runtime keys",
        "never ask for elevation",
        "never take ownership",
    ):
        assert phrase.lower() in flat.lower(), phrase
