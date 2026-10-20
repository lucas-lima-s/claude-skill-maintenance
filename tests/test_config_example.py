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
    assert config["require_execution_log"] is True
    assert config["in_use_guard"] is True
    assert config["in_use_max_pending"] == 64
    assert config["in_use_budget_seconds"] == 60
    assert config["in_use_cache_seconds"] == 60
    assert config["in_use_probe_max_files"] == 200
    assert config["snapshot_max_entries"] == 200000
    assert config["snapshot_budget_seconds"] == 600
    assert "cold_storage_root" not in config
    assert "allow_unc" not in config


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
        "require_execution_log": "Defaults to `true`",
        "in_use_guard": "Defaults to `true`",
        "in_use_max_pending": "Defaults to `64`",
        "in_use_budget_seconds": "Defaults to `60`",
        "in_use_cache_seconds": "Defaults to `60`",
        "in_use_probe_max_files": "Defaults to `200`",
        "snapshot_max_entries": "Defaults to `200000`",
        "snapshot_budget_seconds": "Defaults to `600`",
    }
    for key, marker in expectations.items():
        assert marker in rows[key], key


def test_the_example_matches_the_defaults_the_code_uses():
    helpers = (ROOT / "scripts" / "cleanup_helpers.ps1").read_text(encoding="utf-8")
    config = load_config()
    for variable, key in (
        ("InUseMaxPending", "in_use_max_pending"),
        ("InUseBudgetSeconds", "in_use_budget_seconds"),
        ("HandleSnapshotTtlSeconds", "in_use_cache_seconds"),
        ("InUseProbeMaxFiles", "in_use_probe_max_files"),
    ):
        match = re.search(rf"\$script:{variable}\s*=\s*(\d+)", helpers)
        assert match is not None, variable
        assert int(match.group(1)) == config[key], key
    plan = (ROOT / "scripts" / "plan.ps1").read_text(encoding="utf-8")
    match = re.search(r"\$script:SnapshotMaxEntriesDefault\s*=\s*(\d+)", plan)
    assert match is not None
    assert int(match.group(1)) == config["snapshot_max_entries"]
    match = re.search(r"\$script:SnapshotBudgetDefault\s*=\s*(\d+)", plan)
    assert match is not None
    assert int(match.group(1)) == config["snapshot_budget_seconds"]


def test_every_config_key_the_scripts_read_is_in_the_example():
    config = load_config()
    found: set[str] = set()
    patterns = (
        r"\$config\.PSObject\.Properties\['([a-z_]+)'\]",
        r"-Name '(in_use_[a-z_]+)'",
        r"\$cfg\.([a-z_]+)",
        r"\(Get-MaintenanceConfig\)\.([a-z_]+)",
        r"\$config\.(?!PSObject)([a-z_]+)",
    )
    for script in sorted((ROOT / "scripts").glob("*.ps1")):
        text = script.read_text(encoding="utf-8")
        for pattern in patterns:
            found.update(re.findall(pattern, text))
    assert {"in_use_guard", "in_use_max_pending", "require_execution_log", "catalog_path", "drives"} <= found
    assert found <= set(config), sorted(found - set(config))


def test_allow_unc_is_documented_as_a_denycore_key_and_not_a_config_key():
    deny = json.loads((ROOT / "scripts" / "denycore.json").read_text(encoding="utf-8"))
    assert deny["allow_unc"] == []
    assert "allow_unc" not in setup_documented_keys()
    assert "allow_unc" in SETUP_PATH.read_text(encoding="utf-8")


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


def test_the_readme_example_block_matches_the_example_file():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    blocks = re.findall(r"```json\n(.*?)\n```", readme, re.DOTALL)
    parsed = [json.loads(block) for block in blocks if '"drives"' in block]
    assert len(parsed) == 1
    assert parsed[0] == load_config()


def test_every_example_key_is_read_by_a_script_or_taught_by_a_reference():
    scripts = "\n".join(path.read_text(encoding="utf-8") for path in sorted((ROOT / "scripts").glob("*.ps1")))
    references = "\n".join(path.read_text(encoding="utf-8") for path in sorted((ROOT / "references").glob("*.md")))
    for key in load_config():
        assert key in scripts or f"config.{key}" in references or f"`{key}`" in references, f"{key} is dead config"
