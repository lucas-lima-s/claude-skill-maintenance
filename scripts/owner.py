from __future__ import annotations

import json
import math
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

REQUIRED_COLLECTORS = (
    "uninstall",
    "services",
    "scheduled_tasks",
    "shortcuts",
    "processes",
    "appx",
    "tool_paths",
    "references",
    "link",
)
PATH_ACCESS_STATES = ("present", "absent", "denied")
APPX_STATES = ("none", "match", "unchecked")
LINK_STATES = ("none", "live_link", "broken_link", "hardlink")
ROOT_KINDS = ("appdata", "programdata", "program_files")
SHARED_ROOT_KINDS = ("programdata", "program_files")
DEFAULT_ALLOWED_AGE_DAYS = 30
DEFAULT_STALE_OWNER_DAYS = 30
ELEVATED_AGE_FACTOR = 2
LEVEL_NONE = 0
LEVEL_REVIEW = 1
LEVEL_STANDARD = 2
LEVEL_ELEVATED = 3
LONG_PATH_PREFIXES = ("\\\\?\\", "\\\\.\\")
UNC_LONG_PREFIX = "\\\\?\\unc\\"


def _normalize(path: Any) -> str:
    text = str(path).strip().replace("/", "\\")
    lowered = text.casefold()
    if lowered.startswith(UNC_LONG_PREFIX):
        text = "\\\\" + text[len(UNC_LONG_PREFIX) :]
    elif lowered.startswith(LONG_PATH_PREFIXES):
        text = text[4:]
    segments = [segment if segment in (".", "..") else segment.rstrip(". ") for segment in text.split("\\")]
    return "\\".join(segments).rstrip("\\").casefold()


def _related(left: Any, right: Any) -> bool:
    a = _normalize(left)
    b = _normalize(right)
    if not a or not b:
        return False
    return a == b or a.startswith(b + "\\") or b.startswith(a + "\\")


def _basename(path: Any) -> str:
    return _normalize(path).rsplit("\\", 1)[-1]


def _add(items: list[str], value: str) -> None:
    if value not in items:
        items.append(value)


def _entries(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, (str, bytes, Mapping)):
        return [value]
    if isinstance(value, Iterable):
        return list(value)
    return [value]


def _field(entry: Any, key: str) -> Any:
    if isinstance(entry, Mapping):
        return entry.get(key)
    return None


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


COLLECTOR_FACTS = {
    "uninstall": ("uninstall_entries_match",),
    "services": ("services",),
    "scheduled_tasks": ("scheduled_tasks",),
    "shortcuts": ("shortcuts",),
    "processes": ("running_processes",),
    "appx": ("appx_family",),
    "tool_paths": ("tool_paths",),
    "references": ("registry_references", "config_references"),
    "link": ("link_state",),
}
ALWAYS_REQUIRED_FACTS = (
    "path",
    "path_depth_ok",
    "root_kind",
    "windows_installer_dirs",
    "public_windows_folder_list",
    "parent_of_active_program",
    "other_account",
    "secret_shape",
    "name_short_or_generic",
)
BOOLEAN_FACTS = (
    "path_depth_ok",
    "parent_of_active_program",
    "other_account",
    "secret_shape",
    "name_short_or_generic",
    "independence_proven",
    "independent_proof",
)
TEXT_LIST_FACTS = (
    "tool_paths",
    "windows_installer_dirs",
    "public_windows_folder_list",
    "registry_references",
    "config_references",
)
RECORD_LIST_FACTS = ("services", "scheduled_tasks", "shortcuts")
UNINSTALL_FLAGS = ("exact", "name_prefix", "icon_or_command")


def _is_list(value: Any) -> bool:
    return isinstance(value, (list, tuple))


def _is_text_item(value: Any) -> bool:
    return isinstance(value, str)


def _valid_uninstall(value: Any) -> bool:
    if not isinstance(value, Mapping):
        return False
    if set(value) != set(UNINSTALL_FLAGS):
        return False
    return all(isinstance(value[flag], bool) for flag in UNINSTALL_FLAGS)


def _valid_record_list(key: str, value: Any) -> bool:
    if not _is_list(value) or not all(isinstance(item, Mapping) for item in value):
        return False
    if key == "services":
        return all(
            isinstance(item.get("kernel_driver", False), bool) and isinstance(item.get("start", ""), str)
            for item in value
        )
    return all(item.get("target_exists") is None or isinstance(item.get("target_exists"), bool) for item in value)


def _valid_fact(key: str, value: Any) -> bool:
    if key == "uninstall_entries_match":
        return _valid_uninstall(value)
    if key in RECORD_LIST_FACTS:
        return _valid_record_list(key, value)
    if key == "running_processes":
        return _is_list(value) and all(isinstance(item, (str, Mapping)) for item in value)
    if key in TEXT_LIST_FACTS:
        return _is_list(value) and all(_is_text_item(item) for item in value)
    if key in BOOLEAN_FACTS:
        return isinstance(value, bool)
    if key == "path":
        return value is None or isinstance(value, str)
    if key == "root_kind":
        return isinstance(value, str)
    if key in ("appx_family", "link_state"):
        return isinstance(value, str)
    return True


OPTIONAL_FACTS = (
    "path_access",
    "collector_status",
    "independence_proven",
    "independent_proof",
    "age_days",
    "allowed_age",
    "last_write_sentinel",
    "stale_owner_days",
)
KNOWN_FACTS = frozenset(
    (*ALWAYS_REQUIRED_FACTS, *(key for keys in COLLECTOR_FACTS.values() for key in keys), *OPTIONAL_FACTS)
)


def invalid_facts(facts: Mapping[str, Any]) -> list[str]:
    invalid: list[str] = []
    for key in sorted(str(item) for item in facts if item not in KNOWN_FACTS):
        _add(invalid, key)
    status = facts.get("collector_status")
    for key in ALWAYS_REQUIRED_FACTS:
        if key not in facts or not _valid_fact(key, facts[key]):
            _add(invalid, key)
    if isinstance(status, Mapping):
        for collector, keys in COLLECTOR_FACTS.items():
            if status.get(collector) != "ok":
                continue
            for key in keys:
                if key not in facts or not _valid_fact(key, facts[key]):
                    _add(invalid, key)
    for key in ("independence_proven", "independent_proof"):
        if key in facts and not _valid_fact(key, facts[key]):
            _add(invalid, key)
    for key in ("age_days", "last_write_sentinel"):
        value = facts.get(key)
        if value is not None and _number(value) is None:
            _add(invalid, key)
    for key in ("allowed_age", "stale_owner_days"):
        if key in facts and facts[key] is not None and _number(facts[key]) is None:
            _add(invalid, key)
    return invalid


def _result(verdict: str, level: int, signals: list[str], vetoes: list[str]) -> dict[str, Any]:
    return {"verdict": verdict, "level": level, "signals": list(signals), "vetoes": list(vetoes)}


def _collect_uninstall(facts: Mapping[str, Any], signals: list[str], vetoes: list[str], downgrades: list[str]) -> None:
    match = facts.get("uninstall_entries_match") or {}
    exact = bool(_field(match, "exact"))
    hint = bool(_field(match, "icon_or_command"))
    prefix = bool(_field(match, "name_prefix"))
    if exact:
        _add(vetoes, "uninstall_entry_exact")
    if hint:
        _add(vetoes, "uninstall_entry_icon_or_command")
    if prefix:
        _add(signals, "uninstall_name_prefix_match")
        if not (exact or hint):
            _add(downgrades, "uninstall_name_prefix_match")


def _collect_services(facts: Mapping[str, Any], vetoes: list[str]) -> None:
    for service in _entries(facts.get("services")):
        if _field(service, "kernel_driver"):
            _add(vetoes, "kernel_driver_service")
        elif _field(service, "start") == "auto":
            _add(vetoes, "auto_start_service")
        else:
            _add(vetoes, "service_registered")


def _collect_targets(
    entries: Any,
    veto: str,
    missing_signal: str,
    signals: list[str],
    vetoes: list[str],
    doubts: list[str],
) -> None:
    for entry in _entries(entries):
        exists = _field(entry, "target_exists")
        if exists is True:
            _add(vetoes, veto)
        elif exists is False:
            _add(signals, missing_signal)
        else:
            _add(doubts, f"{veto}_target_unverified")


def _collect_paths(facts: Mapping[str, Any], vetoes: list[str], doubts: list[str]) -> None:
    path = facts.get("path")
    if not path:
        _add(doubts, "path_missing")
        return
    if any(_related(path, item) for item in _entries(facts.get("tool_paths"))):
        _add(vetoes, "tool_managed_path")
    if any(_related(path, item) for item in _entries(facts.get("windows_installer_dirs"))):
        _add(vetoes, "windows_installer_path")
    public_names = {_normalize(item) for item in _entries(facts.get("public_windows_folder_list"))}
    if _basename(path) in public_names:
        _add(vetoes, "public_windows_folder")


def _collect_state(
    facts: Mapping[str, Any], signals: list[str], vetoes: list[str], doubts: list[str], downgrades: list[str]
) -> None:
    appx = facts.get("appx_family", "none")
    if appx not in APPX_STATES:
        _add(doubts, "invalid_fact:appx_family")
    elif appx == "match":
        _add(vetoes, "appx_package_owner")
    elif appx == "unchecked":
        _add(downgrades, "appx_unchecked_no_admin")

    link = facts.get("link_state", "none")
    if link not in LINK_STATES:
        _add(doubts, "invalid_fact:link_state")
    elif link == "live_link":
        _add(vetoes, "live_link")
    elif link == "hardlink":
        _add(vetoes, "hardlink_left_and_reported")
    elif link == "broken_link":
        _add(signals, "remove_link_only")

    if facts.get("parent_of_active_program"):
        _add(vetoes, "parent_of_active_program")
    if facts.get("other_account"):
        _add(vetoes, "other_account")
    if facts.get("secret_shape"):
        _add(vetoes, "secret_shape")


def _collect_collectors(facts: Mapping[str, Any], doubts: list[str]) -> None:
    status = facts.get("collector_status") or {}
    for name in REQUIRED_COLLECTORS:
        state = status.get(name, "missing") if isinstance(status, Mapping) else "missing"
        if state != "ok":
            _add(doubts, f"collector_{name}_{state}")


def _collect_age(
    facts: Mapping[str, Any], signals: list[str], vetoes: list[str], doubts: list[str], downgrades: list[str]
) -> tuple[float | None, float]:
    age = _number(facts.get("age_days"))
    allowed = _number(facts.get("allowed_age"))
    allowed = DEFAULT_ALLOWED_AGE_DAYS if allowed is None else max(allowed, DEFAULT_ALLOWED_AGE_DAYS)
    if age is None:
        _add(doubts, "age_unknown")
    elif age < allowed:
        _add(downgrades, "younger_than_allowed_age")
    stale_after = _number(facts.get("stale_owner_days"))
    stale_after = DEFAULT_STALE_OWNER_DAYS if stale_after is None else stale_after
    idle = _number(facts.get("last_write_sentinel"))
    if idle is not None and idle >= stale_after:
        _add(signals, "sentinel_idle_report_only")
        if vetoes:
            _add(signals, "installed_owner_idle_report_only")
    return age, allowed


def _collect_scope(facts: Mapping[str, Any], doubts: list[str], downgrades: list[str]) -> None:
    if not facts.get("path_depth_ok"):
        _add(downgrades, "not_direct_child_of_root")
        return
    kind = facts.get("root_kind")
    if kind not in ROOT_KINDS:
        _add(doubts, "invalid_fact:root_kind")
    elif kind in SHARED_ROOT_KINDS and not facts.get("independence_proven"):
        _add(doubts, "shared_root_no_independence_proof")


def classify_residue(folder_facts: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(folder_facts, Mapping):
        return _result("unknown", LEVEL_NONE, ["invalid_fact:facts"], [])
    facts = dict(folder_facts)
    signals: list[str] = []
    vetoes: list[str] = []
    doubts: list[str] = []
    downgrades: list[str] = []

    access = facts.get("path_access")
    if not isinstance(access, str) or access not in PATH_ACCESS_STATES:
        return _result("unknown", LEVEL_NONE, ["invalid_fact:path_access"], [])
    if access == "denied":
        return _result("unknown", LEVEL_NONE, ["access_denied"], [])
    if access == "absent":
        return _result("keep", LEVEL_NONE, ["path_absent"], [])

    for key in invalid_facts(facts):
        _add(doubts, f"invalid_fact:{key}")
    if not isinstance(facts.get("collector_status"), Mapping):
        _add(doubts, "invalid_fact:collector_status")

    _collect_uninstall(facts, signals, vetoes, downgrades)
    _collect_services(facts, vetoes)
    _collect_targets(
        facts.get("scheduled_tasks"),
        "scheduled_task_target_exists",
        "scheduled_task_target_missing",
        signals,
        vetoes,
        doubts,
    )
    _collect_targets(
        facts.get("shortcuts"), "shortcut_target_exists", "shortcut_target_missing", signals, vetoes, doubts
    )
    if _entries(facts.get("running_processes")):
        _add(vetoes, "running_process")
    if _entries(facts.get("registry_references")):
        _add(vetoes, "registry_reference")
    if _entries(facts.get("config_references")):
        _add(vetoes, "config_reference")
    _collect_paths(facts, vetoes, doubts)
    _collect_state(facts, signals, vetoes, doubts, downgrades)
    _collect_collectors(facts, doubts)
    age, allowed = _collect_age(facts, signals, vetoes, doubts, downgrades)
    _collect_scope(facts, doubts, downgrades)

    elevated = False
    if facts.get("name_short_or_generic"):
        _add(signals, "name_short_or_generic")
        elevated = age is not None and age >= ELEVATED_AGE_FACTOR * allowed and bool(facts.get("independent_proof"))
        if not elevated:
            _add(downgrades, "generic_name_needs_stronger_proof")

    for item in doubts + downgrades:
        _add(signals, item)

    if vetoes:
        return _result("keep", LEVEL_NONE, signals, vetoes)
    if doubts:
        return _result("unknown", LEVEL_NONE, signals, vetoes)
    if downgrades:
        return _result("review", LEVEL_REVIEW, signals, vetoes)
    return _result("candidate", LEVEL_ELEVATED if elevated else LEVEL_STANDARD, signals, vetoes)


def main(argv: list[str]) -> int:
    raw = sys.stdin.read() if len(argv) < 2 else Path(argv[1]).read_text(encoding="utf-8")
    payload = json.loads(raw)
    items = payload if isinstance(payload, list) else [payload]
    json.dump([classify_residue(item) for item in items], sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
