from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config" / "maintenance.example.json"
SETUP_PATH = ROOT / "SETUP.md"
SKILL_PATH = ROOT / "SKILL.md"


def load_config() -> dict:
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def setup_documented_keys() -> set[str]:
    text = SETUP_PATH.read_text(encoding="utf-8")
    table_section = text.split("## 2. Configuration file", 1)[1]
    table_section = table_section.split("## 3.", 1)[0]
    return set(re.findall(r"\|\s*`([a-z_]+)`\s*\|", table_section))


def test_example_parses_and_has_required_keys():
    config = load_config()
    documented = setup_documented_keys()
    assert set(config.keys()) == documented


def test_no_machine_specific_defaults():
    config = load_config()
    assert config["spillover_drive"] is None
    assert config["cold_storage_root"] is None
    assert config["scratch_root"] is None
    assert config["target_branch"] is None
    assert config["secrets_check_command"] is None
    assert "secrets_file" not in config
    for key in (
        "repos",
        "protected_paths",
        "protected_patterns",
        "game_library_roots",
        "cloud_sync_roots",
        "skill_cache_paths",
        "temp_dir_globs",
        "tools",
        "repos_clean_excludes",
    ):
        assert config[key] == [], f"{key} should be empty by default"
    assert config["drives"] == ["C"]


def test_no_absolute_paths_in_values():
    config = load_config()
    pattern = re.compile(r"^[A-Za-z]:[\\/]")

    def walk(value):
        if isinstance(value, str):
            assert not pattern.match(value), f"absolute path leaked into config: {value!r}"
        elif isinstance(value, list):
            for item in value:
                walk(item)
        elif isinstance(value, dict):
            for item in value.values():
                walk(item)

    for value in config.values():
        walk(value)


def test_skill_md_references_every_config_key():
    config = load_config()
    skill_text = SKILL_PATH.read_text(encoding="utf-8")
    setup_text = SETUP_PATH.read_text(encoding="utf-8")
    combined = skill_text + setup_text
    for key in config:
        assert f"config.{key}" in combined or f"`{key}`" in combined, f"{key} is dead config"


def test_protected_branches_default_keeps_trunk_names():
    config = load_config()
    assert {"main", "master"} <= set(config["protected_branches"])
