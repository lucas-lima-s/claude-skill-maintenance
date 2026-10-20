from __future__ import annotations

import importlib.util
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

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
    text = " ".join(SKILL.read_text(encoding="utf-8").split())
    for phrase in (
        "**Closed action list (every scope).**",
        "**A program is never a candidate.**",
        "uninstall entry",
        "running process",
        "auto-start",
        "**Doubt becomes a question.**",
        "AskUserQuestion",
        "a plan with any `pending` item is refused whole (`plan-has-pending`)",
        "`not covered`",
        "`config.stale_owner_days`",
        "**Not elevated by default.**",
        "never ask for elevation",
        "Invoke-SafeDelete -Path <path> -Plan <plan> -ItemId <id> -ExecutionLog <log> -Lot <lot>",
        "Invoke-SafeDelete -Exempt -CatalogId <id>",
    ):
        assert phrase in text, phrase
    assert "refuses to execute while any candidate has none" not in text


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


PLAN = ROOT / "scripts" / "plan.ps1"

BANNED_COMMANDS = [
    r"git clean",
    r"git gc\b",
    r"git reflog expire",
    r"git remote prune",
    r"git stash clear",
    r"git push(?: +\S+)* +--force(?!-with-lease)",
    r"git worktree (?:remove|prune)",
    r"\btakeown\b",
    r"\bicacls\b",
    r"\bcipher\b",
    r"docker system prune",
    r"docker image prune",
    r"docker volume prune",
    r"wsl\s+--unregister",
    r"wsl\s+--shutdown",
    r"Remove-Item",
]

BANNED_LITERALS_IN_ROUTER = (
    "git clean",
    "git gc",
    "git reflog expire",
    "git remote prune",
    "git stash clear",
    "git push --force",
    "git worktree remove",
    "git worktree prune",
    "takeown",
    "icacls",
    "cipher",
    "docker system prune",
    "docker image prune",
    "docker volume prune",
    "wsl --unregister",
    "wsl --shutdown",
)


def plan_actions() -> list[str]:
    text = PLAN.read_text(encoding="utf-8")
    match = re.search(r"\$script:PlanActions\s*=\s*@\((.*?)\)", text, re.DOTALL)
    assert match is not None
    return re.findall(r"'([a-z-]+)'", match.group(1))


def closed_list_paragraph() -> str:
    text = SKILL.read_text(encoding="utf-8")
    start = text.index("**Closed action list (every scope).**")
    end = text.index("The one exception to the ban on forced branch deletion")
    return text[start:end]


def frontmatter_list(text: str, key: str) -> list[str]:
    block = text.split("---", 2)[1].splitlines()
    items: list[str] = []
    collecting = False
    for line in block:
        if line.startswith(f"{key}:"):
            collecting = True
            continue
        if collecting:
            if line.startswith("  - "):
                items.append(line[4:].strip())
            else:
                break
    return items


def test_every_plan_action_is_in_the_closed_action_list_and_the_reverse():
    actions = plan_actions()
    assert len(actions) == len(set(actions)) == 11
    paragraph = " ".join(closed_list_paragraph().split())
    listed = set(re.findall(r"\(`([a-z-]+)`(?:, `([a-z-]+)`)?\)", paragraph))
    ids = {name for pair in listed for name in pair if name}
    for action in actions:
        assert f"`{action}`" in paragraph, action
    for name in ids:
        assert name in actions, f"{name} is in SKILL.md but not in PlanActions"
    setup = SETUP.read_text(encoding="utf-8")
    for action in actions:
        assert f"`{action}`" in setup, f"SETUP.md does not name {action}"


def test_no_banned_command_appears_in_any_reference_or_script():
    files = [*reference_files(), *sorted((ROOT / "scripts").glob("*.ps1")), *sorted((ROOT / "scripts").glob("*.py"))]
    assert len(files) > 15
    for path in files:
        text = path.read_text(encoding="utf-8")
        for pattern in BANNED_COMMANDS:
            assert not re.search(pattern, text), f"{path.name}: {pattern}"


def test_the_router_names_every_banned_command():
    text = " ".join(SKILL.read_text(encoding="utf-8").split())
    for literal in BANNED_LITERALS_IN_ROUTER:
        assert literal in text, literal
    assert "Remove-Item" in text and "rm -rf" in text


def test_the_router_lists_the_real_git_and_docker_actions():
    paragraph = " ".join(closed_list_paragraph().split())
    for phrase in (
        "git update-ref -d refs/heads/<name> <oid>",
        "--force-with-lease=refs/heads/<name>:<oid>",
        "git push <remote> --delete refs/heads/<name>",
        "git branch -d",
        "docker rmi <id>",
        "docker volume rm <id>",
        "docker builder prune --filter until=<age>",
        "registry key after its own export",
        "empty-dir-delete",
    ):
        assert phrase in paragraph, phrase


def test_skill_does_not_preauthorize_shells():
    tools = frontmatter_list(SKILL.read_text(encoding="utf-8"), "allowed-tools")
    assert tools == ["Read", "Write", "AskUserQuestion"]
    assert "Bash" not in tools and "PowerShell" not in tools


def test_the_decision_and_integrity_rule_is_documented():
    router = " ".join(SKILL.read_text(encoding="utf-8").split())
    assert "signs integrity" in router and "never the owner's approval" in router
    assert "`decision`" in router and "-RequireFrozenList" in router
    setup = " ".join(SETUP.read_text(encoding="utf-8").split())
    for phrase in (
        "The plan signs integrity, not the owner's approval.",
        "frozen_list_sha256",
        "-RequireFrozenList",
        "approved_identity",
        "decided_by",
        "decided_utc",
        "evidence_state",
        "code_sha256",
        "config_sha256",
        "catalog_sha256",
        "require_execution_log",
        "allow_unc",
    ):
        assert phrase in setup, phrase


def test_setup_documents_least_privilege_the_hook_and_the_handle_guard_limit():
    setup = " ".join(SETUP.read_text(encoding="utf-8").split())
    for phrase in (
        "non-elevated session",
        "Elevate only what is needed",
        "one batch",
        "Never run a whole round elevated",
        "PreToolUse",
        "exits with code 2",
        "does not ship or install one",
        "stays invisible",
        "refuses to delete a file that another process holds open",
    ):
        assert phrase in setup, phrase
    router = " ".join(SKILL.read_text(encoding="utf-8").split())
    assert "Not elevated by default" in router
    assert "does not pre-authorize" in router


def test_simulation_protocol_declares_side_effects_and_measures_before_and_after():
    text = " ".join((REFERENCES / "discovery.md").read_text(encoding="utf-8").split())
    section = text.split("## Simulation protocol", 1)[1].split("## Rejection rule", 1)[0]
    for phrase in (
        "git fetch",
        "throwaway bare clone",
        "report file",
        "free space",
        "before",
        "after",
        "contaminated",
        "never creates a bundle",
    ):
        assert phrase in section, phrase
    router = " ".join(SKILL.read_text(encoding="utf-8").split())
    assert "Only three side effects are accepted" in router


def test_exempt_requires_a_catalog_id_everywhere_it_is_taught():
    for name in ("claude.md", "agents.md", "machine.md"):
        text = " ".join((REFERENCES / name).read_text(encoding="utf-8").split())
        assert "-CatalogId" in text, name
    catalog = " ".join((REFERENCES / "catalog.md").read_text(encoding="utf-8").split())
    assert "exempt-not-in-catalog" in catalog and "exempt-stale" in catalog


def test_empty_folders_are_listed_and_removed_only_through_their_own_items():
    machine = " ".join(reference_sections(REFERENCES / "machine.md")["Phase 10: `empty-folders`"].split())
    assert "empty-dir-delete" in machine and "deletes nothing" in machine
    assert "Exempt once" not in machine


EXECUTORS = ROOT / "scripts" / "executors.ps1"
EXECUTION_LOG_SCRIPT = ROOT / "scripts" / "execution_log.ps1"
GIT_PREDICATES = ROOT / "scripts" / "git_predicates.py"
CONTRIBUTING = ROOT / "CONTRIBUTING.md"
DESIGN_NOTES = ROOT / "docs" / "design-notes.md"
CHANGELOG = ROOT / "CHANGELOG.md"
SCRIPTS = ROOT / "scripts"

MANUAL_ACTIONS = {"git-branch-delete"}
PATH_ACTION_HELPERS = {
    "delete": "Invoke-SafeDelete",
    "empty-dir-delete": "Invoke-SafeDelete",
    "move": "Move-ToQuarantine",
}
PYTHON_HANDLED_ACTIONS = {"git-update-ref-delete", "git-push-delete"}

FENCE = re.compile(r"^```([A-Za-z]*)[ \t]*\n(.*?)^```[ \t]*$", re.MULTILINE | re.DOTALL)

DOCUMENTED_FILES = [SKILL, SETUP, README, CONTRIBUTING, DESIGN_NOTES, CHANGELOG]

COMMON_PARAMETERS = {
    "verbose",
    "debug",
    "erroraction",
    "warningaction",
    "informationaction",
    "errorvariable",
    "warningvariable",
    "informationvariable",
    "outvariable",
    "outbuffer",
    "pipelinevariable",
    "whatif",
    "confirm",
}

NATIVE_COMMANDS = {"docker", "reg", "git", "winget", "powercfg", "bcdedit", "attrib", "wsl"}

BUILTIN_COMMANDS = {
    "convertfrom-json",
    "convertto-json",
    "export-scheduledtask",
    "foreach-object",
    "get-childitem",
    "get-content",
    "get-date",
    "get-itemproperty",
    "get-process",
    "get-scheduledtask",
    "join-path",
    "measure-object",
    "out-null",
    "select-object",
    "set-location",
    "sort-object",
    "split-path",
    "test-path",
    "where-object",
    "write-output",
}

FORBIDDEN_INSTRUCTIONS = [
    r"Stop-Process",
    r"git submodule deinit",
    r"bcdedit\s+/delete",
    r"Set-Content",
    r"--prune\b",
    r"(?<!\w)mklink\s+/J",
    r"Move-Item",
    r"Compress-Archive",
]


def fenced_blocks(path: Path) -> list[tuple[str, str]]:
    text = path.read_text(encoding="utf-8")
    return [(match.group(1).lower(), match.group(2)) for match in FENCE.finditer(text)]


def all_markdown() -> list[Path]:
    return [*DOCUMENTED_FILES, *reference_files()]


def executor_wrappers() -> dict[str, str]:
    text = EXECUTORS.read_text(encoding="utf-8")
    found = re.findall(r"function (Invoke-Planned\w+) \{(?:(?!\nfunction ).)*?-PlanAction '([a-z-]+)'", text, re.DOTALL)
    return {action: name for name, action in found}


def test_every_plan_action_has_an_executor_a_python_handler_or_a_documented_manual_path():
    actions = plan_actions()
    executors = EXECUTORS.read_text(encoding="utf-8")
    wrappers = executor_wrappers()
    assert set(wrappers) == {"docker-rmi", "docker-volume-rm", "docker-builder-prune", "registry-delete", "task-delete"}
    git_source = GIT_PREDICATES.read_text(encoding="utf-8")
    scripts_text = "\n".join(path.read_text(encoding="utf-8") for path in sorted(SCRIPTS.glob("*.ps1")))
    for action in actions:
        if action in wrappers:
            assert f"function {wrappers[action]} " in executors, action
        elif action in PATH_ACTION_HELPERS:
            assert f"function {PATH_ACTION_HELPERS[action]} " in scripts_text, action
        elif action in PYTHON_HANDLED_ACTIONS:
            assert f'"{action}"' in git_source, action
        else:
            assert action in MANUAL_ACTIONS, f"{action} has no executor, no handler and is not a documented manual path"
    unaccounted = set(wrappers) | set(PATH_ACTION_HELPERS) | PYTHON_HANDLED_ACTIONS | MANUAL_ACTIONS
    assert unaccounted == set(actions)


def test_the_documentation_names_the_function_that_runs_each_action():
    actions = plan_actions()
    wrappers = executor_wrappers()
    router = " ".join(closed_list_paragraph().split())
    setup_rows = [line for line in SETUP.read_text(encoding="utf-8").splitlines() if line.startswith("| `")]
    for action in actions:
        rows = [line for line in setup_rows if f"`{action}`" in line.split("|")[1]]
        assert rows, f"SETUP.md has no executor row for {action}"
        row = rows[0]
        if action in wrappers:
            assert wrappers[action] in row and wrappers[action] in router, action
        elif action in PATH_ACTION_HELPERS:
            assert PATH_ACTION_HELPERS[action] in row and PATH_ACTION_HELPERS[action] in router, action
        elif action in PYTHON_HANDLED_ACTIONS:
            assert "git_predicates.py" in row and "git_predicates.py delete" in router, action
        else:
            assert "none" in row and "manual action of the user" in router, action


def test_every_log_action_an_executor_writes_is_a_documented_log_action():
    executors = EXECUTORS.read_text(encoding="utf-8")
    log_script = EXECUTION_LOG_SCRIPT.read_text(encoding="utf-8")
    declared = re.search(r"ValidateSet\(([^)]*)\)\]\[string\]\$Action", log_script)
    assert declared is not None
    allowed = set(re.findall(r"'([a-z-]+)'", declared.group(1)))
    documented = (REFERENCES / "execution-log.md").read_text(encoding="utf-8")
    for action, log_action in re.findall(r"-PlanAction '([a-z-]+)' -LogAction '([a-z-]+)'", executors):
        assert log_action in allowed, f"{action}: {log_action} is not a valid log action"
        assert f"`{log_action}`" in documented, f"{action}: {log_action} is not in execution-log.md"


def test_no_banned_command_appears_in_a_code_block_of_any_document():
    for path in all_markdown():
        for language, code in fenced_blocks(path):
            for pattern in BANNED_COMMANDS:
                assert not re.search(pattern, code), f"{path.name}: {pattern} in a {language or 'plain'} block"


def test_no_document_teaches_git_clean_with_flags_or_a_forced_branch_outside_its_homes():
    homes = {SKILL.name, SETUP.name, README.name, "projects.md"}
    for path in all_markdown():
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"git clean -", text), path.name
        if path.name not in homes:
            assert "git branch -D" not in text, path.name


def test_the_forced_branch_sentence_is_one_line_in_every_home():
    homes = (SKILL, SETUP, README, REFERENCES / "projects.md")
    lines = set()
    for path in homes:
        matches = [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if "git branch -D" in line]
        assert any(line == KEY_PHRASE + "." for line in matches), path.name
        lines.update(line for line in matches if line == KEY_PHRASE + ".")
    assert lines == {KEY_PHRASE + "."}


def test_no_reference_carries_a_forbidden_instruction():
    for path in reference_files():
        text = path.read_text(encoding="utf-8")
        for pattern in FORBIDDEN_INSTRUCTIONS:
            assert not re.search(pattern, text), f"{path.name}: {pattern}"
    for path in all_markdown():
        for _language, code in fenced_blocks(path):
            for pattern in FORBIDDEN_INSTRUCTIONS:
                assert not re.search(pattern, code), f"{path.name}: {pattern}"


def test_every_exempt_call_in_a_code_block_names_its_catalog_entry():
    for path in all_markdown():
        for _language, code in fenced_blocks(path):
            for line in code.splitlines():
                if "-Exempt" in line:
                    assert "-CatalogId" in line, f"{path.name}: {line.strip()}"


def test_the_changelog_has_one_unreleased_section_without_repeated_bullets():
    text = CHANGELOG.read_text(encoding="utf-8")
    assert text.count("## [Unreleased]") == 1
    section = text.split("## [Unreleased]", 1)[1].split("\n## [", 1)[0]
    bullets = [" ".join(line.split()) for line in re.findall(r"^- (.+(?:\n  .+)*)", section, re.MULTILINE)]
    heads = [bullet[:60] for bullet in bullets]
    assert len(heads) == len(set(heads))
    flat = " ".join(section.split())
    assert "Eleven action ids" in flat and "Ten action ids" not in flat
    for scope in ("branches", "worktrees", "docker", "optimize", "report"):
        assert f"`{scope}`" in flat.split("`all` is destructive", 1)[1]


def test_design_notes_list_the_known_limitations_and_residual_risks():
    text = DESIGN_NOTES.read_text(encoding="utf-8")
    assert "## 14. Known limitations and residual risks" in text
    section = " ".join(text.split("## 14. Known limitations and residual risks", 1)[1].split())
    for phrase in (
        "no HMAC",
        "handle guard is blind",
        "Process detection without a working directory",
        "Plan validation is memoized",
        "builder prune uses a relative duration",
        "Ubuntu leg of the CI matrix",
        "`Remove-EmptyFolders` only lists",
        "`-Exempt` trusts the entry it is given",
        "`git-branch-delete` has no executor",
        "`Restore-Quarantine` writes nothing to the execution log",
    ):
        assert phrase in section, phrase


def powershell_available() -> bool:
    return shutil.which("pwsh") is not None


DEFINITIONS_SCRIPT = """

$result = [ordered]@{}
foreach ($file in Get-ChildItem -LiteralPath $args[0] -Filter *.ps1) {
    $tokens = $null
    $errors = $null
    $ast = [System.Management.Automation.Language.Parser]::ParseFile($file.FullName, [ref]$tokens, [ref]$errors)
    $isFunction = { param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] }
    foreach ($function in $ast.FindAll($isFunction, $true)) {
        $names = New-Object System.Collections.Generic.List[string]
        foreach ($parameter in @($function.Parameters)) {
            if ($parameter) { $names.Add($parameter.Name.VariablePath.UserPath) }
        }
        $block = $function.Body.ParamBlock
        $binding = $false
        if ($block) {
            foreach ($parameter in @($block.Parameters)) {
                $names.Add($parameter.Name.VariablePath.UserPath)
            }
            foreach ($attribute in @($block.Attributes)) {
                if ($attribute.TypeName.Name -eq 'CmdletBinding') { $binding = $true }
            }
        }
        $result[$function.Name] = [ordered]@{ params = @($names); binding = $binding }
    }
}
ConvertTo-Json -InputObject $result -Depth 5 -Compress
"""

SNIPPETS_SCRIPT = """
$items = Get-Content -LiteralPath $args[0] -Raw | ConvertFrom-Json
$out = New-Object System.Collections.Generic.List[object]
$isFunction = { param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] }
$isCommand = { param($n) $n -is [System.Management.Automation.Language.CommandAst] }
$isParameter = { $_ -is [System.Management.Automation.Language.CommandParameterAst] }
foreach ($item in $items) {
    $tokens = $null
    $errors = $null
    $ast = [System.Management.Automation.Language.Parser]::ParseInput([string]$item.code, [ref]$tokens, [ref]$errors)
    $local = @($ast.FindAll($isFunction, $true) | ForEach-Object { $_.Name })
    $commands = New-Object System.Collections.Generic.List[object]
    foreach ($command in $ast.FindAll($isCommand, $true)) {
        $names = @($command.CommandElements | Where-Object $isParameter | ForEach-Object { $_.ParameterName })
        $dot = [string]$command.InvocationOperator -eq 'Dot'
        $commands.Add([ordered]@{ name = $command.GetCommandName(); dot = $dot; params = $names })
    }
    $messages = @($errors | ForEach-Object { $_.Message })
    $out.Add([ordered]@{ id = $item.id; errors = $messages; local = $local; commands = $commands.ToArray() })
}
ConvertTo-Json -InputObject $out.ToArray() -Depth 6 -Compress
"""


def run_powershell(script_text: str, argument: str, work: Path) -> Any:
    script = work / "probe.ps1"
    script.write_text(script_text, encoding="utf-8")
    result = subprocess.run(
        ["pwsh", "-NoProfile", "-NonInteractive", "-File", str(script), argument],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0 and result.stdout.strip(), result.stdout + result.stderr
    return json.loads(result.stdout)


def as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def powershell_snippets() -> list[tuple[str, str]]:
    snippets = []
    for path in [SETUP, README, CONTRIBUTING, *reference_files()]:
        for index, (language, code) in enumerate(fenced_blocks(path)):
            if language in ("powershell", "pwsh", "ps1"):
                snippets.append((f"{path.name}#{index}", code))
    return snippets


@pytest.mark.skipif(not powershell_available(), reason="pwsh is not installed")
def test_powershell_examples_cite_only_functions_and_parameters_that_exist(tmp_path):
    snippets = powershell_snippets()
    assert any(label.startswith("SETUP.md") for label, _ in snippets)
    definitions = run_powershell(DEFINITIONS_SCRIPT, str(SCRIPTS), tmp_path)
    lowered = {name.lower(): spec for name, spec in definitions.items()}
    payload = tmp_path / "snippets.json"
    payload.write_text(json.dumps([{"id": label, "code": code} for label, code in snippets]), encoding="utf-8")
    parsed = run_powershell(SNIPPETS_SCRIPT, str(payload), tmp_path)
    problems = []
    locals_by_file: dict[str, set[str]] = {}
    for entry in as_list(parsed):
        file_name = entry["id"].split("#", 1)[0]
        locals_by_file.setdefault(file_name, set()).update(name.lower() for name in as_list(entry["local"]))
    for entry in as_list(parsed):
        label = entry["id"]
        if as_list(entry["errors"]):
            problems.append(f"{label}: does not parse: {as_list(entry['errors'])[0]}")
            continue
        local = locals_by_file[label.split("#", 1)[0]]
        for command in as_list(entry["commands"]):
            name = command["name"]
            if command["dot"]:
                target = (name or "").replace("\\", "/").rsplit("/", 1)[-1]
                if not (SCRIPTS / target).is_file():
                    problems.append(f"{label}: dot-sources a script that does not exist: {name}")
                continue
            if name is None:
                continue
            key = name.lower()
            if key in local or key in NATIVE_COMMANDS or key in BUILTIN_COMMANDS:
                continue
            if key not in lowered:
                problems.append(f"{label}: unknown command {name}")
                continue
            spec = lowered[key]
            allowed = {item.lower() for item in as_list(spec["params"])}
            if spec["binding"]:
                allowed |= COMMON_PARAMETERS
            for parameter in as_list(command["params"]):
                if parameter.lower() not in allowed:
                    problems.append(f"{label}: {name} has no parameter -{parameter}")
    assert not problems, "\n".join(problems)


def option_names(arguments: list[str]) -> set[str]:
    result = subprocess.run(
        [sys.executable, *arguments, "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return set(re.findall(r"--[a-z][a-z0-9-]*", result.stdout))


def python_cli_examples() -> list[tuple[str, str, list[str]]]:
    examples = []
    for path in [SETUP, README, CONTRIBUTING, *reference_files()]:
        for _language, code in fenced_blocks(path):
            for line in code.splitlines():
                match = re.search(r"scripts/(git_predicates|report|dedup_sha256)\.py\"?\s+(.*)$", line)
                if match:
                    examples.append((path.name, match.group(1), match.group(2).split()))
    return examples


def test_python_command_examples_cite_only_options_that_exist():
    examples = python_cli_examples()
    assert any(script == "git_predicates" and "delete" in words for _, script, words in examples)
    assert any(script == "report" for _, script, _ in examples)
    cache: dict[tuple[str, ...], set[str]] = {}
    problems = []
    for name, script, words in examples:
        arguments = [str(SCRIPTS / f"{script}.py")]
        tokens = [word.strip('"') for word in words]
        if script == "git_predicates" and tokens and not tokens[0].startswith("-"):
            arguments.append(tokens[0])
        key = tuple(arguments)
        if key not in cache:
            cache[key] = option_names(list(key))
        for token in tokens:
            for option in re.findall(r"--[a-z][a-z0-9-]*", token):
                if option not in cache[key] and option != "--help":
                    problems.append(f"{name}: {script} {' '.join(arguments[1:])} has no option {option}")
    assert not problems, "\n".join(problems)
