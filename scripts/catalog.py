from __future__ import annotations

import functools
import json
import os
import re
import stat
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime
from fnmatch import fnmatchcase
from pathlib import Path

SCHEMA_VERSION = 1
STALE_AFTER_DAYS = 180
MAX_MIN_AGE_DAYS = 3650

PLACEHOLDERS = ("%LOCALAPPDATA%", "%APPDATA%", "%PROGRAMDATA%", "%USERPROFILE%", "%REPOS_ROOT%")
PLACEHOLDER_ENV = {
    "%LOCALAPPDATA%": "LOCALAPPDATA",
    "%APPDATA%": "APPDATA",
    "%PROGRAMDATA%": "PROGRAMDATA",
    "%USERPROFILE%": "USERPROFILE",
    "%REPOS_ROOT%": "SKILLS_REPOS_ROOT",
}

ENTRY_KEYS = (
    "id",
    "pattern",
    "type",
    "minAgeDays",
    "exempt",
    "regenCost",
    "ownerCheck",
    "neverTouch",
    "lastVerified",
    "status",
    "notes",
)
TYPES = ("cache", "log", "dump", "updater", "installer", "build-artifact")
REGEN_COSTS = ("low", "medium", "high")
OWNER_CHECKS = ("process", "uninstall", "none")
STATUSES = ("verified", "draft")

SECRET_SEGMENTS = (
    ".ssh",
    ".aws",
    ".gnupg",
    ".kube",
    ".azure",
    ".netrc",
    ".npmrc",
    ".pypirc",
    ".pgpass",
    ".git-credentials",
    ".vault-token",
    ".docker/config.json",
    ".my.cnf",
    "hosts.yml",
    ".credentials*",
    "credentials*",
    "credentials.env*",
    "credentials.json",
    "login data",
    "login data*",
    "cookies",
    "cookies*",
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.ppk",
    "*.p8",
    "*.p12",
    "*.pfx",
    "*.jks",
    "*.keystore",
    "*.kdbx",
    "*.token",
    "*.tfvars",
    "terraform.tfvars",
    "*.ovpn",
    "id_rsa",
    "id_rsa*",
    "id_dsa*",
    "id_ecdsa*",
    "id_ed25519",
    "id_ed25519*",
    "secrets.json",
    "secrets.*.json",
    "service-account*.json",
    "wallet.dat",
)

DENYCORE_PATH = Path(__file__).resolve().parent / "denycore.json"
DRIVE_SEGMENT = re.compile(r"^[A-Za-z]:$")
LONG_PATH_PREFIXES = ("//?/", "//./")

KEBAB_ID = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
DRIVE_IN_PATTERN = re.compile(r"[A-Za-z]:")
DRIVE_IN_TEXT = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:[\\/]")
USERS_IN_TEXT = re.compile(r"users[\\/]", re.IGNORECASE)
FORBIDDEN_PATTERN_CHARS = re.compile(r"[\[\]{}<>\"|;]")

DECISION_RANK = {"never-touch": 0, "denied": 1, "vetoed": 2, "candidate": 3, "report-only": 4}
REPARSE_TAGS = (0xA000000C, 0xA0000003)
REPARSE_ATTRIBUTE = 0x400


class CatalogError(ValueError):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


@dataclass(frozen=True)
class Match:
    path: str
    entry_ids: tuple[str, ...]
    decision: str
    reason: str
    entry_type: str
    exempt: bool
    regen_cost: str
    owner_check: str
    min_age_days: int
    files: int
    size_bytes: int
    newest_mtime: float


@dataclass
class _Scan:
    files: int = 0
    size: int = 0
    newest: float = 0.0
    newest_path: str = ""
    blocker: str = ""


def _as_date(value: date | datetime) -> date:
    if isinstance(value, datetime):
        return value.date()
    return value


def _timestamp(value: datetime | float | int) -> float:
    if isinstance(value, datetime):
        return value.timestamp()
    return float(value)


def _has_wildcard(text: str) -> bool:
    return "*" in text or "?" in text


@functools.cache
def _load_denycore_names(key: tuple[int, int] | None) -> tuple[str, ...]:
    if key is None:
        return ()
    try:
        data = json.loads(DENYCORE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ()
    names = data.get("secret_names") if isinstance(data, dict) else None
    if not isinstance(names, list):
        return ()
    return tuple(name.replace("\\", "/").lower() for name in names if isinstance(name, str) and name.strip())


def _denycore_key() -> tuple[int, int] | None:
    try:
        info = DENYCORE_PATH.stat()
    except OSError:
        return None
    return (info.st_mtime_ns, info.st_size)


@functools.cache
def _shapes_for(key: tuple[int, int] | None) -> tuple[str, ...]:
    shapes: list[str] = list(SECRET_SEGMENTS)
    for name in _load_denycore_names(key):
        if name not in shapes:
            shapes.append(name)
    return tuple(shapes)


def _secret_shapes() -> tuple[str, ...]:
    return _shapes_for(_denycore_key())


def _secret_segment(segment: str) -> bool:
    return any(fnmatchcase(segment, shape) for shape in _secret_shapes() if "/" not in shape)


def _secret_relative(relative: list[str]) -> bool:
    if any(_secret_segment(segment) for segment in relative):
        return True
    joined = "/".join(relative)
    return any(
        fnmatchcase(joined, shape) or fnmatchcase(joined, "*/" + shape) for shape in _secret_shapes() if "/" in shape
    )


def _pattern_segments(pattern: str) -> list[str]:
    return pattern.replace("/", "\\").split("\\")


def default_env() -> dict[str, str]:
    return {placeholder: os.environ.get(name, "") for placeholder, name in PLACEHOLDER_ENV.items()}


def effective_status(entry: Mapping, today: date | datetime) -> str:
    if entry["status"] == "draft":
        return "draft"
    verified = date.fromisoformat(entry["lastVerified"])
    if (_as_date(today) - verified).days > STALE_AFTER_DAYS:
        return "stale"
    return "verified"


def _pattern_errors(pattern: object) -> list[str]:
    if not isinstance(pattern, str) or not pattern.strip():
        return ["pattern must be a non-empty string"]
    errors: list[str] = []
    if DRIVE_IN_PATTERN.search(pattern):
        errors.append(f"pattern contains a drive letter: {pattern}")
    if USERS_IN_TEXT.search(pattern):
        errors.append(f"pattern contains a Users segment: {pattern}")
    if FORBIDDEN_PATTERN_CHARS.search(pattern):
        errors.append(f"pattern contains an unsupported character: {pattern}")
    segments = _pattern_segments(pattern)
    if any(segment == "" for segment in segments):
        errors.append(f"pattern has an empty segment or a UNC prefix: {pattern}")
        return errors
    if segments[0] not in PLACEHOLDERS:
        errors.append(f"pattern must start with one of {', '.join(PLACEHOLDERS)}: {pattern}")
        return errors
    if len(segments) == 1:
        errors.append(f"pattern resolves to a placeholder root: {pattern}")
        return errors
    for segment in segments[1:]:
        lowered = segment.lower()
        if "%" in segment:
            errors.append(f"pattern has a placeholder after the first segment: {pattern}")
        if segment in (".", "..") or segment != segment.rstrip(". "):
            errors.append(f"pattern has a relative or trailing dot or space segment: {pattern}")
        if "**" in segment and segment != "**":
            errors.append(f"'**' must be a whole segment: {pattern}")
        if lowered == "users":
            errors.append(f"pattern contains a Users segment: {pattern}")
        if _secret_segment(lowered):
            errors.append(f"pattern targets a secret shape ({segment}): {pattern}")
    lowered_segments = [segment.lower() for segment in segments[1:]]
    if not any(_secret_segment(segment) for segment in lowered_segments) and _secret_relative(lowered_segments):
        errors.append(f"pattern targets a secret shape ({'/'.join(lowered_segments)}): {pattern}")
    last = segments[-1].lower()
    if _has_wildcard(last):
        reachable = [
            shape
            for shape in _secret_shapes()
            if "/" not in shape and not _has_wildcard(shape) and fnmatchcase(shape, last)
        ]
        if reachable:
            errors.append(f"last segment can resolve to a secret shape ({reachable[0]}): {pattern}")
    return errors


def _iter_strings(value: object) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from _iter_strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _iter_strings(item)


def _entry_errors(entry: object, index: int, forbidden: tuple[str, ...], today: date) -> list[str]:
    if not isinstance(entry, dict):
        return [f"entries[{index}] must be an object"]
    label = entry.get("id") if isinstance(entry.get("id"), str) else f"entries[{index}]"
    errors: list[str] = []
    missing = [key for key in ENTRY_KEYS if key not in entry]
    extra = [key for key in entry if key not in ENTRY_KEYS]
    if missing:
        errors.append(f"{label}: missing keys {missing}")
    if extra:
        errors.append(f"{label}: unknown keys {extra}")
    if missing:
        return errors
    if not isinstance(entry["id"], str) or not KEBAB_ID.match(entry["id"]):
        errors.append(f"{label}: id must be kebab-case")
    errors.extend(f"{label}: {message}" for message in _pattern_errors(entry["pattern"]))
    if entry["type"] not in TYPES:
        errors.append(f"{label}: type must be one of {TYPES}")
    age = entry["minAgeDays"]
    if isinstance(age, bool) or not isinstance(age, int) or not 1 <= age <= MAX_MIN_AGE_DAYS:
        errors.append(f"{label}: minAgeDays must be an integer between 1 and {MAX_MIN_AGE_DAYS}")
    for key in ("exempt", "neverTouch"):
        if not isinstance(entry[key], bool):
            errors.append(f"{label}: {key} must be a boolean")
    if entry["regenCost"] not in REGEN_COSTS:
        errors.append(f"{label}: regenCost must be one of {REGEN_COSTS}")
    if entry["ownerCheck"] not in OWNER_CHECKS:
        errors.append(f"{label}: ownerCheck must be one of {OWNER_CHECKS}")
    if entry["status"] not in STATUSES:
        errors.append(f"{label}: status must be one of {STATUSES}")
    if not isinstance(entry["notes"], str):
        errors.append(f"{label}: notes must be a string")
    stamp = entry["lastVerified"]
    if not isinstance(stamp, str) or not ISO_DATE.match(stamp):
        errors.append(f"{label}: lastVerified must be YYYY-MM-DD")
    else:
        try:
            verified = date.fromisoformat(stamp)
        except ValueError:
            errors.append(f"{label}: lastVerified is not a real date")
        else:
            if verified > today:
                errors.append(f"{label}: lastVerified is in the future")
    if entry["neverTouch"] is True and entry["exempt"] is True:
        errors.append(f"{label}: neverTouch cannot be combined with exempt")
    for text in _iter_strings({key: value for key, value in entry.items() if key != "pattern"}):
        if DRIVE_IN_TEXT.search(text):
            errors.append(f"{label}: text contains a drive letter path")
        if USERS_IN_TEXT.search(text):
            errors.append(f"{label}: text contains a Users path")
    for text in _iter_strings(entry):
        lowered = text.lower()
        for term in forbidden:
            if term and term.lower() in lowered:
                errors.append(f"{label}: contains forbidden term '{term}'")
    return errors


def validate_catalog(catalog: object, forbidden_terms: Iterable[str], today: date | datetime) -> dict[str, str]:
    today_date = _as_date(today)
    forbidden = tuple(term for term in forbidden_terms if isinstance(term, str))
    errors: list[str] = []
    if not isinstance(catalog, dict):
        raise CatalogError(["catalog must be an object"])
    if catalog.get("schemaVersion") != SCHEMA_VERSION:
        errors.append(f"schemaVersion must be {SCHEMA_VERSION}")
    entries = catalog.get("entries")
    if not isinstance(entries, list):
        errors.append("entries must be a list")
        raise CatalogError(errors)
    seen: set[str] = set()
    statuses: dict[str, str] = {}
    for index, entry in enumerate(entries):
        entry_errors = _entry_errors(entry, index, forbidden, today_date)
        errors.extend(entry_errors)
        if entry_errors or not isinstance(entry, dict):
            continue
        if entry["id"] in seen:
            errors.append(f"duplicate id: {entry['id']}")
            continue
        seen.add(entry["id"])
        statuses[entry["id"]] = effective_status(entry, today_date)
    if errors:
        raise CatalogError(errors)
    return statuses


def _read_catalog(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise CatalogError([f"{path.name}: invalid JSON ({exc.msg})"]) from exc
    if not isinstance(data, dict):
        raise CatalogError([f"{path.name}: top level must be an object"])
    return data


def load_catalog(
    path: str | Path,
    local_path: str | Path | None = None,
    forbidden_terms: Iterable[str] = (),
    today: date | datetime | None = None,
) -> dict:
    today_date = _as_date(today) if today is not None else date.today()
    base = _read_catalog(Path(path))
    validate_catalog(base, tuple(forbidden_terms), today_date)
    entries = list(base["entries"])
    if local_path is not None and Path(local_path).is_file():
        local = _read_catalog(Path(local_path))
        validate_catalog(local, (), today_date)
        entries.extend(local["entries"])
    merged = {"schemaVersion": SCHEMA_VERSION, "entries": entries}
    validate_catalog(merged, (), today_date)
    return merged


def _canonical(path: object) -> tuple[str, list[str], str]:
    text = str(path).replace("\\", "/")
    if text[:4] in LONG_PATH_PREFIXES:
        text = text[4:]
        if text[:4].lower() == "unc/":
            text = "//" + text[4:]
    lead = "//" if text.startswith("//") else ("/" if text.startswith("/") else "")
    parts: list[str] = []
    problem = ""
    for part in text.split("/"):
        if part in ("", "."):
            continue
        if not problem:
            if part == "..":
                problem = "path has a '..' segment"
            elif part != part.rstrip(". "):
                problem = "path has a segment with a trailing dot or space"
            elif ":" in part and not (not parts and not lead and DRIVE_SEGMENT.match(part)):
                problem = "path has a colon outside the drive letter"
        parts.append(part)
    return lead, parts, problem


def _normalize(path: object) -> str:
    lead, parts, _ = _canonical(path)
    return lead + "/".join(parts)


@functools.cache
def _segment_pattern(segment: str) -> re.Pattern[str]:
    return re.compile(_segment_regex(segment))


def _segment_regex(segment: str) -> str:
    out = []
    for char in segment.lower():
        if char == "*":
            out.append("[^/]*")
        elif char == "?":
            out.append("[^/]")
        else:
            out.append(re.escape(char))
    return "".join(out)


def _compile(pattern: str, env: Mapping[str, str]) -> tuple[re.Pattern[str], str, int, str] | None:
    segments = _pattern_segments(pattern)
    raw_root = env.get(segments[0], "")
    root = _normalize(raw_root).lower()
    if not root:
        return None
    expression = re.escape(root)
    for segment in segments[1:]:
        if segment == "**":
            expression += "(?:/[^/]+)*"
        else:
            expression += "/" + _segment_regex(segment)
    return re.compile(f"^{expression}$"), root, len(_canonical(raw_root)[1]), str(raw_root)


def _reaches_below(pattern: tuple[str, ...], path: tuple[str, ...]) -> bool:
    @functools.cache
    def walk(pattern_index: int, path_index: int) -> bool:
        if path_index == len(path):
            return any(segment != "**" for segment in pattern[pattern_index:])
        if pattern_index == len(pattern):
            return False
        segment = pattern[pattern_index]
        if segment == "**":
            return walk(pattern_index + 1, path_index) or walk(pattern_index, path_index + 1)
        return bool(_segment_pattern(segment).fullmatch(path[path_index])) and walk(pattern_index + 1, path_index + 1)

    return walk(0, 0)


def _confined(real: str, raw_root: str, relative: list[str]) -> bool:
    try:
        resolved = os.path.realpath(real)
        resolved_root = os.path.realpath(raw_root)
    except (OSError, ValueError):
        return False
    expected = os.path.join(resolved_root, *relative)
    return os.path.normcase(os.path.normpath(resolved)) == os.path.normcase(os.path.normpath(expected))


def _refused(path: str, reason: str) -> Match:
    return Match(
        path=path,
        entry_ids=(),
        decision="denied",
        reason=reason,
        entry_type="",
        exempt=False,
        regen_cost="",
        owner_check="",
        min_age_days=0,
        files=0,
        size_bytes=0,
        newest_mtime=0.0,
    )


def _is_link(info: os.stat_result) -> bool:
    if stat.S_ISLNK(info.st_mode):
        return True
    if getattr(info, "st_file_attributes", 0) & REPARSE_ATTRIBUTE:
        tag = getattr(info, "st_reparse_tag", None)
        return tag is None or tag in REPARSE_TAGS
    return False


def _record(scan: _Scan, path: str, info: os.stat_result) -> None:
    scan.files += 1
    scan.size += info.st_size
    if info.st_mtime >= scan.newest:
        scan.newest = info.st_mtime
        scan.newest_path = path


def _scan(root: str) -> _Scan:
    scan = _Scan()
    try:
        info = os.lstat(root)
    except OSError:
        scan.blocker = "unreadable"
        return scan
    if _is_link(info):
        scan.blocker = "link"
        return scan
    if not stat.S_ISDIR(info.st_mode):
        _record(scan, root, info)
        return scan
    pending = [root]
    while pending:
        current = pending.pop()
        try:
            with os.scandir(current) as iterator:
                children = list(iterator)
        except OSError:
            scan.blocker = scan.blocker or "unreadable"
            continue
        for child in children:
            try:
                child_info = child.stat(follow_symlinks=False)
            except OSError:
                scan.blocker = scan.blocker or "unreadable"
                continue
            if _is_link(child_info):
                scan.blocker = scan.blocker or "link"
            elif stat.S_ISDIR(child_info.st_mode):
                pending.append(child.path)
            else:
                _record(scan, child.path, child_info)
    if scan.files == 0:
        scan.newest = info.st_mtime
        scan.newest_path = root
    return scan


def _judge(
    entry: Mapping, status: str, relative: list[str], at_root: bool, scan_root: str, threshold: float, confined: bool
):
    if entry["neverTouch"]:
        return "never-touch", "entry is marked neverTouch", _Scan()
    if at_root or _secret_relative(relative):
        return "denied", "path is a placeholder root or has a secret shape", _Scan()
    if not confined:
        return "denied", "path resolves outside its lexical location (link, junction or short name)", _Scan()
    scan = _scan(scan_root)
    if status != "verified":
        return "report-only", f"entry status is {status}", scan
    if scan.blocker:
        return "vetoed", scan.blocker, scan
    if scan.newest > threshold:
        return "vetoed", f"file newer than {entry['minAgeDays']} days: {scan.newest_path}", scan
    return "candidate", "all files are older than the minimum age", scan


def _overlapping_guard(lead: str, lowered: list[str], guards: list[tuple[Mapping, re.Pattern[str], str, list[str]]]):
    joined = lead + "/".join(lowered)
    for entry, expression, root, segments in guards:
        for end in range(1, len(lowered) + 1):
            if expression.match(lead + "/".join(lowered[:end])):
                return entry["id"]
        if joined.startswith(root + "/"):
            below = tuple(joined[len(root) + 1 :].split("/"))
            if _reaches_below(tuple(segment.lower() for segment in segments[1:]), below):
                return entry["id"]
    return None


def match_entries(
    paths: Iterable[str | Path],
    catalog: Mapping,
    today: date | datetime,
    now: datetime | float,
    env: Mapping[str, str] | None = None,
) -> list[Match]:
    statuses = validate_catalog(catalog, (), today)
    roots = dict(default_env() if env is None else env)
    compiled = []
    guards = []
    for entry in catalog["entries"]:
        built = _compile(entry["pattern"], roots)
        if built is not None:
            compiled.append((entry, *built))
            if entry["neverTouch"]:
                guards.append((entry, built[0], built[1], _pattern_segments(entry["pattern"])))
    now_ts = _timestamp(now)
    placeholder_roots = {_normalize(value).lower() for value in roots.values() if value}
    best: dict[str, tuple[tuple[int, str], Match, list[str], str, list[str]]] = {}
    refused: dict[str, Match] = {}
    for raw in paths:
        lead, parts, problem = _canonical(raw)
        if problem:
            refused[str(raw)] = _refused(str(raw), problem)
            continue
        lowered_parts = [part.lower() for part in parts]
        for entry, expression, root, root_count, raw_root in compiled:
            for end in range(1, len(parts) + 1):
                prefix = lead + "/".join(lowered_parts[:end])
                if not prefix or not expression.match(prefix):
                    continue
                real = lead + "/".join(parts[:end])
                relative = prefix[len(root) :].strip("/").split("/") if len(prefix) > len(root) else []
                threshold = now_ts - entry["minAgeDays"] * 86400
                confined = entry["neverTouch"] or _confined(real, raw_root, parts[root_count:end])
                decision, reason, scan = _judge(
                    entry, statuses[entry["id"]], relative, prefix in placeholder_roots, real, threshold, confined
                )
                match = Match(
                    path=real,
                    entry_ids=(entry["id"],),
                    decision=decision,
                    reason=reason,
                    entry_type=entry["type"],
                    exempt=entry["exempt"],
                    regen_cost=entry["regenCost"],
                    owner_check=entry["ownerCheck"],
                    min_age_days=entry["minAgeDays"],
                    files=scan.files,
                    size_bytes=scan.size,
                    newest_mtime=scan.newest,
                )
                rank = (DECISION_RANK[decision], entry["id"])
                known = best.get(prefix)
                if known is None:
                    best[prefix] = (rank, match, [entry["id"]], lead, lowered_parts[:end])
                else:
                    known[2].append(entry["id"])
                    if rank < known[0]:
                        best[prefix] = (rank, match, known[2], lead, lowered_parts[:end])
                break
    results = []
    for _, match, ids, lead, lowered in best.values():
        if match.decision != "never-touch":
            guard = _overlapping_guard(lead, lowered, guards)
            if guard is not None:
                ids = [*ids, guard]
                match = replace(
                    match,
                    decision="never-touch",
                    reason=f"neverTouch entry {guard} covers this path, an ancestor or a descendant",
                )
        results.append(replace(match, entry_ids=tuple(sorted(set(ids)))))
    results.extend(refused.values())
    return sorted(results, key=lambda item: item.path.lower())
