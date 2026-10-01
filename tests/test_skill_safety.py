from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKILL = ROOT / "SKILL.md"
REFERENCES = ROOT / "references"

FORBIDDEN_IN_PROCEDURES = [
    re.compile(r"git clean -[a-z]*x", re.IGNORECASE),
    re.compile(r"reflog expire --expire"),
    re.compile(r"git branch -D\b"),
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
    for scope in ("projects", "system", "onedrive", "registry", "organize", "update-tools"):
        row = next(line for line in text.splitlines() if line.startswith(f"| `{scope}` |"))
        assert row.rstrip().endswith("| no |"), scope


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
    assert "git clean -nd" in text
    assert "pyright-envs.toml" in text


def test_no_em_dashes_in_router_or_references():
    for path in [SKILL, *reference_files()]:
        assert "\u2014" not in path.read_text(encoding="utf-8"), path.name
