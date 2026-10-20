from __future__ import annotations

import copy
import importlib.util
import io
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("owner", ROOT / "scripts" / "owner.py")
assert SPEC is not None and SPEC.loader is not None
owner = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(owner)

ALL_OK = {name: "ok" for name in owner.REQUIRED_COLLECTORS}
PUBLIC_FOLDERS = ["Microsoft", "Packages", "Temp", "Programs"]


def facts(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "path": "%LOCALAPPDATA%\\AppA",
        "path_access": "present",
        "path_depth_ok": True,
        "root_kind": "appdata",
        "uninstall_entries_match": {"exact": False, "name_prefix": False, "icon_or_command": False},
        "services": [],
        "scheduled_tasks": [],
        "shortcuts": [],
        "running_processes": [],
        "registry_references": [],
        "config_references": [],
        "appx_family": "none",
        "tool_paths": [],
        "windows_installer_dirs": [],
        "public_windows_folder_list": PUBLIC_FOLDERS,
        "parent_of_active_program": False,
        "other_account": False,
        "secret_shape": False,
        "link_state": "none",
        "collector_status": dict(ALL_OK),
        "name_short_or_generic": False,
        "age_days": 400,
        "allowed_age": 30,
        "last_write_sentinel": None,
    }
    base.update(overrides)
    return base


def status(**overrides: str) -> dict[str, str]:
    merged = dict(ALL_OK)
    merged.update(overrides)
    return merged


KEEP_CASES = [
    ("installed_exact", {"uninstall_entries_match": {"exact": True}}, "uninstall_entry_exact"),
    (
        "installed_by_icon_or_command",
        {"uninstall_entries_match": {"icon_or_command": True}},
        "uninstall_entry_icon_or_command",
    ),
    ("auto_start_service", {"services": [{"name": "svc", "start": "auto"}]}, "auto_start_service"),
    ("manual_service", {"services": [{"name": "svc", "start": "manual"}]}, "service_registered"),
    (
        "kernel_driver",
        {"services": [{"name": "drv", "start": "manual", "kernel_driver": True}]},
        "kernel_driver_service",
    ),
    ("running_process", {"running_processes": ["appa.exe"]}, "running_process"),
    ("valid_shortcut", {"shortcuts": [{"name": "AppA", "target_exists": True}]}, "shortcut_target_exists"),
    (
        "valid_task",
        {"scheduled_tasks": [{"name": "AppA update", "target_exists": True}]},
        "scheduled_task_target_exists",
    ),
    ("appx_owner", {"appx_family": "match"}, "appx_package_owner"),
    ("tool_path_equal", {"tool_paths": ["%LOCALAPPDATA%\\AppA"]}, "tool_managed_path"),
    ("tool_path_inside", {"tool_paths": ["%LOCALAPPDATA%\\AppA\\store"]}, "tool_managed_path"),
    ("tool_path_parent", {"tool_paths": ["%LOCALAPPDATA%"]}, "tool_managed_path"),
    ("windows_installer_dir", {"windows_installer_dirs": ["%LOCALAPPDATA%\\AppA"]}, "windows_installer_path"),
    ("public_windows_folder", {"path": "%LOCALAPPDATA%\\Packages"}, "public_windows_folder"),
    ("parent_of_active_program", {"parent_of_active_program": True}, "parent_of_active_program"),
    ("other_account", {"other_account": True}, "other_account"),
    ("secret_shape", {"secret_shape": True}, "secret_shape"),
    ("live_link", {"link_state": "live_link"}, "live_link"),
    ("hardlink", {"link_state": "hardlink"}, "hardlink_left_and_reported"),
    ("registry_reference", {"registry_references": ["HKCU\\Software\\VendorX\\AppA"]}, "registry_reference"),
    ("config_reference", {"config_references": ["PATH"]}, "config_reference"),
]


@pytest.mark.parametrize(("label", "overrides", "veto"), KEEP_CASES, ids=[case[0] for case in KEEP_CASES])
def test_hard_evidence_keeps(label: str, overrides: dict[str, Any], veto: str):
    result = owner.classify_residue(facts(**overrides))
    assert result["verdict"] == "keep", label
    assert veto in result["vetoes"], label
    assert result["level"] == 0


def test_folder_without_any_reference_is_candidate():
    result = owner.classify_residue(facts())
    assert result == {"verdict": "candidate", "level": 2, "signals": [], "vetoes": []}


def test_explorer_claimed_in_use_without_proof_is_candidate():
    result = owner.classify_residue(
        facts(
            path="%LOCALAPPDATA%\\AppA",
            running_processes=[],
            services=[],
            appx_family="none",
            uninstall_entries_match={"exact": False, "name_prefix": False, "icon_or_command": False},
            age_days=400,
        )
    )
    assert result["verdict"] == "candidate"
    assert result["vetoes"] == []


def test_programdata_residue_without_independence_proof_is_unknown():
    result = owner.classify_residue(facts(path="%PROGRAMDATA%\\AppA", root_kind="programdata"))
    assert result["verdict"] == "unknown"
    assert "shared_root_no_independence_proof" in result["signals"]


def test_programdata_residue_with_independence_proof_is_candidate():
    result = owner.classify_residue(
        facts(path="%PROGRAMDATA%\\AppA", root_kind="programdata", independence_proven=True)
    )
    assert result["verdict"] == "candidate"


def test_program_files_shared_target_needs_independence_proof():
    unproven = owner.classify_residue(facts(path="%PROGRAMFILES%\\VendorX", root_kind="program_files"))
    proven = owner.classify_residue(
        facts(path="%PROGRAMFILES%\\VendorX", root_kind="program_files", independence_proven=True)
    )
    assert unproven["verdict"] == "unknown"
    assert proven["verdict"] == "candidate"


def test_nested_folder_is_not_candidate():
    result = owner.classify_residue(facts(path="%LOCALAPPDATA%\\VendorX\\AppA", path_depth_ok=False))
    assert result["verdict"] == "review"
    assert "not_direct_child_of_root" in result["signals"]


def test_name_prefix_only_downgrades_to_review():
    result = owner.classify_residue(
        facts(uninstall_entries_match={"exact": False, "name_prefix": True, "icon_or_command": False})
    )
    assert result["verdict"] == "review"
    assert result["level"] == 1
    assert result["vetoes"] == []


def test_name_prefix_does_not_soften_an_exact_match():
    result = owner.classify_residue(
        facts(uninstall_entries_match={"exact": True, "name_prefix": True, "icon_or_command": False})
    )
    assert result["verdict"] == "keep"


def test_scheduled_task_with_missing_target_does_not_protect():
    result = owner.classify_residue(facts(scheduled_tasks=[{"name": "AppA update", "target_exists": False}]))
    assert result["verdict"] == "candidate"
    assert "scheduled_task_target_missing" in result["signals"]


def test_shortcut_with_missing_target_does_not_protect():
    result = owner.classify_residue(facts(shortcuts=[{"name": "AppA", "target_exists": False}]))
    assert result["verdict"] == "candidate"
    assert "shortcut_target_missing" in result["signals"]


def test_reference_with_unverified_target_is_unknown():
    result = owner.classify_residue(facts(shortcuts=[{"name": "AppA"}]))
    assert result["verdict"] == "unknown"


def test_appx_without_admin_is_review():
    result = owner.classify_residue(facts(appx_family="unchecked"))
    assert result["verdict"] == "review"
    assert "appx_unchecked_no_admin" in result["signals"]


@pytest.mark.parametrize("collector", owner.REQUIRED_COLLECTORS)
@pytest.mark.parametrize("state", ["failed", "partial", "denied", "missing"])
def test_incomplete_collector_forces_unknown(collector: str, state: str):
    collector_status = status()
    if state == "missing":
        del collector_status[collector]
    else:
        collector_status[collector] = state
    result = owner.classify_residue(facts(collector_status=collector_status))
    assert result["verdict"] == "unknown"
    assert f"collector_{collector}_{state}" in result["signals"]


def test_missing_collector_status_block_forces_unknown():
    base = facts()
    del base["collector_status"]
    assert owner.classify_residue(base)["verdict"] == "unknown"


def test_hard_veto_wins_over_failed_collector():
    result = owner.classify_residue(facts(running_processes=["appa.exe"], collector_status=status(services="failed")))
    assert result["verdict"] == "keep"


def test_generic_name_without_stronger_proof_is_review():
    result = owner.classify_residue(facts(name_short_or_generic=True))
    assert result["verdict"] == "review"
    assert "generic_name_needs_stronger_proof" in result["signals"]


def test_generic_name_with_double_age_and_independent_proof_is_elevated_candidate():
    result = owner.classify_residue(facts(name_short_or_generic=True, age_days=90, independent_proof=True))
    assert result["verdict"] == "candidate"
    assert result["level"] == 3


def test_generic_name_with_proof_but_short_age_stays_review():
    result = owner.classify_residue(facts(name_short_or_generic=True, age_days=59, independent_proof=True))
    assert result["verdict"] == "review"


def test_recent_write_is_review_not_candidate():
    result = owner.classify_residue(facts(age_days=3, allowed_age=30))
    assert result["verdict"] == "review"
    assert "younger_than_allowed_age" in result["signals"]


def test_age_equal_to_allowed_age_passes():
    assert owner.classify_residue(facts(age_days=30, allowed_age=30))["verdict"] == "candidate"


def test_unknown_age_is_unknown():
    assert owner.classify_residue(facts(age_days=None))["verdict"] == "unknown"


def test_sentinel_idle_is_informative_and_never_authorizes():
    installed = owner.classify_residue(
        facts(uninstall_entries_match={"exact": True}, last_write_sentinel=900, stale_owner_days=30)
    )
    assert installed["verdict"] == "keep"
    assert "installed_owner_idle_report_only" in installed["signals"]
    recent = owner.classify_residue(facts(age_days=2, last_write_sentinel=900))
    assert recent["verdict"] == "review"
    shared = owner.classify_residue(facts(root_kind="programdata", last_write_sentinel=900))
    assert shared["verdict"] == "unknown"


def test_sentinel_does_not_change_a_clean_candidate_level():
    plain = owner.classify_residue(facts())
    idle = owner.classify_residue(facts(last_write_sentinel=900))
    assert idle["verdict"] == plain["verdict"]
    assert idle["level"] == plain["level"]
    assert "sentinel_idle_report_only" in idle["signals"]


def test_broken_link_is_candidate_for_link_removal_only():
    result = owner.classify_residue(facts(link_state="broken_link"))
    assert result["verdict"] == "candidate"
    assert "remove_link_only" in result["signals"]


def test_invalid_link_state_is_unknown():
    assert owner.classify_residue(facts(link_state="mystery"))["verdict"] == "unknown"


def test_absent_path_is_keep_without_veto():
    result = owner.classify_residue(facts(path_access="absent"))
    assert result == {"verdict": "keep", "level": 0, "signals": ["path_absent"], "vetoes": []}


def test_access_denied_is_unknown_not_absent():
    result = owner.classify_residue(facts(path_access="denied"))
    assert result["verdict"] == "unknown"
    assert "access_denied" in result["signals"]


def test_invalid_access_value_is_unknown():
    assert owner.classify_residue(facts(path_access="maybe"))["verdict"] == "unknown"


def test_tool_path_comparison_respects_path_boundaries():
    result = owner.classify_residue(facts(tool_paths=["%LOCALAPPDATA%\\AppAB"]))
    assert result["verdict"] == "candidate"
    mixed = owner.classify_residue(facts(tool_paths=["%localappdata%/appa/"]))
    assert mixed["verdict"] == "keep"


def test_classify_is_pure():
    original = facts(services=[{"name": "svc", "start": "auto"}], shortcuts=[{"target_exists": False}])
    snapshot = copy.deepcopy(original)
    first = owner.classify_residue(original)
    second = owner.classify_residue(original)
    assert original == snapshot
    assert first == second


def test_result_shape_is_closed():
    result = owner.classify_residue(facts())
    assert set(result) == {"verdict", "level", "signals", "vetoes"}
    assert result["verdict"] in {"candidate", "review", "keep", "unknown"}


def test_only_a_fully_clean_fact_set_yields_candidate():
    candidate_facts = facts()
    assert owner.classify_residue(candidate_facts)["verdict"] == "candidate"
    for label, overrides, _ in KEEP_CASES:
        assert owner.classify_residue(facts(**overrides))["verdict"] != "candidate", label


DISCOVERY = (ROOT / "references" / "discovery.md").read_text(encoding="utf-8")
MACHINE = (ROOT / "references" / "machine.md").read_text(encoding="utf-8")


def section(text: str, heading: str) -> str:
    return text.split(heading, 1)[1].split("\n## ", 1)[0]


def test_discovery_lists_passes_in_plan_order():
    passes = re.findall(r"^### Pass (\d+): (.+)$", DISCOVERY, re.MULTILINE)
    assert [number for number, _ in passes] == [str(index) for index in range(1, 9)]
    titles = " ".join(title.lower() for _, title in passes)
    order = [
        "first-level inventory",
        "owner cross-check",
        "second-level",
        "large files",
        "registry, task and service leftovers",
        "drives and games",
        "branches and worktrees",
        "docker",
    ]
    positions = [titles.index(item) for item in order]
    assert positions == sorted(positions)


def test_discovery_states_the_doubt_becomes_question_rule():
    text = section(DISCOVERY, "## Doubt becomes a question")
    for phrase in ("review", "unknown", "AskUserQuestion", "small blocks", "size", "evidence", "recommendation"):
        assert phrase in text, phrase
    assert "refuses to execute" in text
    assert "records the decision" in text


def test_discovery_delegation_is_recommended_when_available():
    text = section(DISCOVERY, "## Delegation")
    assert "recommended when available" in text
    assert "re-verifies" in text


def test_discovery_keeps_sentinel_informational_only():
    assert "never authorizes a deletion" in DISCOVERY
    assert "installed owner, idle" in DISCOVERY.lower() or "installed owner and idle" in DISCOVERY.lower()


def test_discovery_documents_the_classifier_contract():
    for phrase in ("classify_residue", "candidate", "review", "keep", "unknown", "collector_status", "path_access"):
        assert phrase in DISCOVERY, phrase


def test_machine_appdata_phase_documents_cross_check_algorithm():
    text = section(MACHINE, "## Phase 6: `appdata`").lower()
    for phrase in (
        "uninstall",
        "program files",
        "services",
        "scheduled tasks",
        "shortcuts",
        "running processes",
        "scripts/owner.py",
        "classify_residue",
        "orphaned updater",
        "system folders ignored",
    ):
        assert phrase in text, phrase


def test_machine_dev_caches_lists_the_extended_set():
    text = section(MACHINE, "## Phase 5: `dev-caches`")
    for name in (
        ".turbo",
        ".sonarlint",
        "puccinialin",
        "Cypress",
        "pre-commit",
        "DXCache",
        "CachedExtensionVSIXs",
        "old IDE versions",
    ):
        assert name in text, name


def test_new_markdown_has_no_em_dash_or_machine_specifics():
    scoped = (
        DISCOVERY,
        section(MACHINE, "## Phase 5: `dev-caches`"),
        section(MACHINE, "## Phase 6: `appdata`"),
    )
    for text in scoped:
        assert not re.search(r"\b[A-Za-z]:[\\/]", text)
        assert "Users\\" not in text
    for text in (DISCOVERY, MACHINE):
        assert chr(0x2014) not in text


def test_main_reads_facts_from_a_file_path(tmp_path, capsys):
    source = tmp_path / "facts.json"
    source.write_text(json.dumps([facts(), facts(running_processes=["appa.exe"])]), encoding="utf-8")
    assert owner.main(["owner.py", str(source)]) == 0
    results = json.loads(capsys.readouterr().out)
    assert [item["verdict"] for item in results] == ["candidate", "keep"]


def test_main_reads_a_single_fact_object_from_stdin(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(facts())))
    assert owner.main(["owner.py"]) == 0
    results = json.loads(capsys.readouterr().out)
    assert [item["verdict"] for item in results] == ["candidate"]


def test_main_from_a_file_path_runs_as_a_script(tmp_path):
    source = tmp_path / "facts.json"
    source.write_text(json.dumps(facts()), encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "owner.py"), str(source)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)[0]["verdict"] == "candidate"
