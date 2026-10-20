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


LOCAL_ONLY_KEYS = {"cold_storage_root"}


def test_example_parses_and_has_required_keys():
    config = load_config()
    documented = setup_documented_keys()
    assert set(config.keys()) == documented - LOCAL_ONLY_KEYS
    assert LOCAL_ONLY_KEYS <= documented


def test_no_machine_specific_defaults():
    config = load_config()
    assert config["spillover_drive"] is None
    assert "cold_storage_root" not in config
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
        "worktree_roots",
        "docker_keep_images",
    ):
        assert config[key] == [], f"{key} should be empty by default"
    assert config["drives"] == ["C", "D"]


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


def test_new_keys_have_explicit_agreed_defaults():
    config = load_config()
    assert config["stale_owner_days"] == 30
    assert config["scratch_max_age_days"] == 30
    assert config["live_session_guard"] == {"window_seconds": 900}
    assert config["catalog_path"] == "config/catalog.json"
    assert config["catalog_local_path"] == "config/catalog.local.json"
    assert config["defrag_threshold_percent"] == 10
    assert "cold_storage_root" not in config


def test_catalog_paths_are_relative_and_the_tracked_catalog_exists():
    config = load_config()
    for key in ("catalog_path", "catalog_local_path"):
        value = config[key]
        assert not Path(value).is_absolute() and ".." not in Path(value).parts, key
    assert (ROOT / config["catalog_path"]).is_file()
    assert config["catalog_path"] != config["catalog_local_path"]


def test_setup_documents_each_new_key_with_its_default():
    text = SETUP_PATH.read_text(encoding="utf-8")
    rows = {
        match.group(1): match.group(0)
        for match in re.finditer(r"^\|\s*`([a-z_]+)`\s*\|.*$", text.split("## 3.", 1)[0], re.MULTILINE)
    }
    expectations = {
        "worktree_roots": ".claude/worktrees",
        "live_session_guard": "900",
        "docker_keep_images": "never offered for removal",
        "stale_owner_days": "Defaults to `30`",
        "catalog_path": "config/catalog.json",
        "catalog_local_path": "config/catalog.local.json",
        "defrag_threshold_percent": "Defaults to `10`",
        "scratch_max_age_days": "Defaults to `30`",
    }
    for key, marker in expectations.items():
        assert marker in rows[key], key


def test_gitignore_keeps_local_data_out_and_only_the_example_in():
    lines = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    for entry in (
        "config/maintenance.json",
        "config/catalog.local.json",
        "hygiene.local.toml",
        "data/*",
        "data/repos.json",
        "!data/repos.example.json",
        "!data/.gitkeep",
        "!config/maintenance.example.json",
    ):
        assert entry in lines, entry
    example = json.loads((ROOT / "data" / "repos.example.json").read_text(encoding="utf-8"))
    assert set(example) == {"repos"}
    for item in example["repos"]:
        assert re.fullmatch(r"<[a-z-]+>", item), item
