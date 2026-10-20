from __future__ import annotations

import importlib.util
import json
import math
import os
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"


def load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


catalog = load("review_f3_catalog", "catalog.py")
owner = load("review_f3_owner", "owner.py")
report = load("review_f3_report", "report.py")

TODAY = date(2026, 10, 21)
NOW = datetime(2026, 10, 21, 12, 0, 0)
NOW_TS = NOW.timestamp()
DAY = 86400
GIB = 1024**3


def entry(**overrides: Any) -> dict[str, Any]:
    base = {
        "id": "sample",
        "pattern": "%LOCALAPPDATA%\\Vendor\\cache",
        "type": "cache",
        "minAgeDays": 30,
        "exempt": True,
        "regenCost": "low",
        "ownerCheck": "process",
        "neverTouch": False,
        "lastVerified": "2026-10-01",
        "status": "verified",
        "notes": "Sample entry.",
    }
    base.update(overrides)
    return base


def guard(**overrides: Any) -> dict[str, Any]:
    return entry(exempt=False, neverTouch=True, **overrides)


def wrap(*entries: dict[str, Any]) -> dict[str, Any]:
    return {"schemaVersion": 1, "entries": list(entries)}


def make_env(tmp_path: Path) -> dict[str, str]:
    env = {}
    for placeholder, name in zip(
        catalog.PLACEHOLDERS, ("local", "roaming", "programdata", "profile", "repos"), strict=True
    ):
        folder = tmp_path / name
        folder.mkdir()
        env[placeholder] = str(folder)
    return env


def age(target: Path, days: int = 90) -> None:
    stamp = NOW_TS - days * DAY
    for item in [target, *target.rglob("*")]:
        os.utime(item, (stamp, stamp))


def populate(target: Path, days: int = 90) -> None:
    (target / "sub").mkdir(parents=True)
    for item in (target / "a.bin", target / "sub" / "b.bin"):
        item.write_bytes(b"x" * 10)
    age(target, days)


def run(paths, cat, env):
    return catalog.match_entries(paths, cat, TODAY, NOW, env=env)


def decisions(results) -> set[str]:
    return {result.decision for result in results}


def make_link(link: Path, target: Path) -> None:
    try:
        os.symlink(target, link, target_is_directory=True)
        return
    except (OSError, NotImplementedError):
        pass
    if sys.platform == "win32":
        done = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, check=False)
        if done.returncode == 0:
            return
    pytest.skip("links are not available here")


def test_never_touch_descendant_blocks_the_whole_candidate_folder(tmp_path):
    env = make_env(tmp_path)
    cache = Path(env["%LOCALAPPDATA%"]) / "Vendor" / "cache"
    populate(cache)
    (cache / "keep").mkdir()
    (cache / "keep" / "precious.db").write_bytes(b"x")
    age(cache)
    cat = wrap(
        entry(id="vendor-cache"),
        guard(id="vendor-keep", pattern="%LOCALAPPDATA%\\Vendor\\cache\\keep"),
    )
    results = run([cache], cat, env)
    assert "candidate" not in decisions(results)
    only = next(result for result in results if result.path.lower().endswith("cache"))
    assert only.decision == "never-touch"
    assert "vendor-keep" in only.entry_ids


def test_never_touch_descendant_wins_even_when_the_protected_folder_does_not_exist_yet(tmp_path):
    env = make_env(tmp_path)
    cache = Path(env["%LOCALAPPDATA%"]) / "Vendor" / "cache"
    populate(cache)
    cat = wrap(
        entry(id="vendor-cache"),
        guard(id="vendor-keep", pattern="%LOCALAPPDATA%\\Vendor\\cache\\keep"),
    )
    assert "candidate" not in decisions(run([cache], cat, env))


def test_never_touch_ancestor_refuses_a_nested_candidate(tmp_path):
    env = make_env(tmp_path)
    cache = Path(env["%LOCALAPPDATA%"]) / "Vendor" / "cache"
    populate(cache)
    cat = wrap(entry(id="vendor-cache"), guard(id="vendor-all", pattern="%LOCALAPPDATA%\\Vendor"))
    results = run([cache], cat, env)
    assert "candidate" not in decisions(results)
    assert decisions(results) == {"never-touch"}


def test_never_touch_same_path_wins_with_draft_and_stale_guards(tmp_path):
    env = make_env(tmp_path)
    cache = Path(env["%LOCALAPPDATA%"]) / "Vendor" / "cache"
    populate(cache)
    cat = wrap(entry(id="vendor-cache"), guard(id="vendor-same", status="draft"))
    assert decisions(run([cache], cat, env)) == {"never-touch"}


def test_never_touch_wildcard_guard_covers_what_it_can_reach(tmp_path):
    env = make_env(tmp_path)
    packages = Path(env["%LOCALAPPDATA%"]) / "Packages" / "app-one"
    populate(packages)
    cat = wrap(
        entry(id="package-folder", pattern="%LOCALAPPDATA%\\Packages\\app-*"),
        guard(id="package-local", pattern="%LOCALAPPDATA%\\Packages\\*\\LocalCache"),
    )
    assert decisions(run([packages], cat, env)) == {"never-touch"}


def test_never_touch_does_not_block_unrelated_siblings(tmp_path):
    env = make_env(tmp_path)
    cache = Path(env["%LOCALAPPDATA%"]) / "Vendor" / "cache"
    populate(cache)
    cat = wrap(entry(id="vendor-cache"), guard(id="vendor-keep", pattern="%LOCALAPPDATA%\\Vendor\\keep"))
    assert decisions(run([cache], cat, env)) == {"candidate"}


def test_never_touch_precedence_survives_a_file_path_input(tmp_path):
    env = make_env(tmp_path)
    cache = Path(env["%LOCALAPPDATA%"]) / "Vendor" / "cache"
    populate(cache)
    cat = wrap(
        entry(id="vendor-cache"),
        guard(id="vendor-keep", pattern="%LOCALAPPDATA%\\Vendor\\cache\\sub"),
    )
    assert "candidate" not in decisions(run([cache / "a.bin"], cat, env))


RELATIVE_FORMS = [
    "Temp\\..\\Vendor",
    "Temp/../Vendor",
    "Temp\\x\\..\\..\\Vendor",
    "Temp\\x\\..\\..\\..\\Vendor",
    "Temp\\.. \\Vendor",
    "Temp\\...\\Vendor",
    "Temp\\x.\\Vendor",
    "Temp\\x \\Vendor",
    "Temp\\x:stream\\Vendor",
]


@pytest.mark.parametrize("relative", RELATIVE_FORMS)
def test_relative_or_aliased_segments_never_escape_the_pattern(tmp_path, relative):
    env = make_env(tmp_path)
    (Path(env["%LOCALAPPDATA%"]) / "Vendor").mkdir()
    cat = wrap(entry(id="deep-vendor", pattern="%LOCALAPPDATA%\\Temp\\**\\Vendor"))
    path = env["%LOCALAPPDATA%"] + "\\" + relative
    results = run([path], cat, env)
    assert "candidate" not in decisions(results)
    assert all(result.decision == "denied" for result in results)


def test_dot_segments_and_repeated_separators_are_normalized_before_matching(tmp_path):
    env = make_env(tmp_path)
    cache = Path(env["%LOCALAPPDATA%"]) / "Vendor" / "cache"
    populate(cache)
    cat = wrap(entry(id="vendor-cache"))
    messy = env["%LOCALAPPDATA%"] + "\\.\\Vendor//cache\\"
    results = run([messy], cat, env)
    assert [result.decision for result in results] == ["candidate"]


def test_mixed_separators_and_long_path_prefix_match_the_same_entry(tmp_path):
    env = make_env(tmp_path)
    cache = Path(env["%LOCALAPPDATA%"]) / "Vendor" / "cache"
    populate(cache)
    cat = wrap(entry(id="vendor-cache"))
    forms = [str(cache).replace("\\", "/"), "\\\\?\\" + str(cache), "//?/" + str(cache).replace("\\", "/")]
    for form in forms:
        results = run([form], cat, env)
        assert [result.decision for result in results] == ["candidate"], form


def test_a_link_in_the_middle_of_the_path_is_denied(tmp_path):
    env = make_env(tmp_path)
    outside = tmp_path / "outside"
    (outside / "Cache").mkdir(parents=True)
    populate(outside / "Cache" / "inner")
    link = Path(env["%LOCALAPPDATA%"]) / "app"
    make_link(link, outside)
    cat = wrap(entry(id="app-cache", pattern="%LOCALAPPDATA%\\*\\Cache"))
    results = run([link / "Cache"], cat, env)
    assert "candidate" not in decisions(results)
    assert results and all(result.decision == "denied" for result in results)


def test_a_short_name_alias_is_denied(tmp_path):
    if sys.platform != "win32":
        pytest.skip("8.3 names exist only on Windows")
    import ctypes

    env = make_env(tmp_path)
    long_dir = Path(env["%LOCALAPPDATA%"]) / "LongVendorFolderName"
    populate(long_dir / "Cache")
    buffer = ctypes.create_unicode_buffer(1024)
    size = ctypes.windll.kernel32.GetShortPathNameW(str(long_dir), buffer, 1024)
    if size == 0 or buffer.value.lower() == str(long_dir).lower():
        pytest.skip("8.3 short names are disabled on this volume")
    cat = wrap(entry(id="vendor-cache", pattern="%LOCALAPPDATA%\\*\\Cache"))
    short = Path(buffer.value) / "Cache"
    results = run([short], cat, env)
    assert "candidate" not in decisions(results)
    plain = run([long_dir / "Cache"], cat, env)
    assert decisions(plain) == {"candidate"}


def test_versioned_catalog_protects_the_desktop_app_crash_spool_but_not_other_crashpad_folders(tmp_path):
    cat = catalog.load_catalog(ROOT / "config" / "catalog.json", today=TODAY)
    env = make_env(tmp_path)
    roaming = Path(env["%APPDATA%"])
    protected = roaming / "Claude" / "Crashpad"
    other = roaming / "OtherApp" / "Crashpad"
    populate(protected)
    populate(other)
    assert decisions(run([protected], cat, env)) == {"never-touch"}
    assert decisions(run([other], cat, env)) == {"candidate"}


@pytest.mark.parametrize("name", ["Partitions", "IndexedDB", "Local Storage", "Network", "WebStorage"])
def test_versioned_catalog_keeps_generic_cache_entries_out_of_the_desktop_app_profile_state(tmp_path, name):
    cat = catalog.load_catalog(ROOT / "config" / "catalog.json", today=TODAY)
    env = make_env(tmp_path)
    inside = Path(env["%APPDATA%"]) / "Claude" / name / "profile-one" / "GPUCache"
    populate(inside)
    results = run([inside], cat, env)
    assert results and decisions(results) == {"never-touch"}


def test_catalog_secret_detection_follows_the_denycore_list():
    shapes = catalog._secret_shapes()
    for name in (
        "id_rsa*",
        "id_dsa*",
        "id_ecdsa*",
        "*.pem",
        "*.ppk",
        "*.jks",
        ".pgpass",
        ".npmrc",
        ".git-credentials",
        "*.kdbx",
        "credentials*",
    ):
        assert name.lower() in shapes
    assert set(catalog.SECRET_SEGMENTS) >= {name.casefold() for name in report.SECRET_FLOOR}
    assert catalog._secret_relative([".docker", "config.json"])
    assert catalog._secret_relative(["profile", ".npmrc"])
    assert not catalog._secret_relative(["profile", "cache"])


def base_facts(**overrides: Any) -> dict[str, Any]:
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
        "public_windows_folder_list": ["Microsoft", "Packages"],
        "parent_of_active_program": False,
        "other_account": False,
        "secret_shape": False,
        "link_state": "none",
        "collector_status": {name: "ok" for name in owner.REQUIRED_COLLECTORS},
        "name_short_or_generic": False,
        "age_days": 400,
        "allowed_age": 30,
        "last_write_sentinel": None,
    }
    base.update(overrides)
    return base


def without(key: str) -> dict[str, Any]:
    facts = base_facts()
    del facts[key]
    return facts


def test_baseline_facts_are_a_candidate():
    assert owner.classify_residue(base_facts())["verdict"] == "candidate"


HOSTILE = {
    "uninstall as list": base_facts(uninstall_entries_match=[{"exact": True}]),
    "uninstall as true": base_facts(uninstall_entries_match=True),
    "uninstall as string": base_facts(uninstall_entries_match="exact"),
    "uninstall as none": base_facts(uninstall_entries_match=None),
    "uninstall flag as string": base_facts(uninstall_entries_match={"exact": "yes"}),
    "uninstall missing": without("uninstall_entries_match"),
    "services as mapping": base_facts(services={"name": "svc", "start": "auto"}),
    "services as string": base_facts(services="svc"),
    "services entries as strings": base_facts(services=["svc"]),
    "services start as number": base_facts(services=[{"name": "svc", "start": 2}]),
    "services missing": without("services"),
    "services under another key": {**without("services"), "service": [{"name": "svc", "start": "auto"}]},
    "processes under another key": {**without("running_processes"), "processes": ["appa.exe"]},
    "processes as string": base_facts(running_processes="appa.exe"),
    "processes as number": base_facts(running_processes=3),
    "scheduled tasks as mapping": base_facts(scheduled_tasks={"target_exists": True}),
    "shortcut target as string": base_facts(shortcuts=[{"name": "x", "target_exists": "yes"}]),
    "shortcut as string": base_facts(shortcuts=["x.lnk"]),
    "registry references missing": without("registry_references"),
    "config references as number": base_facts(config_references=1),
    "tool paths as number entries": base_facts(tool_paths=[1]),
    "installer dirs missing": without("windows_installer_dirs"),
    "public folder list missing": without("public_windows_folder_list"),
    "appx missing": without("appx_family"),
    "appx as number": base_facts(appx_family=3),
    "link missing": without("link_state"),
    "link as number": base_facts(link_state=0),
    "path access missing": without("path_access"),
    "path access none": base_facts(path_access=None),
    "path access list": base_facts(path_access=["present"]),
    "path access wrong word": base_facts(path_access="PRESENT"),
    "path as number": base_facts(path=7),
    "path depth as string": base_facts(path_depth_ok="true"),
    "path depth missing": without("path_depth_ok"),
    "root kind missing": without("root_kind"),
    "veto flag as string": base_facts(other_account="false"),
    "secret flag as string": base_facts(secret_shape="no"),
    "veto flag missing": without("other_account"),
    "generic flag as number": base_facts(name_short_or_generic=0),
    "independence as string": base_facts(independence_proven="yes"),
    "age as string": base_facts(age_days="400"),
    "age nan": base_facts(age_days=math.nan),
    "age infinite": base_facts(age_days=math.inf),
    "allowed age nan": base_facts(allowed_age=math.nan),
    "allowed age string": base_facts(allowed_age="30"),
    "stale days as string": base_facts(stale_owner_days="30"),
    "sentinel as string": base_facts(last_write_sentinel="never"),
    "collector status as list": base_facts(collector_status=["ok"]),
    "collector status as string": base_facts(collector_status="ok"),
    "collector status missing": without("collector_status"),
    "collector status partial": base_facts(
        collector_status={**{name: "ok" for name in owner.REQUIRED_COLLECTORS}, "services": "partial"}
    ),
    "empty facts": {},
}


@pytest.mark.parametrize("label", sorted(HOSTILE))
def test_hostile_fact_formats_fail_closed_and_never_become_candidates(label):
    result = owner.classify_residue(HOSTILE[label])
    assert result["verdict"] in ("unknown", "keep"), label
    assert result["verdict"] != "candidate"
    assert result["level"] == 0


VETOED_BY_TRUTHINESS = {
    "config references as number",
    "processes as number",
    "processes as string",
    "scheduled tasks as mapping",
    "secret flag as string",
    "services as mapping",
    "services as string",
    "services entries as strings",
    "services start as number",
    "uninstall flag as string",
    "veto flag as string",
}


@pytest.mark.parametrize("label", sorted(set(HOSTILE) - {"empty facts"}))
def test_hostile_fact_formats_are_unknown_unless_a_veto_fires(label):
    result = owner.classify_residue(HOSTILE[label])
    assert result["verdict"] == ("keep" if label in VETOED_BY_TRUTHINESS else "unknown"), label
    if label != "collector status partial":
        assert any(signal.startswith("invalid_fact:") for signal in result["signals"]), label


def test_a_hard_veto_still_wins_over_an_invalid_fact():
    result = owner.classify_residue(base_facts(running_processes=["a.exe"], other_account="false"))
    assert result["verdict"] == "keep"
    assert "running_process" in result["vetoes"]
    assert "invalid_fact:other_account" in result["signals"]


def test_a_valid_veto_survives_an_unrelated_malformed_fact():
    result = owner.classify_residue(base_facts(uninstall_entries_match={"exact": True}, tool_paths=[1], age_days="old"))
    assert result["verdict"] == "keep"
    assert "uninstall_entry_exact" in result["vetoes"]
    assert {"invalid_fact:tool_paths", "invalid_fact:age_days"} <= set(result["signals"])


@pytest.mark.parametrize("value", [None, [], "facts", 3, [base_facts()]])
def test_a_document_that_is_not_a_mapping_is_unknown(value):
    result = owner.classify_residue(value)
    assert result["verdict"] == "unknown"
    assert "invalid_fact:facts" in result["signals"]


def test_an_invalid_fact_is_named_in_the_signals():
    result = owner.classify_residue(base_facts(uninstall_entries_match=[{"exact": True}]))
    assert "invalid_fact:uninstall_entries_match" in result["signals"]


def test_allowed_age_below_the_default_floor_is_clamped_to_the_floor():
    result = owner.classify_residue(base_facts(allowed_age=0, age_days=1))
    assert result["verdict"] == "review"
    assert "younger_than_allowed_age" in result["signals"]
    assert owner.classify_residue(base_facts(allowed_age=0, age_days=400))["verdict"] == "candidate"
    assert owner.classify_residue(base_facts(allowed_age=60, age_days=45))["verdict"] == "review"


def test_a_missing_path_access_no_longer_means_present():
    facts = base_facts()
    del facts["path_access"]
    assert owner.classify_residue(facts)["verdict"] == "unknown"


def test_every_real_shaped_fact_set_keeps_its_verdict(tmp_path):
    facts = base_facts(
        uninstall_entries_match={"exact": True, "name_prefix": False, "icon_or_command": True},
        services=[{"name": "svc", "start": "auto", "kernel_driver": False}],
        shortcuts=[{"lnk": "a.lnk", "target_exists": True}],
        running_processes=[{"name": "a.exe"}],
        registry_references=["HKCU\\Software\\X"],
    )
    result = owner.classify_residue(facts)
    assert result["verdict"] == "keep"
    assert {"uninstall_entry_exact", "auto_start_service", "shortcut_target_exists", "running_process"} <= set(
        result["vetoes"]
    )


def gib_row(cid: str = "c1", **overrides: Any) -> dict[str, Any]:
    row = {
        "id": cid,
        "path": f"C:\\Caches\\{cid}",
        "kind": "cache",
        "rule": "catalog:cache-example",
        "signals": ["idle-30d"],
        "vetoes": [],
        "last_write": "2026-01-01T00:00:00Z",
        "allocated_bytes": GIB,
        "logical_bytes": GIB,
        "reversibility": "regenerable",
        "batch": "b1",
        "status": "candidate",
        "user_decision": None,
        "evidence_state": "ok",
        "result": None,
    }
    row.update(overrides)
    return row


ALL_SCOPES = list(report.SCOPES)


def meas(**overrides: Any) -> dict[str, Any]:
    base = {"admin": True, "docker_available": True, "scopes_run": ALL_SCOPES}
    base.update(overrides)
    return base


def build(candidates, excluded=None, measurements=None, previous=None, computed=()):
    return report.build_report(
        candidates, excluded or [], previous, measurements if measurements is not None else meas(), computed
    )


SECRET_NAMES = [
    "id_rsa",
    "id_ecdsa",
    "id_dsa",
    "id_ed25519",
    ".npmrc",
    ".git-credentials",
    "server.pem",
    "putty.ppk",
    ".pgpass",
    "vault.kdbx",
    "credentials",
    "credentials.json",
    "credentials.env.bak",
    ".env.local",
    "release.jks",
    ".docker\\config.json",
]


@pytest.mark.parametrize("name", SECRET_NAMES)
def test_secret_shaped_candidate_paths_are_redacted_counted_and_never_eligible(name):
    markdown, data = build([gib_row("s", path=f"C:\\Profile\\backup\\{name}")])
    row = data["candidates"][0]
    shown = name.replace("\\", "/")
    assert name not in markdown and shown not in markdown
    assert name not in json.dumps(data) and shown not in json.dumps(data)
    assert row["path"] == report.REDACTED_PATH
    assert row["eligible"] is False
    assert data["redactions"] >= 1
    assert "redigidos: " in markdown


@pytest.mark.parametrize("name", SECRET_NAMES)
def test_secret_shaped_excluded_paths_are_redacted(name):
    markdown, data = build([gib_row()], excluded=[{"path": f"C:\\Profile\\{name}", "reason": "owner"}])
    assert name not in markdown
    assert data["excluded"][0]["path"] == report.REDACTED_PATH
    assert data["redactions"] >= 1


def test_secret_paths_inside_signals_rules_and_vetoes_are_redacted_and_block_eligibility():
    markdown, data = build(
        [
            gib_row("a", signals=["found C:\\Profile\\.ssh\\id_ed25519"]),
            gib_row("b", rule="matched C:\\Profile\\.npmrc"),
            gib_row("c", kind="C:\\Profile\\.git-credentials"),
            gib_row("d", vetoes=["id_rsa referenced"]),
            gib_row("e", batch="x/.pgpass"),
        ]
    )
    dumped = markdown + json.dumps(data)
    for leaked in (".ssh", "id_ed25519", ".npmrc", ".git-credentials", "id_rsa", ".pgpass"):
        assert leaked not in dumped, leaked
    assert all(row["eligible"] is False for row in data["candidates"])
    assert data["redactions"] >= 5


def test_secret_paths_in_a_previous_report_do_not_leak_through_the_diff():
    previous = {"candidates": [{"id": "c1", "path": "C:\\Profile\\.ssh\\id_rsa", "rule": "keep id_ecdsa"}]}
    markdown, data = build([gib_row("c1")], previous=previous)
    assert ".ssh" not in markdown and "id_rsa" not in markdown and "id_ecdsa" not in markdown
    assert ".ssh" not in json.dumps(data)


def test_a_clean_row_is_untouched_and_the_count_is_zero():
    markdown, data = build([gib_row("a")])
    assert data["redactions"] == 0
    assert data["candidates"][0]["eligible"] is True
    assert "`C:\\Caches\\a`" in markdown
    assert "redigidos: 0" in markdown


def test_secret_shapes_come_from_denycore_at_run_time_with_an_embedded_floor(tmp_path, monkeypatch):
    extra = tmp_path / "denycore.json"
    extra.write_text(json.dumps({"secret_names": ["*.zzsecret", "Special Vault"]}), encoding="utf-8")
    monkeypatch.setattr(report, "DENYCORE_PATH", extra)
    shapes = report.load_secret_shapes()
    assert "*.zzsecret" in shapes and "special vault" in shapes
    assert ".npmrc" in shapes and "id_ecdsa*" in shapes
    markdown, data = build([gib_row("a", path="C:\\data\\thing.zzsecret")])
    assert "zzsecret" not in markdown
    assert data["candidates"][0]["eligible"] is False


@pytest.mark.parametrize("content", ["{not json", "[]", '{"secret_names": 3}', ""])
def test_a_broken_denycore_file_keeps_the_embedded_floor(tmp_path, monkeypatch, content):
    broken = tmp_path / "denycore.json"
    broken.write_text(content, encoding="utf-8")
    monkeypatch.setattr(report, "DENYCORE_PATH", broken)
    markdown, data = build([gib_row("a", path="C:\\x\\id_rsa")])
    assert "id_rsa" not in markdown
    assert data["candidates"][0]["eligible"] is False
    assert report.load_secret_shapes(tmp_path / "missing.json") == report.load_secret_shapes(broken)


def test_the_shipped_denycore_names_are_all_redacted():
    data = json.loads((SCRIPTS / "denycore.json").read_text(encoding="utf-8"))
    for name in data["secret_names"]:
        sample = name.replace("*", "x").replace("?", "x")
        markdown, rows = build([gib_row("s", path=f"C:\\base\\{sample}")])
        assert rows["candidates"][0]["path"] == report.REDACTED_PATH, name
        assert rows["candidates"][0]["eligible"] is False, name


def test_a_scope_that_did_not_run_is_never_eligible():
    markdown, data = build([gib_row("a")], measurements=meas(scopes_run=["report"]))
    row = data["candidates"][0]
    assert row["eligible"] is False
    assert row["evidence_state"] == "unknown"
    assert row["status"] == "unknown"
    assert any("scope did not run" in blocker for blocker in row["blockers"])
    state = {entry["scope"]: entry["state"] for entry in data["coverage"]}
    assert state["appdata"] == "not covered"
    assert data["units"][0]["eligible"] == 0


def test_an_approved_row_in_a_scope_that_did_not_run_stays_blocked():
    _, data = build([gib_row("a", user_decision="approved")], measurements=meas(scopes_run=[]))
    row = data["candidates"][0]
    assert row["status"] == "approved_blocked_by_evidence"
    assert row["eligible"] is False


def test_empty_measurements_leave_every_row_blocked():
    _, data = build([gib_row("a"), gib_row("b", scope="docker")], measurements={})
    assert all(row["eligible"] is False for row in data["candidates"])


UNCOVERED_CASES = {
    "appdata": meas(scopes_run=[]),
    "docker": meas(docker_available=False),
    "optimize": meas(admin=False),
    "worktrees": meas(partial_scopes=["worktrees"]),
    "branches": meas(scopes_run=["appdata"]),
}


@pytest.mark.parametrize("scope", sorted(UNCOVERED_CASES))
def test_no_row_in_a_not_covered_scope_is_ever_eligible(scope):
    measurements = UNCOVERED_CASES[scope]
    _, data = build([gib_row("a", scope=scope), gib_row("b", scope="report")], measurements=measurements)
    coverage = {entry["scope"]: entry["state"] for entry in data["coverage"]}
    assert coverage[scope] == "not covered"
    for row in data["candidates"]:
        if coverage[row["scope"]] == "not covered":
            assert row["eligible"] is False, row["id"]


def test_a_covered_scope_stays_eligible():
    _, data = build([gib_row("a")])
    assert data["candidates"][0]["eligible"] is True


def write_json(path: Path, value: Any) -> Path:
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def run_cli(*args):
    return subprocess.run(
        [sys.executable, str(SCRIPTS / "report.py"), *map(str, args)], capture_output=True, text=True, check=False
    )


@pytest.mark.parametrize("suffix", ["sub\\..\\out", "sub/../out"])
def test_out_dir_overlap_is_detected_after_resolving_dot_dot_segments(tmp_path, suffix):
    target = tmp_path / "target"
    (target / "sub").mkdir(parents=True)
    candidates = write_json(tmp_path / "c.json", [gib_row("a", path=str(target))])
    excluded = write_json(tmp_path / "e.json", [])
    result = run_cli("--candidates", candidates, "--excluded", excluded, "--out-dir", f"{target}\\{suffix}")
    assert result.returncode == 2
    assert "overlaps" in result.stderr
    assert not (target / "out").exists()


def test_a_candidate_path_with_dot_dot_segments_is_resolved_before_comparing(tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    sneaky = f"{tmp_path}\\elsewhere\\..\\target"
    candidates = write_json(tmp_path / "c.json", [gib_row("a", path=sneaky)])
    excluded = write_json(tmp_path / "e.json", [])
    result = run_cli("--candidates", candidates, "--excluded", excluded, "--out-dir", target / "reports")
    assert result.returncode == 2
    assert "overlaps" in result.stderr


def test_a_relative_candidate_path_is_resolved_against_the_working_directory(tmp_path):
    (tmp_path / "target").mkdir()
    candidates = write_json(tmp_path / "c.json", [gib_row("a", path="target")])
    excluded = write_json(tmp_path / "e.json", [])
    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS / "report.py"),
            "--candidates",
            str(candidates),
            "--excluded",
            str(excluded),
            "--out-dir",
            str(tmp_path / "target" / "reports"),
        ],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        check=False,
    )
    assert result.returncode == 2
    assert "overlaps" in result.stderr


def test_rows_that_are_not_filesystem_paths_do_not_break_the_report(tmp_path):
    rows = [
        gib_row("img", path="repo/image:tag", scope="docker", kind="docker-image", unit="docker"),
        gib_row("br", path="refs/heads/old-branch", scope="branches", kind="branch", unit="repo"),
        gib_row("reg", path="HKCU\\Software\\Vendor\\Key", kind="registry", unit="registry"),
    ]
    candidates = write_json(tmp_path / "c.json", rows)
    excluded = write_json(tmp_path / "e.json", [{"path": "HKCU\\Software\\Other", "reason": "owner"}])
    measurements = write_json(tmp_path / "m.json", meas())
    result = run_cli(
        "--candidates",
        candidates,
        "--excluded",
        excluded,
        "--measurements",
        measurements,
        "--out-dir",
        tmp_path / "out",
    )
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "out" / "report.md").is_file()


def test_a_secret_name_with_a_space_is_removed_from_free_text():
    markdown, data = build(
        [gib_row("a", signals=["found C:\\Profile\\App\\User Data\\Default\\Login Data"], rule="see Login Data")]
    )
    assert "Login Data" not in markdown
    assert "Login Data" not in json.dumps(data)
    assert data["candidates"][0]["eligible"] is False
    assert data["redactions"] >= 1


def test_the_code_hash_covers_every_regular_file_but_not_caches(tmp_path):
    folder = tmp_path / "code"
    folder.mkdir()
    (folder / "a.py").write_text("print(1)\n", encoding="utf-8")
    before = report.hash_files([folder])
    (folder / "module.psm1").write_text("function X {}\n", encoding="utf-8")
    after = report.hash_files([folder])
    assert before != after
    (folder / "run.sh").write_text("echo 1\n", encoding="utf-8")
    assert report.hash_files([folder]) != after
    stable = report.hash_files([folder])
    (folder / "__pycache__").mkdir()
    (folder / "__pycache__" / "a.cpython-313.pyc").write_bytes(b"x")
    (folder / ".pytest_cache").mkdir()
    (folder / ".pytest_cache" / "state").write_text("x", encoding="utf-8")
    assert report.hash_files([folder]) == stable


def test_hashes_copied_from_measurements_are_marked_declared():
    hashes = {"code": "a" * 64, "catalog": "b" * 64}
    markdown, data = build([gib_row("a")], measurements=meas(hashes=hashes))
    assert data["header"]["hash_sources"] == {
        "code": "declared",
        "catalog": "declared",
        "config": "missing",
        "criteria": "missing",
    }
    assert "declared" in markdown and "missing" in markdown


def test_hashes_calculated_by_the_report_are_marked_computed():
    hashes = {"code": "a" * 64, "catalog": "b" * 64}
    _, data = build([gib_row("a")], measurements=meas(hashes=hashes), computed=("code",))
    assert data["header"]["hash_sources"]["code"] == "computed"
    assert data["header"]["hash_sources"]["catalog"] == "declared"


def test_cli_marks_the_code_hash_computed_and_a_catalog_hash_declared_without_the_file(tmp_path):
    candidates = write_json(tmp_path / "c.json", [gib_row("a", path=str(tmp_path / "t"))])
    excluded = write_json(tmp_path / "e.json", [])
    measurements = write_json(tmp_path / "m.json", meas(hashes={"catalog": "c" * 64}))
    out_dir = tmp_path / "out"
    result = run_cli(
        "--candidates", candidates, "--excluded", excluded, "--measurements", measurements, "--out-dir", out_dir
    )
    assert result.returncode == 0, result.stderr
    sources = json.loads((out_dir / "report.json").read_text(encoding="utf-8"))["header"]["hash_sources"]
    assert sources["code"] == "computed"
    assert sources["catalog"] == "declared"


def unit_flags(data):
    return {unit["unit"]: unit["contaminated"] for unit in data["units"]}


def test_a_same_volume_quarantine_is_not_counted_as_freed_space():
    rows = [gib_row("q", path="C:\\Caches\\q", result="quarantined", destination_unit="C", allocated_bytes=5 * GIB)]
    measurements = meas(free_before={"C": 100 * GIB}, free_after={"C": 100 * GIB})
    _, data = build(rows, measurements=measurements)
    assert data["alerts"] == []
    assert unit_flags(data)["C"] is False


def test_a_cross_volume_move_counts_on_both_units_without_declared_written_bytes():
    rows = [gib_row("m", path="C:\\Caches\\m", result="moved", destination_unit="D", allocated_bytes=5 * GIB)]
    measurements = meas(free_before={"C": 100 * GIB, "D": 500 * GIB}, free_after={"C": 105 * GIB, "D": 495 * GIB})
    _, data = build(rows, measurements=measurements)
    assert data["alerts"] == []
    assert unit_flags(data) == {"C": False, "D": False}


def test_a_cross_volume_move_still_alerts_when_the_destination_did_not_shrink():
    rows = [gib_row("m", path="C:\\Caches\\m", result="moved", destination_unit="D", allocated_bytes=5 * GIB)]
    measurements = meas(free_before={"C": 100 * GIB, "D": 500 * GIB}, free_after={"C": 105 * GIB, "D": 500 * GIB})
    _, data = build(rows, measurements=measurements)
    assert unit_flags(data)["D"] is True
    assert data["alerts"]


def test_a_deleted_row_keeps_the_original_contamination_rule():
    rows = [gib_row("d", result="deleted", allocated_bytes=5 * GIB)]
    clean = build(rows, measurements=meas(free_before={"C": 100 * GIB}, free_after={"C": 105 * GIB}))[1]
    assert unit_flags(clean)["C"] is False
    dirty = build(rows, measurements=meas(free_before={"C": 100 * GIB}, free_after={"C": 100 * GIB}))[1]
    assert unit_flags(dirty)["C"] is True
