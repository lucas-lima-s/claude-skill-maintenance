from __future__ import annotations

import copy
import importlib.util
import json
import os
import re
import sys
import tomllib
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CATALOG_FILE = ROOT / "config" / "catalog.json"
LOCAL_DENYLIST = ROOT / "hygiene.local.toml"

spec = importlib.util.spec_from_file_location("catalog", ROOT / "scripts" / "catalog.py")
assert spec is not None and spec.loader is not None
catalog = importlib.util.module_from_spec(spec)
sys.modules["catalog"] = catalog
spec.loader.exec_module(catalog)

TODAY = date(2026, 10, 21)
NOW = datetime(2026, 10, 21, 12, 0, 0)
NOW_TS = NOW.timestamp()
DAY = 86400
GENERIC_FORBIDDEN = ("acme-corp", "contoso", "client-x", "internal-repo")


def local_forbidden_terms() -> tuple[str, ...]:
    terms = [part.strip() for part in os.environ.get("HYGIENE_DENYLIST", "").split(",") if part.strip()]
    if LOCAL_DENYLIST.is_file():
        data = tomllib.loads(LOCAL_DENYLIST.read_text(encoding="utf-8"))
        terms.extend(str(item) for item in data.get("patterns") or [])
    return tuple(terms)


FORBIDDEN = GENERIC_FORBIDDEN + local_forbidden_terms()
CATALOG = catalog.load_catalog(CATALOG_FILE, forbidden_terms=FORBIDDEN, today=TODAY)
ENTRIES = CATALOG["entries"]
STATUSES = catalog.validate_catalog(CATALOG, (), TODAY)


def base_entry(**overrides) -> dict:
    entry = {
        "id": "sample-cache",
        "pattern": "%LOCALAPPDATA%\\*\\Cache",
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
    entry.update(overrides)
    return entry


def wrap(*entries: dict) -> dict:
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


def materialize(pattern: str, env: dict[str, str]) -> Path:
    segments = pattern.split("\\")
    path = Path(env[segments[0]])
    for segment in segments[1:]:
        path = path / ("deep" if segment == "**" else segment.replace("*", "x").replace("?", "x"))
    return path


def populate(target: Path, mtime: float, young_mtime: float | None = None) -> list[Path]:
    (target / "sub").mkdir(parents=True)
    files = [target / "a.bin", target / "sub" / "b.bin"]
    for item in files:
        item.write_bytes(b"x" * 10)
        os.utime(item, (mtime, mtime))
    if young_mtime is not None:
        os.utime(files[1], (young_mtime, young_mtime))
    return files


KEEP_NAMES = {"vscode-obsolete-extensions": lambda name: name.replace(".", "_")}


def same_path(left: str | Path, right: str | Path) -> bool:
    return os.path.normcase(os.path.normpath(str(left))) == os.path.normcase(os.path.normpath(str(right)))


def find(results, target: Path, entry_id: str):
    for result in results:
        if same_path(result.path, target) and entry_id in result.entry_ids:
            return result
    return None


def expected_decision(entry: dict) -> str:
    if entry["neverTouch"]:
        return "never-touch"
    if STATUSES[entry["id"]] != "verified":
        return "report-only"
    return "candidate"


def run(paths, cat, env):
    return catalog.match_entries(paths, cat, TODAY, NOW, env=env)


@pytest.mark.parametrize("entry", ENTRIES, ids=[entry["id"] for entry in ENTRIES])
def test_delete_fixture_matches_and_decides(entry, tmp_path):
    env = make_env(tmp_path)
    target = materialize(entry["pattern"], env)
    populate(target, NOW_TS - (entry["minAgeDays"] + 5) * DAY)
    hit = find(run([target], CATALOG, env), target, entry["id"])
    assert hit is not None
    assert hit.decision == expected_decision(entry)
    assert hit.files == (0 if entry["neverTouch"] else 2)
    assert hit.size_bytes == (0 if entry["neverTouch"] else 20)


@pytest.mark.parametrize("entry", ENTRIES, ids=[entry["id"] for entry in ENTRIES])
def test_keep_fixture_does_not_match(entry, tmp_path):
    env = make_env(tmp_path)
    target = materialize(entry["pattern"], env)
    keep = target.with_name(KEEP_NAMES.get(entry["id"], lambda name: "zz-" + name + "-keep")(target.name))
    populate(keep, NOW_TS - (entry["minAgeDays"] + 5) * DAY)
    assert not any(entry["id"] in result.entry_ids for result in run([keep], CATALOG, env))
    segments = entry["pattern"].split("\\")
    elsewhere = (
        tmp_path
        / "elsewhere"
        / Path(*[("deep" if s == "**" else s.replace("*", "x").replace("?", "x")) for s in segments[1:]])
    )
    populate(elsewhere, NOW_TS - (entry["minAgeDays"] + 5) * DAY)
    assert not any(entry["id"] in result.entry_ids for result in run([elsewhere], CATALOG, env))


@pytest.mark.parametrize("entry", ENTRIES, ids=[entry["id"] for entry in ENTRIES])
def test_young_file_vetoes_the_folder(entry, tmp_path):
    env = make_env(tmp_path)
    target = materialize(entry["pattern"], env)
    old = NOW_TS - (entry["minAgeDays"] + 5) * DAY
    young = NOW_TS - entry["minAgeDays"] * DAY + 3600
    populate(target, old, young_mtime=young)
    hit = find(run([target], CATALOG, env), target, entry["id"])
    assert hit is not None
    if entry["neverTouch"]:
        assert hit.decision == "never-touch"
    elif STATUSES[entry["id"]] != "verified":
        assert hit.decision == "report-only"
    else:
        assert hit.decision == "vetoed"
        assert "newer than" in hit.reason


def test_file_exactly_at_minimum_age_is_not_a_veto(tmp_path):
    env = make_env(tmp_path)
    cat = wrap(base_entry())
    target = tmp_path / "local" / "app" / "Cache"
    populate(target, NOW_TS - 30 * DAY)
    assert run([target], cat, env)[0].decision == "candidate"


def test_age_is_checked_file_by_file_across_nested_folders(tmp_path):
    env = make_env(tmp_path)
    cat = wrap(base_entry())
    target = tmp_path / "local" / "app" / "Cache"
    files = populate(target, NOW_TS - 90 * DAY)
    deep = target / "sub" / "deeper"
    deep.mkdir()
    fresh = deep / "fresh.bin"
    fresh.write_bytes(b"y")
    os.utime(fresh, (NOW_TS - DAY, NOW_TS - DAY))
    result = run([target], cat, env)[0]
    assert result.decision == "vetoed"
    assert "fresh.bin" in result.reason
    assert len(files) == 2


def test_file_inside_a_matched_folder_resolves_to_the_folder(tmp_path):
    env = make_env(tmp_path)
    cat = wrap(base_entry())
    target = tmp_path / "local" / "app" / "Cache"
    files = populate(target, NOW_TS - 90 * DAY)
    results = run([files[1]], cat, env)
    assert len(results) == 1
    assert same_path(results[0].path, target)
    assert results[0].decision == "candidate"


def test_matching_is_case_insensitive(tmp_path):
    env = make_env(tmp_path)
    cat = wrap(base_entry())
    target = tmp_path / "local" / "app" / "Cache"
    populate(target, NOW_TS - 90 * DAY)
    shouted = str(target).upper()
    results = run([shouted], cat, env)
    assert results
    assert "sample-cache" in results[0].entry_ids


def test_double_star_matches_zero_and_many_segments(tmp_path):
    env = make_env(tmp_path)
    cat = wrap(base_entry(pattern="%REPOS_ROOT%\\**\\.turbo", id="deep-turbo"))
    shallow = tmp_path / "repos" / ".turbo"
    nested = tmp_path / "repos" / "a" / "b" / ".turbo"
    for target in (shallow, nested):
        populate(target, NOW_TS - 90 * DAY)
    results = run([shallow, nested], cat, env)
    assert {os.path.normcase(r.path) for r in results} == {
        os.path.normcase(str(shallow)),
        os.path.normcase(str(nested)),
    }


def test_unreadable_root_is_doubt_not_candidate(tmp_path):
    env = make_env(tmp_path)
    cat = wrap(base_entry())
    ghost = tmp_path / "local" / "app" / "Cache"
    result = run([ghost], cat, env)[0]
    assert result.decision == "vetoed"
    assert result.reason == "unreadable"


def test_link_inside_the_folder_vetoes_it(tmp_path):
    env = make_env(tmp_path)
    cat = wrap(base_entry())
    target = tmp_path / "local" / "app" / "Cache"
    populate(target, NOW_TS - 90 * DAY)
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        os.symlink(outside, target / "link", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available here")
    result = run([target], cat, env)[0]
    assert result.decision == "vetoed"
    assert result.reason == "link"


def test_secret_shaped_ancestor_is_denied_even_when_the_pattern_is_valid(tmp_path):
    env = make_env(tmp_path)
    cat = wrap(base_entry(pattern="%USERPROFILE%\\*\\Cache", id="profile-cache"))
    target = tmp_path / "profile" / ".ssh" / "Cache"
    populate(target, NOW_TS - 90 * DAY)
    result = run([target], cat, env)[0]
    assert result.decision == "denied"


def test_draft_entry_only_reports_and_is_never_a_candidate(tmp_path):
    env = make_env(tmp_path)
    cat = wrap(base_entry(status="draft"))
    target = tmp_path / "local" / "app" / "Cache"
    populate(target, NOW_TS - 90 * DAY)
    result = run([target], cat, env)[0]
    assert result.decision == "report-only"
    assert "draft" in result.reason
    assert result.files == 2


def test_stale_verification_only_reports(tmp_path):
    env = make_env(tmp_path)
    stale = (TODAY - timedelta(days=181)).isoformat()
    cat = wrap(base_entry(lastVerified=stale))
    target = tmp_path / "local" / "app" / "Cache"
    populate(target, NOW_TS - 90 * DAY)
    result = run([target], cat, env)[0]
    assert result.decision == "report-only"
    assert "stale" in result.reason


@pytest.mark.parametrize(
    ("days", "expected"),
    [(0, "verified"), (179, "verified"), (180, "verified"), (181, "stale"), (400, "stale")],
)
def test_verification_expires_after_180_days(days, expected):
    stamp = (TODAY - timedelta(days=days)).isoformat()
    assert catalog.effective_status(base_entry(lastVerified=stamp), TODAY) == expected


def test_draft_stays_draft_regardless_of_date():
    assert catalog.effective_status(base_entry(status="draft", lastVerified="2020-01-01"), TODAY) == "draft"


def test_never_touch_beats_a_candidate_on_the_same_root(tmp_path):
    env = make_env(tmp_path)
    cat = wrap(
        base_entry(id="plain-cache"),
        base_entry(id="guarded-cache", exempt=False, neverTouch=True),
    )
    target = tmp_path / "local" / "app" / "Cache"
    populate(target, NOW_TS - 90 * DAY)
    results = run([target], cat, env)
    assert len(results) == 1
    assert results[0].decision == "never-touch"
    assert results[0].entry_ids == ("guarded-cache", "plain-cache")


def test_placeholder_root_itself_is_never_matched(tmp_path):
    env = make_env(tmp_path)
    cat = wrap(base_entry(pattern="%LOCALAPPDATA%\\**\\Cache", id="deep-cache"))
    results = run([tmp_path / "local"], cat, env)
    assert results == []


def test_invalid_catalog_never_reaches_matching(tmp_path):
    env = make_env(tmp_path)
    cat = wrap(base_entry(pattern="%USERPROFILE%\\.ssh"))
    with pytest.raises(catalog.CatalogError):
        run([tmp_path / "profile" / ".ssh"], cat, env)


def test_unset_placeholder_means_no_match(tmp_path):
    env = make_env(tmp_path)
    env["%LOCALAPPDATA%"] = ""
    cat = wrap(base_entry())
    target = tmp_path / "local" / "app" / "Cache"
    populate(target, NOW_TS - 90 * DAY)
    assert run([target], cat, env) == []


BAD_PATTERNS = [
    "C:\\Cache\\x",
    "D:/Cache/x",
    "%LOCALAPPDATA%\\C:\\x",
    "%USERPROFILE%\\Users\\x",
    "%LOCALAPPDATA%/Users/x",
    "LocalAppData\\Foo",
    "Foo\\Cache",
    "%WINDIR%\\Temp",
    "%TEMP%\\x",
    "%USERPROFILE%\\.ssh",
    "%USERPROFILE%\\.SSH\\keys",
    "%USERPROFILE%\\proj\\.ssh\\cache",
    "%USERPROFILE%\\.aws",
    "%USERPROFILE%\\*",
    "%USERPROFILE%\\.*",
    "%USERPROFILE%\\**",
    "%USERPROFILE%",
    "%USERPROFILE%\\",
    "%LOCALAPPDATA%",
    "%LOCALAPPDATA%\\Foo\\Login Data",
    "%LOCALAPPDATA%\\Foo\\Cookies",
    "%USERPROFILE%\\proj\\.env",
    "%USERPROFILE%\\proj\\.env.local",
    "%USERPROFILE%\\proj\\.env*",
    "%USERPROFILE%\\*.pem",
    "%USERPROFILE%\\a\\server.pem",
    "%USERPROFILE%\\a\\id.key",
    "%USERPROFILE%\\a\\*.key",
    "%LOCALAPPDATA%\\..\\x",
    "%LOCALAPPDATA%\\.\\x",
    "%LOCALAPPDATA%\\a\\",
    "%LOCALAPPDATA%\\a\\\\b",
    "\\\\server\\share\\x",
    "%LOCALAPPDATA%\\a[b]c",
    "%LOCALAPPDATA%\\a**b\\c",
    "%LOCALAPPDATA%\\%APPDATA%\\x",
    "%LOCALAPPDATA%\\trailing.\\x",
    "%LOCALAPPDATA%\\trailing \\x",
    "",
]


@pytest.mark.parametrize("pattern", BAD_PATTERNS)
def test_validator_rejects_unsafe_patterns(pattern):
    with pytest.raises(catalog.CatalogError):
        catalog.validate_catalog(wrap(base_entry(pattern=pattern)), (), TODAY)


@pytest.mark.parametrize(
    "pattern",
    [
        "%LOCALAPPDATA%\\*\\GPUCache",
        "%APPDATA%\\**\\Service Worker\\CacheStorage",
        "%PROGRAMDATA%\\Foo\\Bar",
        "%USERPROFILE%\\.cache\\pre-commit",
        "%REPOS_ROOT%\\**\\.turbo",
        "%LOCALAPPDATA%\\*-updater",
        "%LOCALAPPDATA%\\*\\app-*",
        "%USERPROFILE%/forward/slashes",
    ],
)
def test_validator_accepts_generic_patterns(pattern):
    catalog.validate_catalog(wrap(base_entry(pattern=pattern)), (), TODAY)


def test_validator_rejects_duplicate_ids():
    with pytest.raises(catalog.CatalogError, match="duplicate id"):
        catalog.validate_catalog(wrap(base_entry(), base_entry(pattern="%APPDATA%\\*\\Cache")), (), TODAY)


@pytest.mark.parametrize("field", ["notes", "pattern", "id"])
def test_validator_rejects_forbidden_terms_case_insensitively(field):
    overrides = {
        "notes": {"notes": "Belongs to the Client-X mobile app."},
        "pattern": {"pattern": "%LOCALAPPDATA%\\Client-X\\Cache"},
        "id": {"id": "client-x-cache"},
    }[field]
    with pytest.raises(catalog.CatalogError, match="forbidden term"):
        catalog.validate_catalog(wrap(base_entry(**overrides)), ("client-x",), TODAY)


def test_validator_ignores_empty_forbidden_terms():
    catalog.validate_catalog(wrap(base_entry()), ("", ""), TODAY)


def test_validator_rejects_never_touch_with_exempt():
    with pytest.raises(catalog.CatalogError, match="neverTouch"):
        catalog.validate_catalog(wrap(base_entry(neverTouch=True, exempt=True)), (), TODAY)


@pytest.mark.parametrize(
    "overrides",
    [
        {"type": "junk"},
        {"regenCost": "free"},
        {"ownerCheck": "ask"},
        {"status": "approved"},
        {"minAgeDays": 0},
        {"minAgeDays": -3},
        {"minAgeDays": True},
        {"minAgeDays": "30"},
        {"minAgeDays": 99999},
        {"exempt": "yes"},
        {"neverTouch": 0},
        {"id": "Not_Kebab"},
        {"id": "-leading"},
        {"lastVerified": "20261001"},
        {"lastVerified": "2026-13-40"},
        {"lastVerified": "2099-01-01"},
        {"notes": 5},
        {"notes": "See C:\\Windows\\Temp for details."},
        {"notes": "Lives under Users\\someone."},
    ],
)
def test_validator_rejects_malformed_entries(overrides):
    with pytest.raises(catalog.CatalogError):
        catalog.validate_catalog(wrap(base_entry(**overrides)), (), TODAY)


def test_validator_rejects_missing_and_unknown_keys():
    missing = base_entry()
    del missing["ownerCheck"]
    with pytest.raises(catalog.CatalogError, match="missing keys"):
        catalog.validate_catalog(wrap(missing), (), TODAY)
    with pytest.raises(catalog.CatalogError, match="unknown keys"):
        catalog.validate_catalog(wrap(base_entry(surprise=1)), (), TODAY)


@pytest.mark.parametrize(
    "document", [[], "text", {"entries": []}, {"schemaVersion": 2, "entries": []}, {"schemaVersion": 1}]
)
def test_validator_rejects_bad_documents(document):
    with pytest.raises(catalog.CatalogError):
        catalog.validate_catalog(document, (), TODAY)


def test_validator_reports_every_problem_at_once():
    bad = wrap(base_entry(pattern="C:\\x", type="junk"), base_entry(id="second", pattern="%USERPROFILE%\\.ssh"))
    with pytest.raises(catalog.CatalogError) as caught:
        catalog.validate_catalog(bad, (), TODAY)
    assert len(caught.value.errors) >= 3


def write_json(path: Path, document: object) -> Path:
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


@pytest.mark.parametrize(
    "pattern", ["%USERPROFILE%\\.ssh", "%USERPROFILE%\\.ssh\\keys", "%USERPROFILE%", "%USERPROFILE%\\*"]
)
def test_ssh_or_profile_root_pattern_does_not_even_load(tmp_path, pattern):
    path = write_json(tmp_path / "catalog.json", wrap(base_entry(pattern=pattern)))
    with pytest.raises(catalog.CatalogError):
        catalog.load_catalog(path, today=TODAY)


def test_secret_shaped_local_entry_does_not_load_either(tmp_path):
    base = write_json(tmp_path / "catalog.json", wrap(base_entry()))
    local = write_json(
        tmp_path / "catalog.local.json", wrap(base_entry(id="local-secret", pattern="%LOCALAPPDATA%\\x\\Cookies"))
    )
    with pytest.raises(catalog.CatalogError):
        catalog.load_catalog(base, local, today=TODAY)


def test_load_merges_local_entries(tmp_path):
    base = write_json(tmp_path / "catalog.json", wrap(base_entry()))
    local = write_json(
        tmp_path / "catalog.local.json", wrap(base_entry(id="local-cache", pattern="%APPDATA%\\Machine\\Cache"))
    )
    merged = catalog.load_catalog(base, local, today=TODAY)
    assert [entry["id"] for entry in merged["entries"]] == ["sample-cache", "local-cache"]
    assert merged["schemaVersion"] == 1


def test_load_rejects_local_id_colliding_with_base(tmp_path):
    base = write_json(tmp_path / "catalog.json", wrap(base_entry()))
    local = write_json(tmp_path / "catalog.local.json", wrap(base_entry(pattern="%APPDATA%\\Other\\Cache")))
    with pytest.raises(catalog.CatalogError, match="duplicate id"):
        catalog.load_catalog(base, local, today=TODAY)


def test_load_ignores_a_missing_local_file(tmp_path):
    base = write_json(tmp_path / "catalog.json", wrap(base_entry()))
    merged = catalog.load_catalog(base, tmp_path / "absent.json", today=TODAY)
    assert len(merged["entries"]) == 1


def test_forbidden_terms_apply_to_the_versioned_file_only(tmp_path):
    base = write_json(tmp_path / "catalog.json", wrap(base_entry()))
    local = write_json(
        tmp_path / "catalog.local.json",
        wrap(base_entry(id="local-cache", pattern="%APPDATA%\\Client-X\\Cache")),
    )
    merged = catalog.load_catalog(base, local, forbidden_terms=("client-x",), today=TODAY)
    assert len(merged["entries"]) == 2
    tainted = write_json(tmp_path / "tainted.json", wrap(base_entry(notes="client-x only")))
    with pytest.raises(catalog.CatalogError, match="forbidden term"):
        catalog.load_catalog(tainted, forbidden_terms=("client-x",), today=TODAY)


def test_load_rejects_invalid_json(tmp_path):
    path = tmp_path / "catalog.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(catalog.CatalogError, match="invalid JSON"):
        catalog.load_catalog(path, today=TODAY)


def test_load_requires_the_versioned_file(tmp_path):
    with pytest.raises(FileNotFoundError):
        catalog.load_catalog(tmp_path / "absent.json", today=TODAY)


REQUIRED_PATTERN_FRAGMENTS = [
    "*-updater",
    "\\Crashpad",
    "\\GPUCache",
    "\\Code Cache",
    "Service Worker\\CacheStorage",
    "NVIDIA\\DXCache",
    "CachedExtensionVSIXs",
    "npm-cache\\_cacache",
    "pnpm-cache",
    "uv\\cache",
    "pypoetry\\Cache\\cache",
    "pypoetry\\Cache\\artifacts",
    "pypoetry\\Cache\\virtualenvs",
    ".sonar\\cache",
    ".gradle\\wrapper\\dists",
    ".gradle\\daemon",
    ".gradle\\caches",
    ".gradle\\gradle.properties",
    ".gradle\\init.d",
    ".gradle\\scripts",
    ".bun\\bin\\*.outdated",
    ".vscode\\extensions\\.????????-????-????-????-????????????",
    ".vscode\\extensions\\*.*-*.*",
    "vscode-remote-wsl\\stable",
    "pypa",
    "node-gyp",
    "Cypress",
    "pre-commit",
    ".sonarlint",
    ".turbo",
    ".mypy_cache",
    "__pycache__",
    "CrashDumps",
    "game_crash",
    "app-*",
    "ota-artifacts",
    "INetCache",
]


@pytest.mark.parametrize("fragment", REQUIRED_PATTERN_FRAGMENTS)
def test_versioned_catalog_covers_the_recurring_families(fragment):
    assert any(fragment in entry["pattern"] for entry in ENTRIES)


def decisions_for(tmp_path: Path, relative: str, age_days: int = 90) -> dict[str, str]:
    env = make_env(tmp_path)
    root, *rest = relative.split("\\")
    target = Path(env[root]).joinpath(*rest)
    populate(target, NOW_TS - age_days * DAY)
    return {entry_id: result.decision for result in run([target], CATALOG, env) for entry_id in result.entry_ids}


def test_poetry_cache_parent_and_virtualenvs_are_never_targets(tmp_path):
    env = make_env(tmp_path)
    parent = Path(env["%LOCALAPPDATA%"]) / "pypoetry" / "Cache"
    populate(parent, NOW_TS - 90 * DAY)
    assert run([parent], CATALOG, env) == []
    environment = parent / "virtualenvs" / "project-py3.12"
    populate(environment, NOW_TS - 90 * DAY)
    results = run([environment], CATALOG, env)
    assert [result.decision for result in results] == ["never-touch"]
    assert results[0].entry_ids == ("poetry-virtualenvs",)
    assert results[0].path.endswith("virtualenvs")


def test_poetry_download_caches_are_candidates_only_when_aged(tmp_path):
    for name, entry_id in (("cache", "poetry-cache"), ("artifacts", "poetry-artifacts-cache")):
        scratch = tmp_path / name
        scratch.mkdir()
        assert decisions_for(scratch, f"%LOCALAPPDATA%\\pypoetry\\Cache\\{name}") == {entry_id: "candidate"}
        young = tmp_path / f"young-{name}"
        young.mkdir()
        assert decisions_for(young, f"%LOCALAPPDATA%\\pypoetry\\Cache\\{name}", age_days=3) == {entry_id: "vetoed"}


@pytest.mark.parametrize("name", ["gradle.properties", "init.d", "scripts"])
def test_gradle_user_configuration_is_never_touch(tmp_path, name):
    decisions = decisions_for(tmp_path, f"%USERPROFILE%\\.gradle\\{name}")
    assert set(decisions.values()) == {"never-touch"}


@pytest.mark.parametrize("relative", [".gradle", ".gradle\\wrapper", ".gradle\\native", ".gradle\\wrapper\\other"])
def test_gradle_roots_and_unlisted_children_match_nothing(tmp_path, relative):
    env = make_env(tmp_path)
    target = Path(env["%USERPROFILE%"]).joinpath(*relative.split("\\"))
    populate(target, NOW_TS - 90 * DAY)
    assert run([target], CATALOG, env) == []


def test_gradle_dists_and_daemon_are_candidates_and_caches_only_report(tmp_path):
    first = tmp_path / "a"
    second = tmp_path / "b"
    third = tmp_path / "c"
    for folder in (first, second, third):
        folder.mkdir()
    assert decisions_for(first, "%USERPROFILE%\\.gradle\\wrapper\\dists") == {"gradle-wrapper-dists": "candidate"}
    assert decisions_for(second, "%USERPROFILE%\\.gradle\\daemon") == {"gradle-daemon": "candidate"}
    assert decisions_for(third, "%USERPROFILE%\\.gradle\\caches") == {"gradle-caches": "report-only"}


def test_bun_outdated_binaries_match_by_suffix_only(tmp_path):
    env = make_env(tmp_path)
    folder = Path(env["%USERPROFILE%"]) / ".bun" / "bin"
    folder.mkdir(parents=True)
    old = NOW_TS - 90 * DAY
    paths = {name: folder / name for name in ("bun.exe.outdated", "bunx.exe.outdated", "bun.exe", "bunx.exe")}
    for path in paths.values():
        path.write_bytes(b"x")
        os.utime(path, (old, old))
    results = run(list(paths.values()), CATALOG, env)
    assert {Path(result.path).name for result in results} == {"bun.exe.outdated", "bunx.exe.outdated"}
    assert {result.decision for result in results} == {"candidate"}


def test_interrupted_vscode_install_is_a_candidate_and_installed_extensions_are_not(tmp_path):
    env = make_env(tmp_path)
    extensions = Path(env["%USERPROFILE%"]) / ".vscode" / "extensions"
    temporary = extensions / ".261fefd9-b4ff-4cdf-839e-d4a02e7d40b6"
    installed = extensions / "publisher.tool-1.2.3"
    short = extensions / ".261fefd9-b4ff-4cdf-839e-d4a02e7d40"
    for folder in (temporary, installed, short):
        populate(folder, NOW_TS - 90 * DAY)
    by_name = {Path(result.path).name: result for result in run([temporary, installed, short], CATALOG, env)}
    assert by_name[temporary.name].entry_ids == ("vscode-interrupted-extension-install",)
    assert by_name[temporary.name].decision == "candidate"
    assert by_name[installed.name].entry_ids == ("vscode-obsolete-extensions",)
    assert by_name[installed.name].decision == "report-only"
    assert short.name not in by_name


def test_vscode_installed_extension_is_never_a_candidate_even_when_old(tmp_path):
    env = make_env(tmp_path)
    folder = Path(env["%USERPROFILE%"]) / ".vscode" / "extensions" / "ms-python.python-2024.2.1-win32-x64"
    populate(folder, NOW_TS - 900 * DAY)
    results = run([folder], CATALOG, env)
    assert [result.decision for result in results] == ["report-only"]


def test_interrupted_vscode_install_is_vetoed_by_a_single_young_file(tmp_path):
    env = make_env(tmp_path)
    folder = Path(env["%USERPROFILE%"]) / ".vscode" / "extensions" / ".261fefd9-b4ff-4cdf-839e-d4a02e7d40b6"
    populate(folder, NOW_TS - 90 * DAY, young_mtime=NOW_TS - DAY)
    result = run([folder], CATALOG, env)[0]
    assert result.decision == "vetoed"
    assert "newer than" in result.reason


def test_vscode_remote_server_cache_is_only_the_stable_folder(tmp_path):
    env = make_env(tmp_path)
    root = Path(env["%USERPROFILE%"]) / "vscode-remote-wsl"
    stable = root / "stable"
    other = root / "insiders"
    for folder in (stable, other):
        populate(folder, NOW_TS - 90 * DAY)
    results = run([root, stable, other], CATALOG, env)
    assert [Path(result.path).name for result in results] == ["stable"]
    assert results[0].decision == "candidate"


def test_local_catalog_when_present_loads_with_the_versioned_one():
    local = ROOT / "config" / "catalog.local.json"
    if not local.is_file():
        pytest.skip("no local catalog on this machine")
    merged = catalog.load_catalog(CATALOG_FILE, local, forbidden_terms=FORBIDDEN, today=TODAY)
    assert len(merged["entries"]) > len(ENTRIES)


def test_versioned_catalog_is_generic_and_clean():
    text = CATALOG_FILE.read_text(encoding="utf-8")
    assert not re.search(r"[A-Za-z]:[\\/]", text)
    assert not re.search(r"users[\\/]", text, re.IGNORECASE)
    assert "\u2014" not in text
    assert text.isascii()
    lowered = text.lower()
    for term in FORBIDDEN:
        assert term.lower() not in lowered, term


def test_versioned_catalog_entries_use_only_placeholders_and_keep_the_contract():
    assert CATALOG["schemaVersion"] == 1
    assert len(ENTRIES) >= 40
    for entry in ENTRIES:
        assert tuple(entry) == catalog.ENTRY_KEYS
        assert entry["pattern"].split("\\")[0] in catalog.PLACEHOLDERS
        assert not (entry["neverTouch"] and entry["exempt"])


def test_versioned_catalog_has_draft_and_never_touch_entries():
    assert any(entry["status"] == "draft" for entry in ENTRIES)
    assert any(entry["neverTouch"] for entry in ENTRIES)


def test_local_catalog_name_is_documented_for_gitignore():
    text = (ROOT / "references" / "catalog.md").read_text(encoding="utf-8")
    assert "config/catalog.local.json" in text
    assert "gitignored" in text
    assert "\u2014" not in text


def test_deepcopy_of_a_catalog_validates_identically():
    clone = copy.deepcopy(CATALOG)
    assert catalog.validate_catalog(clone, (), TODAY) == STATUSES


LIVE_AGENT_STATE = {
    ".claude/plugins/cache/market/plugin/1.0.0": "agent-cli-plugins",
    ".claude/plugins/installed_plugins.json": "agent-cli-plugins",
    ".claude/settings.json": "agent-cli-settings",
    ".claude/settings.local.json": "agent-cli-settings",
    ".claude/sessions/4242.json": "agent-cli-live-sessions",
    ".codex/auth.json": "codex-auth",
    ".codex/config.toml": "codex-config",
    ".codex/sqlite/state.db": "codex-state-database",
    ".codex/.codex-global-state.json": "codex-global-state",
}

NOT_LIVE_AGENT_STATE = (
    ".claude/projects/workspace/transcript.jsonl",
    ".codex/sessions/2026/10/01/rollout.jsonl",
    ".claude/cache/old.bin",
    ".claude/settings-backup/old.json",
)


@pytest.mark.parametrize("relative", sorted(LIVE_AGENT_STATE))
def test_live_agent_tool_state_is_never_touch(relative, tmp_path):
    env = make_env(tmp_path)
    target = Path(env["%USERPROFILE%"]) / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"state")
    results = run([target], CATALOG, env)
    assert results, relative
    assert all(result.decision == "never-touch" for result in results)
    assert any(LIVE_AGENT_STATE[relative] in result.entry_ids for result in results)


@pytest.mark.parametrize("relative", NOT_LIVE_AGENT_STATE)
def test_transcripts_and_caches_next_to_live_state_are_not_never_touch(relative, tmp_path):
    env = make_env(tmp_path)
    target = Path(env["%USERPROFILE%"]) / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"old")
    assert not any(result.decision == "never-touch" for result in run([target], CATALOG, env))


def test_live_agent_state_entries_are_report_only_and_never_exempt():
    ids = set(LIVE_AGENT_STATE.values())
    found = {entry["id"]: entry for entry in ENTRIES if entry["id"] in ids}
    assert set(found) == ids
    for entry in found.values():
        assert entry["neverTouch"] is True and entry["exempt"] is False
        assert STATUSES[entry["id"]] == "verified"
    patterns = {entry["pattern"].lower() for entry in ENTRIES if entry["neverTouch"]}
    assert r"%userprofile%\.claude\projects" not in patterns
    assert r"%userprofile%\.codex\sessions" not in patterns
