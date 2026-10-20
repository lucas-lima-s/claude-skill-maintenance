"""Branch, remote, orphan-worktree and live-session predicates for the projects scope."""

from __future__ import annotations

import argparse
import contextlib
import fnmatch
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import uuid
import zipfile
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

OID_PATTERN = re.compile(r"^[0-9a-f]{40}(?:[0-9a-f]{24})?\Z")
APPROVED_OID_PATTERN = re.compile(r"^[0-9a-f]{40}\Z")
BRANCH_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/@+-]*\Z")
REMOTE_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}\Z")
NEVER_NAME_PATTERNS = ("main", "master", "dev", "develop", "dev-*", "release/*", "release-*", "epic/*")
DEFAULT_PRESERVED = ("main", "master", "dev")
STAGE_GUARD = "guard"
STAGE_LOOKUP_UNAVAILABLE = "lookup-unavailable"
STAGE_ERROR = "error"
STAGE_EVIDENCE = "evidence"
OWNER_ORDER_RULE = 5
OWNER_ORDER_TOKEN = "owner-order"
NO_PR_LOOKUP_TOKEN = "no-pr-lookup"
RULE_TOKEN_SPLIT = re.compile(r"[,;\s]+")
KNOWN_RULE_TOKENS = frozenset(
    {
        OWNER_ORDER_TOKEN,
        NO_PR_LOOKUP_TOKEN,
        "links-unlinked",
        "irrecoverable-accepted",
        "secrets-accepted",
        "devtree-accepted",
    }
)
KNOWN_RULE_TOKEN_PREFIXES = ("secrets-accepted:", "devtree-accepted:", "artifact-of:")
CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "maintenance.json"
SHALLOW_CODE = "shallow-repository"
IN_PROGRESS_REF_FILES = ("rebase-merge/head-name", "rebase-apply/head-name")
IN_PROGRESS_NAME_FILES = ("BISECT_START",)
DENYCORE_PATH = Path(__file__).resolve().parent / "denycore.json"
SECRET_NAME_FLOOR = (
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
    ".docker\\config.json",
    ".my.cnf",
    "hosts.yml",
    ".credentials*",
    "credentials*",
    "credentials.env*",
    "credentials.json",
    "Login Data",
    "Login Data*",
    "Cookies",
    "Cookies*",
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
COLD_STORAGE_CODE = "cold-storage-unverified"
ONEDRIVE_ENV_NAMES = ("OneDrive", "OneDriveConsumer", "OneDriveCommercial")
ONEDRIVE_ACCOUNTS_KEY = r"Software\Microsoft\OneDrive\Accounts"
SDDL_RIGHT_BITS = {
    "CC": 0x1,
    "DC": 0x2,
    "LC": 0x4,
    "SW": 0x8,
    "RP": 0x10,
    "WP": 0x20,
    "DT": 0x40,
    "LO": 0x80,
    "CR": 0x100,
    "SD": 0x10000,
    "RC": 0x20000,
    "WD": 0x40000,
    "WO": 0x80000,
    "FA": 0x1F01FF,
    "FR": 0x120089,
    "FW": 0x120116,
    "FX": 0x1200A0,
    "GA": 0x10000000,
    "GX": 0x20000000,
    "GW": 0x40000000,
    "GR": 0x80000000,
}
SYNCHRONIZE_RIGHT = 0x100000
ALLOW_ACE_TYPES = frozenset({"A", "OA", "XA", "ZA"})
BROAD_PRINCIPALS = {
    "WD": "Everyone",
    "S-1-1-0": "Everyone",
    "BU": "Users",
    "S-1-5-32-545": "Users",
    "AU": "Authenticated Users",
    "S-1-5-11": "Authenticated Users",
    "IU": "Interactive",
    "S-1-5-4": "Interactive",
    "AN": "Anonymous",
    "S-1-5-7": "Anonymous",
    "BG": "Batch",
    "S-1-5-3": "Batch",
    "NU": "Network",
    "S-1-5-2": "Network",
    "LG": "Guests",
    "S-1-5-32-546": "Guests",
    "DU": "Domain Users",
    "DG": "Domain Guests",
}
DOMAIN_GROUP_PATTERN = re.compile(r"^S-1-5-21-\d+-\d+-\d+-(513|514)$")
DOMAIN_GROUP_NAMES = {"513": "Domain Users", "514": "Domain Guests"}
POSIX_FORBIDDEN_BITS = 0o027
NODE_MODULES = "node_modules"
MAX_CHAIN_DEPTH = 6
PR_LIST_LIMIT = 200
REPARSE_ATTRIBUTE = 0x400
PROBE_IDENTITY = {
    "GIT_AUTHOR_NAME": "maintenance-probe",
    "GIT_AUTHOR_EMAIL": "probe@invalid.example",
    "GIT_COMMITTER_NAME": "maintenance-probe",
    "GIT_COMMITTER_EMAIL": "probe@invalid.example",
}

GitRunner = Callable[..., "subprocess.CompletedProcess[str]"]
PrLookup = Callable[..., "list[dict[str, Any]] | None"]


def run_git(repo: str | Path, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    merged = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C"}
    if env:
        merged.update(env)
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=merged,
        stdin=subprocess.DEVNULL,
        check=False,
    )


def run_gh(repo: str | Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["gh", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdin=subprocess.DEVNULL,
        check=False,
    )


def gh_pr_lookup(repo: str | Path, *, head: str | None = None, base: str | None = None) -> list[dict[str, Any]] | None:
    fields = "number,state,headRefName,headRefOid,baseRefName,mergeCommit"
    if head is not None:
        args = ["pr", "list", "--head", head, "--state", "all"]
    elif base is not None:
        args = ["pr", "list", "--base", base, "--state", "open"]
    else:
        return None
    proc = run_gh(repo, *args, "--limit", str(PR_LIST_LIMIT), "--json", fields)
    if proc.returncode != 0:
        return None
    try:
        data = json.loads(proc.stdout or "[]")
    except json.JSONDecodeError:
        return None
    if not isinstance(data, list) or len(data) >= PR_LIST_LIMIT:
        return None
    return [item for item in data if isinstance(item, dict)]


def _ok(proc: subprocess.CompletedProcess[str]) -> str | None:
    return proc.stdout.strip() if proc.returncode == 0 else None


def _valid_name(name: str) -> bool:
    if not isinstance(name, str) or not BRANCH_PATTERN.match(name):
        return False
    if name in ("HEAD", "FETCH_HEAD") or name.startswith("refs/") or ".." in name or "//" in name:
        return False
    if name.endswith((".lock", "/", ".")):
        return False
    return all(part and not part.startswith(".") and not part.endswith(".lock") for part in name.split("/"))


def _valid_remote(name: str) -> bool:
    return (
        isinstance(name, str)
        and bool(REMOTE_PATTERN.match(name))
        and ".." not in name
        and not name.endswith((".lock", "."))
    )


def _list_refs(git: GitRunner, repo: str | Path, prefix: str) -> dict[str, str] | None:
    proc = git(repo, "for-each-ref", "--format=%(refname) %(objectname)", prefix)
    if proc.returncode != 0:
        return None
    refs: dict[str, str] = {}
    for line in proc.stdout.splitlines():
        name, _, oid = line.strip().partition(" ")
        if name and OID_PATTERN.match(oid):
            refs[name] = oid
    return refs


def _case_variants(refs: Iterable[str], ref: str) -> list[str]:
    folded = ref.casefold()
    return sorted(name for name in refs if name != ref and name.casefold() == folded)


def _short_name(ref: str, remote: str | None = None) -> str:
    name = ref
    for prefix in ("refs/heads/", "refs/remotes/"):
        if name.startswith(prefix):
            name = name[len(prefix) :]
    for remote_name in (remote, "origin"):
        if remote_name and name.startswith(f"{remote_name}/"):
            return name[len(remote_name) + 1 :]
    return name


def _resolve(git: GitRunner, repo: str | Path, rev: str) -> str | None:
    if rev.startswith("-"):
        return None
    value = _ok(git(repo, "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}"))
    return value if value and OID_PATTERN.match(value) else None


def _is_ancestor(git: GitRunner, repo: str | Path, ancestor: str, descendant: str) -> bool | None:
    proc = git(repo, "merge-base", "--is-ancestor", ancestor, descendant)
    if proc.returncode == 0:
        return True
    if proc.returncode == 1:
        return False
    return None


def linked_worktrees(repo: str | Path, git: GitRunner = run_git) -> list[dict[str, str]] | None:
    proc = git(repo, "worktree", "list", "--porcelain")
    if proc.returncode != 0:
        return None
    entries: list[dict[str, str]] = []
    current: dict[str, str] = {}
    for line in [*proc.stdout.splitlines(), ""]:
        if not line.strip():
            if current:
                entries.append(current)
                current = {}
            continue
        key, _, value = line.partition(" ")
        current[key] = value
    return entries


def _worktree_git_dirs(repo: str | Path, git: GitRunner) -> list[Path] | None:
    common = _ok(git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    if not common:
        return None
    root = Path(common)
    dirs = [root]
    linked = root / "worktrees"
    try:
        if linked.is_dir():
            dirs.extend(sorted(path for path in linked.iterdir() if path.is_dir()))
    except OSError:
        return None
    return dirs


def _read_state(path: Path) -> str | None:
    try:
        return path.read_bytes().decode("utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None


def _state_branches(git_dir: Path) -> set[str] | None:
    found: set[str] = set()
    for name in ("HEAD", *IN_PROGRESS_REF_FILES, *IN_PROGRESS_NAME_FILES):
        path = git_dir / name
        try:
            present = path.exists()
        except OSError:
            return None
        if not present:
            continue
        text = _read_state(path)
        if text is None:
            return None
        if name == "HEAD":
            if text.startswith("ref: refs/heads/"):
                found.add(text[len("ref: ") :])
            continue
        if text.startswith("refs/heads/"):
            found.add(text)
        elif name in IN_PROGRESS_NAME_FILES and text and not OID_PATTERN.match(text):
            found.add(f"refs/heads/{text}")
    return found


def branches_in_use(repo: str | Path, git: GitRunner = run_git) -> set[str] | None:
    entries = linked_worktrees(repo, git)
    if entries is None:
        return None
    used = {entry["branch"] for entry in entries if entry.get("branch")}
    git_dirs = _worktree_git_dirs(repo, git)
    if git_dirs is None:
        return None
    for git_dir in git_dirs:
        state = _state_branches(git_dir)
        if state is None:
            return None
        used |= state
    return used


def is_shallow(repo: str | Path, git: GitRunner = run_git) -> bool | None:
    value = _ok(git(repo, "rev-parse", "--is-shallow-repository"))
    if value == "true":
        return True
    if value == "false":
        return False
    return None


def remote_default_branch(repo: str | Path, remote: str, git: GitRunner = run_git) -> str | None:
    if not _valid_remote(remote):
        return None
    prefix = f"refs/remotes/{remote}/"
    value = _ok(git(repo, "symbolic-ref", "--quiet", f"{prefix}HEAD"))
    if value and value.startswith(prefix):
        return value[len(prefix) :]
    return None


def load_protected_branches(path: str | Path | None = None) -> list[str]:
    source = Path(path) if path is not None else CONFIG_PATH
    try:
        if not source.is_file():
            return []
        text = source.read_bytes().decode("utf-8-sig")
        data = json.loads(text)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"maintenance config unreadable ({type(exc).__name__})") from exc
    if not isinstance(data, dict):
        raise ValueError("maintenance config is not an object")
    names = data.get("protected_branches", [])
    if names is None:
        return []
    if not isinstance(names, list) or not all(isinstance(name, str) and name.strip() for name in names):
        raise ValueError("maintenance config protected_branches is not a list of names")
    return [name.strip() for name in names]


def _blank(branch: str, ref: str) -> dict[str, Any]:
    return {
        "branch": branch,
        "ref": ref,
        "rule": None,
        "delete_flag": None,
        "status": "pending",
        "reason": "",
        "tip_oid": None,
        "head_ref_oid": None,
        "never": False,
        "pr_numbers": [],
        "author": None,
        "committed_at": None,
    }


def _pending(result: dict[str, Any], reason: str, never: bool = False) -> dict[str, Any]:
    result.update(rule=None, delete_flag=None, status="pending", reason=reason, never=never)
    return result


def _safe(result: dict[str, Any], rule: int, reason: str) -> dict[str, Any]:
    result.update(rule=rule, delete_flag="-d" if rule == 1 else "-D", status="safe", reason=reason, never=False)
    return result


def _never_name_reason(branch: str, base_short: str, protected: Iterable[str]) -> str | None:
    folded = branch.casefold()
    if base_short and folded == base_short.casefold():
        return "never: it is the base branch"
    for pattern in (*NEVER_NAME_PATTERNS, *protected):
        if fnmatch.fnmatchcase(folded, pattern.casefold()):
            return f"never: protected name ({pattern})"
    return None


def _in_use(used: Iterable[str], ref: str) -> bool:
    folded = ref.casefold()
    return any(item.casefold() == folded for item in used)


@dataclass(frozen=True)
class Probes:
    env: Mapping[str, str] | None = None
    registry_reader: Callable[[], list[str]] | None = None
    sddl_reader: Callable[[Path], str | None] | None = None
    mode_reader: Callable[[Path], int | None] | None = None
    windows: bool | None = None


@dataclass(frozen=True)
class ScratchPolicy:
    root: Path | None = None
    sync_roots: tuple[str, ...] = ()
    probes: Probes | None = None


PROBES = Probes()


def read_onedrive_registry() -> list[str]:
    if os.name != "nt":
        return []
    import winreg

    try:
        accounts = winreg.OpenKey(winreg.HKEY_CURRENT_USER, ONEDRIVE_ACCOUNTS_KEY)
    except FileNotFoundError:
        return []
    folders: list[str] = []
    with accounts:
        for index in range(winreg.QueryInfoKey(accounts)[0]):
            with winreg.OpenKey(accounts, winreg.EnumKey(accounts, index)) as account:
                try:
                    value, _kind = winreg.QueryValueEx(account, "UserFolder")
                except FileNotFoundError:
                    continue
            if isinstance(value, str) and value.strip():
                folders.append(value)
    return folders


def read_sddl(path: Path) -> str | None:
    shell = shutil.which("pwsh") or shutil.which("powershell")
    if not shell:
        return None
    script = "(Get-Acl -LiteralPath $env:MAINTENANCE_ACL_PATH).Sddl"
    try:
        proc = subprocess.run(
            [shell, "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env={**os.environ, "MAINTENANCE_ACL_PATH": str(path)},
            stdin=subprocess.DEVNULL,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    text = proc.stdout.strip()
    return text if proc.returncode == 0 and "D:" in text else None


def read_mode(path: Path) -> int | None:
    try:
        return stat.S_IMODE(os.stat(path).st_mode)
    except OSError:
        return None


def _rights_mask(rights: str) -> int | None:
    text = rights.strip().upper()
    if not text:
        return 0
    if text.startswith("0X"):
        try:
            return int(text, 16)
        except ValueError:
            return None
    if len(text) % 2:
        return None
    mask = 0
    for index in range(0, len(text), 2):
        bits = SDDL_RIGHT_BITS.get(text[index : index + 2])
        if bits is None:
            return None
        mask |= bits
    return mask


def _broad_principal(token: str) -> str | None:
    key = token.strip().upper()
    known = BROAD_PRINCIPALS.get(key)
    if known:
        return known
    match = DOMAIN_GROUP_PATTERN.match(key)
    return DOMAIN_GROUP_NAMES[match.group(1)] if match else None


def sddl_read_grants(sddl: str) -> list[str] | None:
    header = re.search(r"D:[A-Z]*(?=\()", sddl)
    if header is None:
        return [] if re.search(r"D:[A-Z]*(?:S:|$)", sddl) else None
    ace_pattern = re.compile(r"\(([^()]*)\)")
    position = header.end()
    grants: set[str] = set()
    while True:
        ace = ace_pattern.match(sddl, position)
        if ace is None:
            break
        position = ace.end()
        fields = ace.group(1).split(";")
        if len(fields) < 6:
            return None
        if fields[0].strip().upper() not in ALLOW_ACE_TYPES:
            continue
        principal = _broad_principal(fields[5])
        if principal is None:
            continue
        mask = _rights_mask(fields[2])
        if mask is None:
            return None
        if mask & ~SYNCHRONIZE_RIGHT:
            grants.add(principal)
    if sddl[position:] and not sddl[position:].startswith("S:"):
        return None
    return sorted(grants)


def _probe_env(probes: Probes) -> Mapping[str, str]:
    return os.environ if probes.env is None else probes.env


def _probe_windows(probes: Probes) -> bool:
    return os.name == "nt" if probes.windows is None else probes.windows


def collect_sync_roots(sync_roots: Iterable[str | Path], probes: Probes | None = None) -> tuple[list[str], str | None]:
    active = probes or PROBES
    roots = [str(item) for item in sync_roots if str(item).strip()]
    env = _probe_env(active)
    roots.extend(value for name in ONEDRIVE_ENV_NAMES if (value := env.get(name)))
    try:
        roots.extend((active.registry_reader or read_onedrive_registry)())
    except (OSError, ImportError, ValueError) as exc:
        return roots, f"sync roots could not be enumerated ({type(exc).__name__})"
    return roots, None


def _under_git_tree(path: Path) -> tuple[str, str]:
    try:
        real = Path(os.path.realpath(path))
        for candidate in (real, *real.parents):
            if (candidate / ".git").exists() or (
                (candidate / "HEAD").is_file() and (candidate / "objects").is_dir() and (candidate / "refs").is_dir()
            ):
                return "fail", "the folder is inside a git tree"
    except OSError as exc:
        return "inconclusive", f"git tree check failed ({type(exc).__name__})"
    return "pass", "no git tree found in the folder or its parents"


def verify_cold_storage(
    root: str | Path | None,
    *,
    sync_roots: Iterable[str | Path] = (),
    repo: str | Path | None = None,
    probes: Probes | None = None,
) -> dict[str, Any]:
    active = probes or PROBES
    checks: dict[str, dict[str, str]] = {}

    def record(name: str, status: str, detail: str) -> None:
        checks[name] = {"status": status, "detail": detail}

    absolute = None if root is None or not str(root).strip() else _absolute(root)

    def outcome() -> dict[str, Any]:
        failed = [f"{name}: {item['detail']}" for name, item in checks.items() if item["status"] != "pass"]
        return {
            "ok": not failed,
            "reason": None if not failed else f"{COLD_STORAGE_CODE}: " + "; ".join(failed),
            "root": None if absolute is None else str(absolute),
            "checks": checks,
            "verified_at": datetime.now(UTC).isoformat(),
        }

    if absolute is None:
        record("configured", "fail", "cold_storage_root is not set")
        return outcome()
    path = absolute
    try:
        present = path.is_dir()
    except OSError:
        present = False
    if not present:
        record("exists", "fail", "the folder does not exist or is not a directory")
        return outcome()
    record("exists", "pass", "the folder exists")

    status, detail = _under_git_tree(path)
    if repo is not None and _inside(Path(repo), path):
        status, detail = "fail", "the folder is inside the target repository"
    elif repo is not None and any(_inside(Path(target), path) for target in _worktree_roots(repo)):
        status, detail = "fail", "the folder is inside a worktree of the target repository"
    record("outside_git", status, detail)

    roots, error = collect_sync_roots(sync_roots, active)
    if error:
        record("outside_sync", "inconclusive", error)
    elif any(_inside(Path(item), path) for item in roots):
        record("outside_sync", "fail", "the folder is under a cloud sync root")
    else:
        record("outside_sync", "pass", f"checked {len(roots)} sync root(s)")

    if _probe_windows(active):
        sddl = (active.sddl_reader or read_sddl)(path)
        grants = None if sddl is None else sddl_read_grants(sddl)
        if sddl is None or grants is None:
            record("access", "inconclusive", "the access control list could not be read")
        elif grants:
            record("access", "fail", "read access is granted to " + ", ".join(grants))
        else:
            record(
                "access",
                "pass",
                "no allow entry for a broad principal (Everyone, Users, Interactive, Network and similar)",
            )
    else:
        mode = (active.mode_reader or read_mode)(path)
        if mode is None:
            record("access", "inconclusive", "the folder mode could not be read")
        elif mode & POSIX_FORBIDDEN_BITS:
            record("access", "fail", f"mode {mode:04o} allows group write or any access to others")
        else:
            record("access", "pass", f"mode {mode:04o} grants nothing to others")
    return outcome()


def resolve_scratch_root(
    repo: str | Path, policy: ScratchPolicy | None = None, git: GitRunner = run_git
) -> tuple[Path | None, str | None]:
    active = policy or ScratchPolicy()
    base = Path(active.root) if active.root is not None else Path(tempfile.gettempdir())
    if not base.is_dir():
        return None, "scratch clone root does not exist"
    entries = linked_worktrees(repo, git)
    if entries is None:
        return None, "worktree list unavailable"
    targets = [Path(repo), *(Path(entry["worktree"]) for entry in entries if entry.get("worktree"))]
    if any(_inside(target, base) for target in targets):
        return None, "scratch clone root is inside a target repository or worktree"
    roots, error = collect_sync_roots(active.sync_roots, active.probes)
    if error:
        return None, error
    if any(_inside(Path(item), base) for item in roots):
        return None, "scratch clone root is under a cloud sync root"
    return base, None


def _on_rmtree_error(func: Callable[..., Any], path: str, _exc: object) -> None:
    with contextlib.suppress(OSError):
        os.chmod(path, stat.S_IWRITE)
        func(path)


@contextlib.contextmanager
def isolated_clone(
    repo: str | Path, git: GitRunner = run_git, scratch: ScratchPolicy | None = None
) -> Iterator[Path | None]:
    base, _refusal = resolve_scratch_root(repo, scratch, git)
    if base is None:
        yield None
        return
    tmp = Path(tempfile.mkdtemp(prefix="maintenance-probe-", dir=base))
    try:
        proc = git(tmp, "clone", "--bare", "--shared", "--quiet", str(repo), "probe.git")
        yield tmp / "probe.git" if proc.returncode == 0 else None
    finally:
        if sys.version_info >= (3, 12):
            shutil.rmtree(tmp, onexc=_on_rmtree_error)
        else:
            shutil.rmtree(tmp, onerror=_on_rmtree_error)


def _cherry_marks(proc: subprocess.CompletedProcess[str]) -> list[tuple[str, str]] | None:
    if proc.returncode != 0:
        return None
    marks = []
    for line in proc.stdout.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0] in "+-":
            marks.append((parts[0], parts[1]))
    return marks


def patch_in_base(
    repo: str | Path,
    base_oid: str,
    tip: str,
    parent: str,
    git: GitRunner = run_git,
    scratch: ScratchPolicy | None = None,
) -> bool | None:
    marks = _cherry_marks(git(repo, "cherry", base_oid, tip, parent))
    if marks is None:
        return None
    if marks and all(sign == "-" for sign, _ in marks):
        return True
    with isolated_clone(repo, git, scratch) as clone:
        if clone is None:
            return None
        tree = _ok(git(clone, "rev-parse", "--verify", "--quiet", f"{tip}^{{tree}}"))
        if not tree:
            return None
        squashed = _ok(git(clone, "commit-tree", tree, "-p", parent, "-m", "maintenance probe", env=PROBE_IDENTITY))
        if not squashed or not OID_PATTERN.match(squashed):
            return None
        probe = _cherry_marks(git(clone, "cherry", base_oid, squashed, parent))
    if not probe or len(probe) != 1:
        return None
    return probe[0][0] == "-"


def squash_equivalent(
    repo: str | Path, base_oid: str, tip: str, git: GitRunner = run_git, scratch: ScratchPolicy | None = None
) -> bool | None:
    bases = _ok(git(repo, "merge-base", "--all", base_oid, tip))
    if bases is None:
        return None
    candidates = bases.split()
    if len(candidates) != 1 or not OID_PATTERN.match(candidates[0]):
        return None
    return patch_in_base(repo, base_oid, tip, candidates[0], git, scratch)


def _state(pr: dict[str, Any]) -> str:
    return str(pr.get("state", "")).upper()


def _merge_commit_oid(pr: dict[str, Any]) -> str | None:
    value = pr.get("mergeCommit")
    if isinstance(value, dict):
        value = value.get("oid")
    return value if isinstance(value, str) and OID_PATTERN.match(value) else None


def _resolve_oid(git: GitRunner, repo: str | Path, value: Any) -> str | None:
    if not isinstance(value, str) or not OID_PATTERN.match(value):
        return None
    return _resolve(git, repo, value)


def _preserved_tips(
    git: GitRunner, repo: str | Path, preserved: Iterable[str], remote: str | None, base_oid: str
) -> list[str] | None:
    heads = _list_refs(git, repo, "refs/heads/")
    remotes = _list_refs(git, repo, "refs/remotes/")
    if heads is None or remotes is None:
        return None
    tips = {base_oid}
    remote_names = {name for name in (remote, "origin") if name}
    for name in preserved:
        candidates = [f"refs/heads/{name}", *(f"refs/remotes/{item}/{name}" for item in sorted(remote_names))]
        for ref in candidates:
            oid = heads.get(ref) or remotes.get(ref)
            resolved = _resolve(git, repo, oid) if oid else None
            if resolved:
                tips.add(resolved)
    return sorted(tips)


def _reachable(git: GitRunner, repo: str | Path, oid: str | None, tips: Sequence[str]) -> bool:
    return bool(oid) and any(_is_ancestor(git, repo, str(oid), tip) is True for tip in tips)


def _integrated(
    pr: dict[str, Any],
    repo: str | Path,
    pr_lookup: PrLookup,
    preserved: set[str],
    tips: Sequence[str],
    git: GitRunner,
    depth: int = 0,
    seen: set[Any] | None = None,
) -> bool:
    seen = seen if seen is not None else set()
    seen.add(pr.get("number"))
    if _merge_commit_oid(pr) is None:
        return False
    merge_commit = _resolve_oid(git, repo, _merge_commit_oid(pr))
    if _reachable(git, repo, merge_commit, tips):
        return True
    if _reachable(git, repo, _resolve_oid(git, repo, pr.get("headRefOid")), tips):
        return True
    target = _short_name(str(pr.get("baseRefName", "")))
    if target in preserved or depth >= MAX_CHAIN_DEPTH or merge_commit is None:
        return False
    for parent in pr_lookup(repo, head=target) or []:
        if _state(parent) != "MERGED" or parent.get("number") in seen:
            continue
        parent_head = _resolve_oid(git, repo, parent.get("headRefOid"))
        if parent_head is None or _is_ancestor(git, repo, merge_commit, parent_head) is not True:
            continue
        if _integrated(parent, repo, pr_lookup, preserved, tips, git, depth + 1, seen):
            return True
    return False


def _last_commit(git: GitRunner, repo: str | Path, oid: str) -> dict[str, str | None]:
    proc = git(repo, "log", "-1", "--format=%an%x09%cI", oid)
    if proc.returncode != 0 or "\t" not in proc.stdout:
        return {"author": None, "committed_at": None}
    author, _, committed = proc.stdout.strip().partition("\t")
    return {"author": author, "committed_at": committed}


def _evaluate_pr(
    result: dict[str, Any],
    pr: dict[str, Any],
    repo: str | Path,
    base_oid: str,
    tip: str,
    git: GitRunner,
    scratch: ScratchPolicy | None = None,
) -> tuple[bool, str]:
    raw_oid = pr.get("headRefOid")
    if not isinstance(raw_oid, str) or not OID_PATTERN.match(raw_oid):
        return False, "headRefOid unavailable"
    result["head_ref_oid"] = raw_oid
    head_oid = _resolve(git, repo, raw_oid)
    if head_oid is None:
        return False, "headRefOid not available locally"
    if tip == head_oid or _is_ancestor(git, repo, tip, head_oid) is True:
        _safe(result, 2, f"merged PR #{pr.get('number')} contains the tip")
        return True, result["reason"]
    if _is_ancestor(git, repo, head_oid, tip) is True:
        outside = _ok(git(repo, "rev-list", "--count", tip, "--not", head_oid, base_oid))
        if outside == "0" or patch_in_base(repo, base_oid, tip, head_oid, git, scratch) is True:
            _safe(result, 3, f"commits after merged PR #{pr.get('number')} are in the base")
            return True, result["reason"]
        return False, "commits after the PR head are not in the base"
    equivalent = squash_equivalent(repo, base_oid, tip, git, scratch)
    if equivalent is True:
        _safe(result, 4, f"patch-equivalent in the base and content in merged PR #{pr.get('number')}")
        return True, result["reason"]
    if equivalent is False:
        return False, "tip diverges from the PR head and its patch is not in the base"
    return False, "tip diverges from the PR head and the comparison is inconclusive"


def classify_branch(
    repo: str | Path,
    branch: str,
    base: str,
    pr_lookup: PrLookup,
    *,
    remote: str | None = None,
    protected: Sequence[str] = (),
    preserved: Sequence[str] = DEFAULT_PRESERVED,
    git: GitRunner = run_git,
    scratch: ScratchPolicy | None = None,
) -> dict[str, Any]:
    result, _stage = classify_branch_staged(
        repo,
        branch,
        base,
        pr_lookup,
        remote=remote,
        protected=protected,
        preserved=preserved,
        git=git,
        scratch=scratch,
    )
    return result


def classify_branch_staged(
    repo: str | Path,
    branch: str,
    base: str,
    pr_lookup: PrLookup,
    *,
    remote: str | None = None,
    protected: Sequence[str] = (),
    preserved: Sequence[str] = DEFAULT_PRESERVED,
    git: GitRunner = run_git,
    scratch: ScratchPolicy | None = None,
) -> tuple[dict[str, Any], str]:
    ref = f"refs/remotes/{remote}/{branch}" if remote else f"refs/heads/{branch}"
    result = _blank(branch, ref)
    if not _valid_name(branch) or (remote is not None and not _valid_remote(remote)):
        return _pending(result, "unsupported branch name"), STAGE_GUARD
    base_short = _short_name(base, remote)
    never = _never_name_reason(branch, base_short, protected)
    listed = _list_refs(git, repo, f"refs/remotes/{remote}/" if remote else "refs/heads/")
    if listed is None:
        return _pending(result, "ref listing unavailable"), STAGE_GUARD
    variants = _case_variants(listed, ref)
    if ref not in listed:
        if variants:
            reason = f"never: the name differs only in case from the existing ref {variants[0]}"
            return _pending(result, reason, True), STAGE_GUARD
        if never:
            return _pending(result, never, never=True), STAGE_GUARD
        return _pending(result, "branch ref not found"), STAGE_GUARD
    if variants:
        return _pending(result, f"never: another ref differs only in case ({variants[0]})", never=True), STAGE_GUARD
    tip = _resolve(git, repo, ref)
    if tip is None or tip != listed[ref]:
        return _pending(result, "branch ref not found"), STAGE_GUARD
    result["tip_oid"] = tip
    result.update(_last_commit(git, repo, tip))
    base_oid = _resolve(git, repo, base)
    if base_oid is None:
        return _pending(result, "base ref not resolvable"), STAGE_GUARD
    if never:
        return _pending(result, never, never=True), STAGE_GUARD
    if remote is None:
        used = branches_in_use(repo, git)
        if used is None:
            return _pending(result, "worktree list unavailable"), STAGE_GUARD
        if _in_use(used, ref):
            return _pending(result, "never: checked out in a worktree", never=True), STAGE_GUARD

    heads = pr_lookup(repo, head=branch)
    opened_as_base = pr_lookup(repo, base=branch)
    if heads is None or opened_as_base is None:
        open_heads = [pr for pr in heads or [] if _state(pr) == "OPEN"]
        open_bases = [pr for pr in opened_as_base or [] if _state(pr) == "OPEN"]
        if open_heads:
            return _pending(result, f"never: head of an open PR (#{open_heads[0].get('number')})", True), STAGE_GUARD
        if open_bases:
            return _pending(result, f"never: base of an open PR (#{open_bases[0].get('number')})", True), STAGE_GUARD
        return _pending(result, "PR lookup unavailable"), STAGE_LOOKUP_UNAVAILABLE
    if any(pr.get("headRefName") not in (None, branch) for pr in heads):
        return _pending(result, "PR data contradicts the branch name"), STAGE_ERROR
    result["pr_numbers"] = sorted(pr["number"] for pr in heads if "number" in pr)
    open_heads = [pr for pr in heads if _state(pr) == "OPEN"]
    if open_heads:
        label = "dependabot branch with an open PR" if branch.startswith("dependabot/") else "head of an open PR"
        return _pending(result, f"never: {label} (#{open_heads[0].get('number')})", never=True), STAGE_GUARD
    open_bases = [pr for pr in opened_as_base if _state(pr) == "OPEN"]
    if open_bases:
        return _pending(result, f"never: base of an open PR (#{open_bases[0].get('number')})", never=True), STAGE_GUARD

    ancestor = _is_ancestor(git, repo, tip, base_oid)
    if ancestor is True:
        return _safe(result, 1, "tip is an ancestor of the base"), STAGE_EVIDENCE
    if ancestor is None:
        return _pending(result, "ancestry check failed"), STAGE_ERROR

    merged = [pr for pr in heads if _state(pr) == "MERGED"]
    if not merged:
        equivalent = squash_equivalent(repo, base_oid, tip, git, scratch)
        if equivalent is True:
            return _pending(result, "patch-equivalent in the base but no merged PR proves the content"), STAGE_EVIDENCE
        return _pending(result, "no merged PR and the tip is not an ancestor of the base"), STAGE_EVIDENCE
    preserved_set = set(preserved) | {base_short}
    tips = _preserved_tips(git, repo, preserved_set, remote, base_oid)
    if tips is None:
        return _pending(result, "preserved refs could not be listed"), STAGE_ERROR
    integrated = [pr for pr in merged if _integrated(pr, repo, pr_lookup, preserved_set, tips, git)]
    if not integrated:
        return _pending(result, "merged PR is not integrated into a preserved base"), STAGE_EVIDENCE
    reasons = []
    for pr in integrated:
        ok, reason = _evaluate_pr(result, pr, repo, base_oid, tip, git, scratch)
        if ok:
            return result, STAGE_EVIDENCE
        reasons.append(reason)
    return _pending(result, "; ".join(dict.fromkeys(reasons))), STAGE_EVIDENCE


def _utc_stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")


def _absolute(path: str | Path) -> Path:
    return Path(os.path.realpath(os.path.abspath(os.fspath(path))))


def _inside(parent: Path, child: Path) -> bool:
    parent_s = os.path.normcase(os.path.realpath(parent))
    child_s = os.path.normcase(os.path.realpath(child))
    return child_s == parent_s or child_s.startswith(parent_s.rstrip(os.sep) + os.sep)


def _worktree_roots(repo: str | Path, git: GitRunner = run_git) -> list[str]:
    return [entry["worktree"] for entry in linked_worktrees(repo, git) or [] if entry.get("worktree")]


def plan_branch_deletion(
    repo: str | Path,
    classifications: Sequence[dict[str, Any]],
    backup_dir: str | Path,
    *,
    scope: str = "local",
    remote: str = "origin",
    keep: Sequence[str] = (),
    stamp: str | None = None,
    git: GitRunner = run_git,
    cold_storage_root: str | Path | None = None,
    sync_roots: Sequence[str | Path] = (),
    probes: Probes | None = None,
    approval: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    errors: list[str] = []
    repo_path = _absolute(repo)
    backup = _absolute(backup_dir)
    cold_root = (
        None if cold_storage_root is None or not str(cold_storage_root).strip() else _absolute(cold_storage_root)
    )
    if scope not in ("local", "remote"):
        errors.append(f"unknown scope {scope}")
    if not _valid_remote(remote):
        errors.append("invalid remote name")
    if _inside(repo_path, backup) or any(_inside(Path(root), backup) for root in _worktree_roots(repo_path, git)):
        errors.append("backup directory is inside the repository")
    cold = verify_cold_storage(cold_root, sync_roots=sync_roots, repo=repo_path, probes=probes)
    if not cold["ok"]:
        errors.append(cold["reason"])
    elif cold_root is None or not _inside(cold_root, backup):
        errors.append(f"{COLD_STORAGE_CODE}: backup directory is outside the cold storage root")
    keep_names = {_short_name(name, remote) for name in keep}
    in_use = branches_in_use(repo, git) if scope == "local" else set()
    if in_use is None:
        errors.append("worktree list unavailable")
        in_use = set()
    approved_items: Mapping[str, Any] = approval.get("items", {}) if approval else {}
    listed_refs = _list_refs(git, repo_path, "refs/heads/" if scope == "local" else f"refs/remotes/{remote}/")
    if listed_refs is None:
        errors.append("ref listing unavailable")
        listed_refs = {}
    seen: dict[str, str] = {}
    items: list[dict[str, Any]] = []
    for entry in classifications:
        branch = str(entry.get("branch"))
        oid = entry.get("tip_oid")
        approved = approved_items.get(str(entry.get("ref")))
        owner_order = entry.get("rule") == OWNER_ORDER_RULE
        if owner_order:
            if (
                entry.get("status") != "owner-order"
                or entry.get("never")
                or entry.get("owner_order") is not True
                or approval is None
                or not isinstance(approved, Mapping)
                or approved.get("owner_order") is not True
            ):
                errors.append(f"{branch}: rule 5 requires an owner order in the approved plan")
                continue
            if bool(entry.get("no_pr_lookup")) != bool(approved.get("no_pr_lookup")):
                errors.append(f"{branch}: the PR lookup waiver differs from the approved plan")
                continue
        elif entry.get("status") != "safe" or entry.get("never") or entry.get("rule") not in (1, 2, 3, 4):
            errors.append(f"{branch}: not classified safe")
            continue
        if entry.get("delete_flag") not in ("-d", "-D") or not isinstance(oid, str) or not OID_PATTERN.match(oid):
            errors.append(f"{branch}: incomplete classification")
            continue
        ref = entry["ref"]
        if seen.get(ref, oid) != oid:
            errors.append(f"{branch}: the list gives two different OIDs")
            continue
        seen[ref] = oid
        if branch in keep_names:
            errors.append(f"{branch}: present in both the delete list and the keep list")
            continue
        if _in_use(in_use, f"refs/heads/{branch}"):
            errors.append(f"{branch}: checked out in a worktree")
            continue
        current = _resolve(git, repo, ref)
        if current != oid or listed_refs.get(ref) != oid:
            errors.append(f"{branch}: the list OID differs from the current ref")
            continue
        if _case_variants(listed_refs, ref):
            errors.append(f"{branch}: another ref differs only in case")
            continue
        if entry["rule"] not in (1, OWNER_ORDER_RULE) and not entry.get("head_ref_oid"):
            errors.append(f"{branch}: rule {entry['rule']} requires a headRefOid")
            continue
        if approval is not None and (not isinstance(approved, Mapping) or approved.get("oid") != oid):
            errors.append(f"{branch}: the approved identity differs from the classified OID")
            continue
        if not any(item["ref"] == ref for item in items):
            items.append(
                {
                    "branch": branch,
                    "ref": ref,
                    "oid": oid,
                    "head_ref_oid": entry.get("head_ref_oid"),
                    "rule": entry["rule"],
                    "delete_flag": entry["delete_flag"],
                    "method": "update-ref" if scope == "local" else "push-delete",
                    "pr_numbers": list(entry.get("pr_numbers", [])),
                    "plan_item_id": approved.get("id") if isinstance(approved, Mapping) else None,
                    "owner_order": owner_order,
                    "no_pr_lookup": owner_order and bool(entry.get("no_pr_lookup")),
                    "evidence": entry.get("reason") or None,
                }
            )
    if any(item["rule"] == OWNER_ORDER_RULE for item in items) and is_shallow(repo_path, git) is not False:
        errors.append(SHALLOW_CODE)
    bundle = backup / f"{stamp or _utc_stamp()}-{scope}.bundle"
    manifest = Path(f"{bundle}.manifest.json")
    refs = [item["ref"] for item in items]
    repo_arg = str(repo_path)
    steps: list[dict[str, Any]] = []
    if scope == "remote":
        steps.append({"step": "fetch", "argv": ["git", "-C", repo_arg, "fetch", remote]})
    steps.extend(
        [
            {"step": "bundle", "argv": ["git", "-C", repo_arg, "bundle", "create", str(bundle), *refs]},
            {"step": "verify", "argv": ["git", "-C", repo_arg, "bundle", "verify", str(bundle)]},
            {"step": "list-heads", "argv": ["git", "-C", repo_arg, "bundle", "list-heads", str(bundle)]},
            {"step": "restore-test", "refs": refs},
            {"step": "manifest", "path": str(manifest)},
        ]
    )
    steps.extend({"step": "delete", "ref": item["ref"], "oid": item["oid"], "method": item["method"]} for item in items)
    return {
        "ok": not errors and bool(items),
        "errors": errors if errors or items else ["nothing to delete"],
        "scope": scope,
        "remote": remote,
        "cold_storage": cold,
        "items": items,
        "bundle": str(bundle),
        "manifest": str(manifest),
        "steps": steps,
        "approval": dict(approval) if approval is not None else None,
    }


def delete_local_branch(
    repo: str | Path, ref: str, oid: str, *, git: GitRunner = run_git, protected: Sequence[str] = ()
) -> dict[str, Any]:
    full = ref if ref.startswith("refs/heads/") else f"refs/heads/{ref}"
    outcome: dict[str, Any] = {"ok": False, "ref": full, "oid": oid, "reason": ""}
    name = full[len("refs/heads/") :]
    if not isinstance(oid, str) or not OID_PATTERN.match(oid) or not _valid_name(name):
        outcome["reason"] = "invalid ref or OID"
        return outcome
    never = _never_name_reason(name, "", protected)
    if never:
        outcome["reason"] = never
        return outcome
    listed = _list_refs(git, repo, "refs/heads/")
    if listed is None:
        outcome["reason"] = "ref listing unavailable"
        return outcome
    if full not in listed:
        variants = _case_variants(listed, full)
        outcome["reason"] = (
            f"never: the name differs only in case from the existing ref {variants[0]}"
            if variants
            else "ref not found in the ref listing"
        )
        return outcome
    if _case_variants(listed, full):
        outcome["reason"] = "another ref differs only in case"
        return outcome
    used = branches_in_use(repo, git)
    if used is None or _in_use(used, full):
        outcome["reason"] = "worktree list unavailable" if used is None else "checked out in a worktree"
        return outcome
    if listed[full] != oid:
        outcome["reason"] = "ref OID changed since approval"
        return outcome
    proc = git(repo, "update-ref", "-d", full, oid)
    if proc.returncode != 0:
        outcome["reason"] = proc.stderr.strip() or "update-ref failed"
        return outcome
    after = _list_refs(git, repo, "refs/heads/")
    if after is None or full in after:
        outcome["reason"] = "ref still present after deletion"
        return outcome
    outcome.update(ok=True, reason="deleted")
    return outcome


def _remote_heads(git: GitRunner, repo: str | Path, remote: str) -> dict[str, str] | None:
    proc = git(repo, "ls-remote", "--heads", remote)
    if proc.returncode != 0:
        return None
    heads = {}
    for line in proc.stdout.splitlines():
        oid, _, ref = line.partition("\t")
        if OID_PATTERN.match(oid) and ref:
            heads[ref] = oid
    return heads


def delete_remote_branch(
    repo: str | Path,
    remote: str,
    branch: str,
    oid: str,
    *,
    pr_lookup: PrLookup,
    known_pr_numbers: Iterable[Any] = (),
    protected: Sequence[str] = (),
    git: GitRunner = run_git,
    pr_lookup_waived: bool = False,
) -> dict[str, Any]:
    full = f"refs/heads/{branch}"
    outcome: dict[str, Any] = {"ok": False, "ref": full, "oid": oid, "reason": "", "halt": False, "mutated": False}
    if not isinstance(oid, str) or not OID_PATTERN.match(oid) or not _valid_name(branch) or not _valid_remote(remote):
        outcome["reason"] = "invalid branch, remote or OID"
        return outcome
    never = _never_name_reason(branch, "", protected)
    if never:
        outcome["reason"] = never
        return outcome
    blocker = _pr_blocker(repo, {"branch": branch, "pr_numbers": list(known_pr_numbers)}, pr_lookup, pr_lookup_waived)
    if blocker:
        outcome.update(reason=blocker, halt=True)
        return outcome
    before = _remote_heads(git, repo, remote)
    if before is None:
        outcome.update(reason="ls-remote failed", halt=True)
        return outcome
    if before.get(full) != oid:
        variants = _case_variants(before, full)
        reason = "remote OID changed since approval"
        outcome.update(
            reason=f"never: the name differs only in case from {variants[0]}" if variants else reason, halt=True
        )
        return outcome
    if _case_variants(before, full):
        outcome.update(reason="another remote ref differs only in case", halt=True)
        return outcome
    outcome["mutated"] = True
    proc = git(repo, "push", f"--force-with-lease={full}:{oid}", remote, "--delete", full)
    if proc.returncode != 0:
        outcome.update(reason=proc.stderr.strip() or "push failed", halt=True)
        return outcome
    after = _remote_heads(git, repo, remote)
    if after is None or full in after:
        outcome.update(reason="branch still present on the remote after deletion", halt=True)
        return outcome
    outcome.update(ok=True, reason="deleted")
    return outcome


def delete_remote_branches(
    repo: str | Path,
    remote: str,
    items: Sequence[dict[str, Any]],
    *,
    pr_lookup: PrLookup,
    batch_size: int = 5,
    protected: Sequence[str] = (),
    git: GitRunner = run_git,
    journal: ExecutionJournal | None = None,
    backup: str | None = None,
) -> dict[str, Any]:
    initial = _remote_heads(git, repo, remote)
    summary: dict[str, Any] = {"deleted": [], "results": [], "halted": None, "final_check": None}
    if initial is None:
        summary["halted"] = "ls-remote failed"
        return summary
    size = max(1, batch_size)
    for start in range(0, len(items), size):
        for item in items[start : start + size]:
            item_oid = item.get("oid") or item["tip_oid"]
            ref = f"refs/remotes/{remote}/{item['branch']}"
            attempt_id = None
            if journal is not None:
                if journal.should_stop():
                    summary["halted"] = f"{item['branch']}: the execution log stopped the batch"
                    break
                try:
                    attempt_id = journal.attempt(item.get("plan_item_id"), ref, backup)
                except (OSError, ValueError) as exc:
                    summary["halted"] = f"{item['branch']}: the attempt could not be logged ({type(exc).__name__})"
                    break
            outcome = delete_remote_branch(
                repo,
                remote,
                item["branch"],
                item_oid,
                pr_lookup=pr_lookup,
                known_pr_numbers=item.get("pr_numbers", ()),
                protected=protected,
                git=git,
                pr_lookup_waived=item.get("rule") == OWNER_ORDER_RULE and item.get("no_pr_lookup") is True,
            )
            summary["results"].append(outcome)
            if outcome["ok"]:
                summary["deleted"].append(outcome["ref"])
            if journal is not None:
                status = "ok" if outcome["ok"] else ("failed" if outcome.get("mutated") else "refused")
                try:
                    journal.result(item.get("plan_item_id"), ref, status, outcome["reason"], backup, attempt_id)
                except (OSError, ValueError) as exc:
                    summary["halted"] = f"{item['branch']}: the result could not be logged ({type(exc).__name__})"
                    break
            if not outcome["ok"]:
                summary["halted"] = f"{item['branch']}: {outcome['reason']}"
                break
        if summary["halted"]:
            break
    final = _remote_heads(git, repo, remote)
    expected = {ref: oid for ref, oid in initial.items() if ref not in summary["deleted"]}
    summary["final_check"] = {"ok": final == expected}
    return summary


def _read_heads(output: str) -> set[tuple[str, str]]:
    heads = set()
    for line in output.splitlines():
        oid, _, ref = line.strip().partition(" ")
        if OID_PATTERN.match(oid) and ref:
            heads.add((oid, ref))
    return heads


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


class PlanRefusal(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


PLAN_VERSION = 2
PLAN_MAX_ITEMS = 50000
PLAN_MAX_BYTES = 16 * 1024 * 1024
PLAN_TOP_FIELDS = ("version", "created_utc", "hashes", "frozen_list_sha256", "items", "plan_sha256")
PLAN_HASH_FIELDS = ("code_sha256", "config_sha256", "catalog_sha256")
PLAN_ITEM_FIELDS = (
    "id",
    "path",
    "kind",
    "action",
    "bytes",
    "mtime_utc",
    "recovery",
    "catalog_id",
    "rule",
    "backup",
    "destination",
    "approved_identity",
    "decision",
    "decided_by",
    "decided_utc",
    "evidence_state",
    "links_inside",
    "secret_shaped",
    "protected_count",
    "unverifiable",
)
PLAN_ACTIONS = (
    "delete",
    "move",
    "empty-dir-delete",
    "git-branch-delete",
    "git-update-ref-delete",
    "git-push-delete",
    "docker-rmi",
    "docker-volume-rm",
    "docker-builder-prune",
    "registry-delete",
)
PLAN_RECOVERIES = ("regenerable", "recoverable", "quarantine", "irrecoverable")
PLAN_DECISIONS = ("approved", "rejected", "pending")
PLAN_EVIDENCE_STATES = ("ok", "unknown")
SHA256_PATTERN = re.compile(r"^[0-9a-fA-F]{64}\Z")
ISO_PREFIX_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}")
ISO_ZULU_PATTERN = re.compile(r"^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,7}))?Z\Z")
CANONICAL_UTC_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{7}Z\Z")


def _json_literal(text: str) -> str:
    out = ['"']
    units = text.encode("utf-16-le", "surrogatepass")
    for index in range(0, len(units), 2):
        code = units[index] | (units[index + 1] << 8)
        if code == 34:
            out.append('\\"')
        elif code == 92:
            out.append("\\\\")
        elif code == 8:
            out.append("\\b")
        elif code == 12:
            out.append("\\f")
        elif code == 10:
            out.append("\\n")
        elif code == 13:
            out.append("\\r")
        elif code == 9:
            out.append("\\t")
        elif code < 32 or code > 126:
            out.append(f"\\u{code:04x}")
        else:
            out.append(chr(code))
    out.append('"')
    return "".join(out)


def canonical_json(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return _json_literal(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, Mapping):
        names = sorted((str(key) for key in value), key=lambda name: name.encode("utf-16-be", "surrogatepass"))
        return "{" + ",".join(f"{_json_literal(name)}:{canonical_json(value[name])}" for name in names) + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(canonical_json(element) for element in value) + "]"
    raise PlanRefusal("value-unsupported")


def _canonical_timestamp(text: str) -> str:
    match = ISO_ZULU_PATTERN.match(text)
    if match is None:
        raise PlanRefusal("timestamp-ambiguous")
    year, month, day, hour, minute, second = (int(match.group(index)) for index in range(1, 7))
    try:
        datetime(year, month, day, hour, minute, second)
    except ValueError as exc:
        raise PlanRefusal("timestamp-ambiguous") from exc
    fraction = (match.group(7) or "").ljust(7, "0")
    return f"{year:04d}-{month:02d}-{day:02d}T{hour:02d}:{minute:02d}:{second:02d}.{fraction}Z"


def _normalize_loaded(value: Any) -> Any:
    if isinstance(value, str):
        return _canonical_timestamp(value) if ISO_PREFIX_PATTERN.match(value) else value
    if isinstance(value, float):
        raise PlanRefusal("number-unsupported")
    if isinstance(value, dict):
        return {key: _normalize_loaded(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_normalize_loaded(item) for item in value]
    return value


def _strict_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    folded: set[str] = set()
    for key, value in pairs:
        if key in result or key.casefold() in folded:
            raise PlanRefusal("duplicate-key")
        result[key] = value
        folded.add(key.casefold())
    return result


def _reject_constant(_name: str) -> Any:
    raise PlanRefusal("number-unsupported")


def plan_sha256(plan: Mapping[str, Any]) -> str:
    body = {key: value for key, value in plan.items() if key != "plan_sha256"}
    return hashlib.sha256(canonical_json(body).encode("utf-8")).hexdigest()


def _validate_plan_structure(plan: Any) -> list[dict[str, Any]]:
    if not isinstance(plan, dict):
        raise PlanRefusal("unreadable")
    if "version" in plan:
        version = plan["version"]
        if isinstance(version, bool) or not isinstance(version, int) or version != PLAN_VERSION:
            raise PlanRefusal("version-unsupported")
    for field in PLAN_TOP_FIELDS:
        if field not in plan:
            raise PlanRefusal(f"missing-field:{field}")
    for name in plan:
        if name not in PLAN_TOP_FIELDS:
            raise PlanRefusal(f"unknown-field:{name}")
    hashes = plan["hashes"]
    if not isinstance(hashes, dict):
        raise PlanRefusal("missing-field:hashes")
    for name in hashes:
        if name not in PLAN_HASH_FIELDS:
            raise PlanRefusal(f"unknown-field:hashes.{name}")
    for field in PLAN_HASH_FIELDS:
        if field not in hashes:
            raise PlanRefusal(f"missing-field:hashes.{field}")
        if not isinstance(hashes[field], str) or not SHA256_PATTERN.match(hashes[field]):
            raise PlanRefusal(f"hash-invalid:{field}")
    frozen = plan["frozen_list_sha256"]
    if frozen is not None and (not isinstance(frozen, str) or not SHA256_PATTERN.match(frozen)):
        raise PlanRefusal("hash-invalid:frozen_list_sha256")
    items = plan["items"]
    if not isinstance(items, list):
        raise PlanRefusal("items-invalid")
    if len(items) > PLAN_MAX_ITEMS:
        raise PlanRefusal("too-many-items")
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            raise PlanRefusal("item-invalid:null")
        item_id = item.get("id")
        label = item_id if isinstance(item_id, str) else ""
        for field in PLAN_ITEM_FIELDS:
            if field not in item:
                raise PlanRefusal(f"item-invalid:{label}:missing-{field}")
        for name in item:
            if name not in PLAN_ITEM_FIELDS:
                raise PlanRefusal(f"item-invalid:{label}:unknown-{name}")
        if not isinstance(item_id, str) or not item_id.strip() or item_id in seen:
            raise PlanRefusal(f"item-invalid:{label}:id")
        seen.add(item_id)
        if item["action"] not in PLAN_ACTIONS:
            raise PlanRefusal(f"item-invalid:{label}:action")
        if item["recovery"] not in PLAN_RECOVERIES:
            raise PlanRefusal(f"item-invalid:{label}:recovery")
        if item["decision"] not in PLAN_DECISIONS:
            raise PlanRefusal(f"item-invalid:{label}:decision")
        if item["decision"] == "approved":
            decided_by = item["decided_by"]
            decided_utc = item["decided_utc"]
            if not isinstance(decided_by, str) or not decided_by.strip():
                raise PlanRefusal(f"item-invalid:{label}:decided")
            if not isinstance(decided_utc, str) or not CANONICAL_UTC_PATTERN.match(decided_utc):
                raise PlanRefusal(f"item-invalid:{label}:decided")
        if item["evidence_state"] not in PLAN_EVIDENCE_STATES:
            raise PlanRefusal(f"item-invalid:{label}:evidence_state")
    return items


def load_approved_plan(path: str | Path, expected_sha256: str) -> dict[str, Any]:
    expected = str(expected_sha256 or "").strip()
    if not SHA256_PATTERN.match(expected):
        raise PlanRefusal("expected-hash-invalid")
    source = _absolute(path)
    try:
        if not source.is_file() or source.stat().st_size > PLAN_MAX_BYTES:
            raise PlanRefusal("unreadable")
        text = source.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise PlanRefusal("unreadable") from exc
    if text.startswith("﻿"):
        text = text[1:]
    try:
        loaded = json.loads(text, object_pairs_hook=_strict_object, parse_constant=_reject_constant)
    except (ValueError, RecursionError) as exc:
        raise PlanRefusal("unreadable") from exc
    plan = _normalize_loaded(loaded)
    items = _validate_plan_structure(plan)
    declared = plan["plan_sha256"]
    computed = plan_sha256(plan)
    if not isinstance(declared, str) or declared.lower() != computed:
        raise PlanRefusal("plan-hash-mismatch")
    if expected.lower() != computed:
        raise PlanRefusal("expected-hash-mismatch")
    for item in items:
        if item["decision"] == "pending" or item["evidence_state"] == "unknown":
            raise PlanRefusal("plan-has-pending")
    return plan


def rule_tokens(rule: Any) -> set[str]:
    if not isinstance(rule, str):
        return set()
    return {token for token in RULE_TOKEN_SPLIT.split(rule) if token}


def _known_rule_token(token: str) -> bool:
    if token in KNOWN_RULE_TOKENS:
        return True
    return any(token.startswith(prefix) and len(token) > len(prefix) for prefix in KNOWN_RULE_TOKEN_PREFIXES)


def approved_git_items(plan: Mapping[str, Any], scope: str, remote: str) -> list[dict[str, Any]]:
    action = "git-update-ref-delete" if scope == "local" else "git-push-delete"
    prefix = "refs/heads/" if scope == "local" else f"refs/remotes/{remote}/"
    if scope not in ("local", "remote") or not _valid_remote(remote):
        raise PlanRefusal("scope-invalid")
    selected: list[dict[str, Any]] = []
    refs: set[str] = set()
    for item in plan["items"]:
        if item["action"] != action or item["decision"] != "approved":
            continue
        label = str(item["id"])
        identity = item["approved_identity"]
        if not isinstance(identity, str) or not APPROVED_OID_PATTERN.match(identity):
            raise PlanRefusal(f"identity-invalid:{label}")
        if item["recovery"] == "irrecoverable":
            raise PlanRefusal(f"irrecoverable-not-supported:{label}")
        ref = item["path"]
        if not isinstance(ref, str) or not ref.startswith(prefix) or not _valid_name(ref[len(prefix) :]):
            raise PlanRefusal(f"item-path-invalid:{label}")
        if ref in refs:
            raise PlanRefusal(f"item-duplicate-ref:{label}")
        refs.add(ref)
        tokens = rule_tokens(item["rule"])
        owner_order = OWNER_ORDER_TOKEN in tokens
        if owner_order and any(not _known_rule_token(token) for token in tokens):
            raise PlanRefusal(f"rule-token-unknown:{label}")
        selected.append(
            {
                "id": label,
                "ref": ref,
                "branch": ref[len(prefix) :],
                "oid": identity,
                "owner_order": owner_order,
                "no_pr_lookup": owner_order and NO_PR_LOOKUP_TOKEN in tokens,
            }
        )
    return selected


def _owner_order_entry(
    classified: dict[str, Any], stage: str, item: Mapping[str, Any], default_branch: str | None = None
) -> dict[str, Any] | str:
    if classified.get("never"):
        return classified["reason"] or "never"
    if default_branch is not None and str(item["branch"]).casefold() == default_branch.casefold():
        return f"never: default branch of the remote ({default_branch})"
    if stage == STAGE_LOOKUP_UNAVAILABLE:
        if not item.get("no_pr_lookup"):
            return classified["reason"] or "PR lookup unavailable"
    elif stage != STAGE_EVIDENCE:
        return classified["reason"] or "not eligible for an owner order"
    entry = dict(classified)
    entry.update(
        rule=OWNER_ORDER_RULE,
        delete_flag="-D",
        status="owner-order",
        never=False,
        owner_order=True,
        no_pr_lookup=stage == STAGE_LOOKUP_UNAVAILABLE and bool(item.get("no_pr_lookup")),
        reason=f"owner order; classification: {classified['reason'] or classified['status']}",
    )
    return entry


LOG_FILE_NAME = "execution-log.jsonl"
LOG_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
LOG_SCHEMA = 1
LOG_REASON_LIMIT = 240
LOG_STOP_STATUSES = frozenset({"failed", "unknown"})
LOG_STATUSES = frozenset({"ok", "skipped", "failed", "refused", "unknown"})
DEFAULT_LOT = "git-branches"


def format_log_timestamp(moment: datetime) -> str:
    utc = moment.astimezone(UTC)
    return utc.strftime("%Y-%m-%dT%H:%M:%S.") + f"{utc.microsecond:06d}0Z"


def _secret_shaped_value(value: str) -> bool:
    patterns, _source = effective_secret_patterns()
    return any(segment and is_secret_shaped(segment, patterns) for segment in re.split(r"[\\/]", value))


def _log_path_fields(value: str | None, name: str) -> dict[str, Any]:
    if not value:
        return {name: None, f"{name}_redacted": False}
    if _secret_shaped_value(value):
        segments = [part for part in re.split(r"[\\/]", value) if part]
        return {
            name: None,
            f"{name}_redacted": True,
            f"{name}_segments": len(segments),
            f"{name}_sha256_12": hashlib.sha256(value.lower().encode("utf-8")).hexdigest()[:12],
        }
    return {name: value, f"{name}_redacted": False}


def _log_reason(reason: str | None, literals: Sequence[str]) -> str | None:
    if not reason:
        return None
    text = reason
    for literal in literals:
        if literal:
            text = re.sub(re.escape(literal), "<path>", text, flags=re.IGNORECASE)
    text = re.sub(r"[\x00-\x1f]+", " ", text).strip()[:LOG_REASON_LIMIT]
    return text or None


class ExecutionJournal:
    def __init__(
        self,
        path: str | Path,
        lot: str = DEFAULT_LOT,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        resolved = _absolute(path)
        if resolved.name != LOG_FILE_NAME or not resolved.is_file():
            raise ValueError("the execution log is missing or is not named execution-log.jsonl")
        run_id = resolved.parent.name
        if not LOG_NAME_PATTERN.match(run_id) or run_id.endswith("."):
            raise ValueError("the execution log folder is not a valid run id")
        if not LOG_NAME_PATTERN.match(lot) or lot.endswith("."):
            raise ValueError("invalid lot name")
        self.path = resolved
        self.run_id = run_id
        self.lot = lot
        self._clock = clock or (lambda: datetime.now(UTC))

    def _entries(self) -> tuple[list[dict[str, Any]], int, bool]:
        text = self.path.read_bytes().decode("utf-8", errors="replace")
        parts = text.split("\n")
        entries: list[dict[str, Any]] = []
        corrupt = 0
        truncated = False
        for index, part in enumerate(parts):
            line = part.rstrip("\r")
            if not line.strip():
                continue
            try:
                parsed = json.loads(line)
            except ValueError:
                parsed = None
            if isinstance(parsed, dict) and "lot" in parsed and "status" in parsed:
                entries.append(parsed)
            elif index == len(parts) - 1:
                truncated = True
            else:
                corrupt += 1
        return entries, corrupt, truncated

    def open_attempts(self) -> list[dict[str, Any]]:
        entries, _corrupt, _truncated = self._entries()
        open_items: dict[str, dict[str, Any]] = {}
        for entry in entries:
            attempt_id = str(entry.get("attempt_id") or "")
            if not attempt_id:
                continue
            phase = entry.get("phase")
            if phase == "attempt":
                open_items[attempt_id] = entry
            elif phase in ("result", "reconciled"):
                open_items.pop(attempt_id, None)
        return list(open_items.values())

    def should_stop(self) -> bool:
        try:
            entries, corrupt, truncated = self._entries()
            if corrupt or truncated:
                return True
            if any(
                entry.get("phase") != "attempt" and str(entry.get("status")) in LOG_STOP_STATUSES for entry in entries
            ):
                return True
            return bool(self.open_attempts())
        except OSError:
            return True

    def _record(
        self,
        item_id: str | None,
        ref: str | None,
        status: str,
        reason: str | None,
        backup: str | None,
        attempt_id: str | None,
        phase: str,
        action: str = "branch-delete",
    ) -> dict[str, Any]:
        if status not in LOG_STATUSES:
            raise ValueError("invalid status")
        record: dict[str, Any] = {
            "schema": LOG_SCHEMA,
            "utc": format_log_timestamp(self._clock()),
            "run_id": self.run_id,
            "lot": self.lot,
            "action": action,
            "status": status,
            "plan_item_id": item_id or None,
            "bytes": None,
        }
        record.update(_log_path_fields(ref, "path"))
        record.update(_log_path_fields(backup, "backup"))
        literals = [ref or ""] if record["path_redacted"] else []
        if record["backup_redacted"]:
            literals.append(backup or "")
        record["reason"] = _log_reason(reason, literals)
        if attempt_id:
            record["attempt_id"] = attempt_id
            record["phase"] = phase
        return record

    def _append(self, record: dict[str, Any]) -> None:
        payload = (canonical_json(record) + "\n").encode("utf-8")
        with self.path.open("r+b") as handle:
            handle.seek(0, os.SEEK_END)
            length = handle.tell()
            if length:
                handle.seek(length - 1)
                if handle.read(1) != b"\n":
                    handle.seek(0)
                    data = handle.read()
                    keep = data.rfind(b"\n") + 1
                    try:
                        parsed = json.loads(data[keep:].decode("utf-8"))
                    except (ValueError, UnicodeDecodeError):
                        parsed = None
                    if isinstance(parsed, dict) and "lot" in parsed and "status" in parsed:
                        handle.seek(0, os.SEEK_END)
                        handle.write(b"\n")
                    else:
                        handle.truncate(keep)
                        marker = self._record(None, None, "unknown", "truncated-tail-discarded", None, None, "", "skip")
                        payload = (canonical_json(marker) + "\n").encode("utf-8") + payload
            handle.seek(0, os.SEEK_END)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())

    def attempt(self, item_id: str | None, ref: str | None, backup: str | None) -> str:
        attempt_id = uuid.uuid4().hex
        self._append(self._record(item_id, ref, "unknown", "attempt", backup, attempt_id, "attempt"))
        return attempt_id

    def result(
        self,
        item_id: str | None,
        ref: str | None,
        status: str,
        reason: str | None,
        backup: str | None,
        attempt_id: str | None = None,
    ) -> None:
        self._append(self._record(item_id, ref, status, reason, backup, attempt_id, "result"))


def prepare_approved_deletion(
    repo: str | Path,
    plan_path: str | Path,
    expected_sha256: str,
    backup_dir: str | Path,
    *,
    base: str,
    scope: str = "local",
    remote: str = "origin",
    pr_lookup: PrLookup,
    protected: Sequence[str] = (),
    cold_storage_root: str | Path | None = None,
    sync_roots: Sequence[str | Path] = (),
    scratch: ScratchPolicy | None = None,
    git: GitRunner = run_git,
    stamp: str | None = None,
    probes: Probes | None = None,
) -> dict[str, Any]:
    try:
        approved_plan = load_approved_plan(plan_path, expected_sha256)
        wanted = approved_git_items(approved_plan, scope, remote)
    except PlanRefusal as exc:
        return {
            "ok": False,
            "errors": [exc.reason],
            "scope": scope,
            "remote": remote,
            "items": [],
            "refusals": [],
            "approval": None,
            "steps": [],
            "bundle": None,
            "manifest": None,
            "cold_storage": None,
        }
    entries: list[dict[str, Any]] = []
    refusals: list[dict[str, Any]] = []
    approval_items: dict[str, dict[str, Any]] = {}
    default_branch = remote_default_branch(repo, remote, git) if any(item["owner_order"] for item in wanted) else None
    for item in wanted:
        classified, stage = classify_branch_staged(
            repo,
            item["branch"],
            base,
            pr_lookup,
            remote=remote if scope == "remote" else None,
            protected=protected,
            git=git,
            scratch=scratch,
        )
        owner_ordered = item["owner_order"] is True and classified["status"] != "safe"
        if classified["ref"] != item["ref"] or (classified["status"] != "safe" and not owner_ordered):
            refusals.append({"id": item["id"], "ref": item["ref"], "reason": classified["reason"] or "not safe"})
            continue
        if owner_ordered and (classified.get("never") or classified["tip_oid"] is None):
            refusals.append({"id": item["id"], "ref": item["ref"], "reason": classified["reason"] or "not safe"})
            continue
        if classified["tip_oid"] != item["oid"]:
            refusals.append(
                {"id": item["id"], "ref": item["ref"], "reason": "the approved identity differs from the current ref"}
            )
            continue
        entry: dict[str, Any] | str = classified
        if owner_ordered:
            entry = _owner_order_entry(classified, stage, item, default_branch)
            if isinstance(entry, str):
                refusals.append({"id": item["id"], "ref": item["ref"], "reason": entry})
                continue
        entries.append(entry)
        approved: dict[str, Any] = {"id": item["id"], "oid": item["oid"]}
        if owner_ordered:
            approved["owner_order"] = True
            if entry["no_pr_lookup"]:
                approved["no_pr_lookup"] = True
        approval_items[item["ref"]] = approved
    approval = {"plan_sha256": str(approved_plan["plan_sha256"]).lower(), "items": approval_items}
    plan = plan_branch_deletion(
        repo,
        entries,
        backup_dir,
        scope=scope,
        remote=remote,
        stamp=stamp,
        git=git,
        cold_storage_root=cold_storage_root,
        sync_roots=sync_roots,
        probes=probes,
        approval=approval,
    )
    plan["refusals"] = refusals
    if refusals:
        plan["ok"] = False
        plan["errors"] = [f"{refusal['id']}: {refusal['reason']}" for refusal in refusals] + [
            error for error in plan["errors"] if error != "nothing to delete"
        ]
    return plan


def run_approved_deletion(
    repo: str | Path,
    *,
    plan_path: str | Path,
    expected_sha256: str,
    backup_dir: str | Path,
    base: str,
    scope: str = "local",
    remote: str = "origin",
    pr_lookup: PrLookup,
    journal: ExecutionJournal,
    apply: bool = False,
    protected: Sequence[str] = (),
    cold_storage_root: str | Path | None = None,
    sync_roots: Sequence[str | Path] = (),
    scratch: ScratchPolicy | None = None,
    git: GitRunner = run_git,
    stamp: str | None = None,
    probes: Probes | None = None,
    guard: Callable[[str | Path], dict[str, Any]] | None = None,
    batch_size: int = 5,
    cold_verifier: Callable[[], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    plan = prepare_approved_deletion(
        repo,
        plan_path,
        expected_sha256,
        backup_dir,
        base=base,
        scope=scope,
        remote=remote,
        pr_lookup=pr_lookup,
        protected=protected,
        cold_storage_root=cold_storage_root,
        sync_roots=sync_roots,
        scratch=scratch,
        git=git,
        stamp=stamp,
        probes=probes,
    )
    if apply:
        for refusal in plan.get("refusals", []):
            try:
                journal.result(refusal["id"], refusal["ref"], "refused", refusal["reason"], None, None)
            except (OSError, ValueError):
                plan["errors"].append(f"{refusal['id']}: the refusal could not be logged")
    report = execute_deletion_plan(
        repo,
        plan,
        apply=apply,
        pr_lookup=pr_lookup,
        guard=guard,
        batch_size=batch_size,
        protected=protected,
        git=git,
        cold_verifier=cold_verifier,
        journal=journal,
    )
    return {"plan": plan, "report": report, "refusals": plan.get("refusals", [])}


def _approval_covers(approval: Any, items: Sequence[Mapping[str, Any]]) -> bool:
    if not isinstance(approval, Mapping):
        return False
    digest = approval.get("plan_sha256")
    approved = approval.get("items")
    if not isinstance(digest, str) or not SHA256_PATTERN.match(digest) or not isinstance(approved, Mapping):
        return False
    for item in items:
        entry = approved.get(item.get("ref"))
        identity = item.get("plan_item_id")
        if not isinstance(entry, Mapping) or not identity or entry.get("id") != identity:
            return False
        if entry.get("oid") != item.get("oid") or not APPROVED_OID_PATTERN.match(str(item.get("oid"))):
            return False
        owner_order = item.get("rule") == OWNER_ORDER_RULE
        if owner_order != (item.get("owner_order") is True):
            return False
        if owner_order and entry.get("owner_order") is not True:
            return False
        if item.get("no_pr_lookup") and (not owner_order or entry.get("no_pr_lookup") is not True):
            return False
    return True


def _pr_blocker(repo: str | Path, item: Mapping[str, Any], pr_lookup: PrLookup, waived: bool = False) -> str | None:
    heads = pr_lookup(repo, head=item["branch"])
    bases = pr_lookup(repo, base=item["branch"])
    if (heads is None or bases is None) and not waived:
        return "PR lookup unavailable"
    if any(_state(pr) == "OPEN" for pr in [*(heads or []), *(bases or [])]):
        return "an open PR uses the branch as head or base"
    known = set(item.get("pr_numbers", ()))
    if any(pr.get("number") not in known for pr in heads or []):
        return "a new PR uses the same branch"
    return None


def bundle_restore_test(
    bundle: Path, items: Sequence[Mapping[str, Any]], cold_root: Path, git: GitRunner = run_git
) -> str | None:
    try:
        scratch = Path(tempfile.mkdtemp(prefix="restore-test-", dir=cold_root))
    except OSError as exc:
        return f"scratch repository could not be created ({type(exc).__name__})"
    try:
        target = scratch / "restore.git"
        if git(scratch, "init", "-q", "--bare", str(target)).returncode != 0:
            return "scratch repository could not be initialised"
        refspecs = [f"{item['ref']}:{item['ref']}" for item in items]
        fetched = git(target, "fetch", "-q", "--no-tags", str(bundle), *refspecs)
        if fetched.returncode != 0:
            return "fetch from the bundle failed"
        restored = _list_refs(git, target, "refs/")
        if restored is None:
            return "restored refs could not be listed"
        for item in items:
            if restored.get(item["ref"]) != item["oid"]:
                return f"{item['ref']} was not restored at its OID"
        return None
    finally:
        if sys.version_info >= (3, 12):
            shutil.rmtree(scratch, onexc=_on_rmtree_error)
        else:
            shutil.rmtree(scratch, onerror=_on_rmtree_error)


def execute_deletion_plan(
    repo: str | Path,
    plan: dict[str, Any],
    *,
    apply: bool = False,
    pr_lookup: PrLookup | None = None,
    guard: Callable[[str | Path], dict[str, Any]] | None = None,
    batch_size: int = 5,
    protected: Sequence[str] = (),
    git: GitRunner = run_git,
    cold_verifier: Callable[[], dict[str, Any]] | None = None,
    journal: ExecutionJournal | None = None,
) -> dict[str, Any]:
    report: dict[str, Any] = {
        "applied": False,
        "dry_run": not apply,
        "aborted": None,
        "events": [],
        "deleted": [],
        "bundle": plan.get("bundle"),
        "manifest": plan.get("manifest"),
        "orphan_bundle": None,
    }
    events = report["events"]
    if not plan.get("ok"):
        report["aborted"] = "plan has errors: " + "; ".join(plan.get("errors", []))
        return report
    cold = plan.get("cold_storage")
    if not isinstance(cold, dict) or cold.get("ok") is not True:
        reason = cold.get("reason") if isinstance(cold, dict) else None
        report["aborted"] = reason or f"{COLD_STORAGE_CODE}: the plan carries no verification"
        return report
    if not apply:
        report["would"] = [step["step"] for step in plan["steps"]]
        return report

    state = {"bundle_created": False, "manifest_written": False}

    def abort(reason: str) -> dict[str, Any]:
        report["aborted"] = reason
        if state["bundle_created"] and not state["manifest_written"]:
            report["orphan_bundle"] = plan.get("bundle")
        return report

    scope = plan["scope"]
    remote = plan["remote"]
    items = plan["items"]
    if not _valid_remote(remote):
        return abort("invalid remote name")
    if not _approval_covers(plan.get("approval"), items):
        return abort("an approved plan is required: every item needs its approved identity")
    if journal is None:
        return abort("an execution log is required")
    if journal.should_stop():
        return abort("the execution log holds a failure or an open attempt")
    if cold_verifier is not None:
        cold = cold_verifier()
        events.append({"event": "cold-storage", "ok": cold["ok"]})
        if not cold["ok"]:
            return abort(cold["reason"])
    if not _inside(Path(str(cold["root"])), Path(plan["bundle"])) or not _inside(
        Path(str(cold["root"])), Path(plan["manifest"])
    ):
        return abort(f"{COLD_STORAGE_CODE}: the bundle path is outside the cold storage root")
    report["cold_storage"] = cold
    guard_summary: dict[str, Any] | None = None
    if scope == "local":
        verdict = (guard or live_session_guard)(repo)
        events.append({"event": "guard", "blocked": verdict["blocked"]})
        if verdict["blocked"]:
            return abort("live session guard: " + "; ".join(verdict["reasons"]))
        guard_summary = {"process_scan": verdict.get("process_scan"), "confirmation": verdict.get("confirmation")}
    elif pr_lookup is None:
        return abort("remote deletion needs a PR lookup")
    if scope == "remote":
        fetched = git(repo, "fetch", remote)
        events.append({"event": "fetch", "ok": fetched.returncode == 0})
        if fetched.returncode != 0:
            return abort("fetch failed")
        for item in items:
            if _resolve(git, repo, item["ref"]) != item["oid"]:
                return abort(f"{item['branch']}: remote-tracking OID changed after fetch")
    if any(item.get("rule") == OWNER_ORDER_RULE for item in items) and is_shallow(repo, git) is not False:
        return abort(SHALLOW_CODE)
    bundle = Path(plan["bundle"])
    if bundle.exists():
        return abort("bundle file already exists")
    bundle.parent.mkdir(parents=True, exist_ok=True)
    refs = [item["ref"] for item in items]
    created = git(repo, "bundle", "create", str(bundle), *refs)
    events.append({"event": "bundle", "ok": created.returncode == 0})
    state["bundle_created"] = bundle.is_file()
    if created.returncode != 0 or not bundle.is_file():
        return abort("bundle creation failed")
    verified = git(repo, "bundle", "verify", str(bundle))
    events.append({"event": "verify", "ok": verified.returncode == 0})
    if verified.returncode != 0:
        return abort("bundle verification failed")
    listed = git(repo, "bundle", "list-heads", str(bundle))
    heads = _read_heads(listed.stdout)
    complete = listed.returncode == 0 and all((item["oid"], item["ref"]) in heads for item in items)
    events.append({"event": "list-heads", "ok": complete})
    if not complete:
        return abort("bundle heads do not match the approved list")
    restored = bundle_restore_test(bundle, items, Path(str(cold["root"])), git)
    events.append({"event": "restore-test", "ok": restored is None})
    if restored is not None:
        return abort(f"bundle restore test failed: {restored}")
    size = bundle.stat().st_size
    digest = _sha256(bundle)
    manifest = {
        "created": datetime.now(UTC).isoformat(),
        "scope": scope,
        "cold_storage": cold,
        "bundle": {"path": str(bundle), "bytes": size, "sha256": digest},
        "live_session_guard": guard_summary,
        "approval": {
            "plan_sha256": plan["approval"]["plan_sha256"],
            "items": [{"id": item["plan_item_id"], "ref": item["ref"], "oid": item["oid"]} for item in items],
        },
        "entries": [
            {
                "ref": item["ref"],
                "sha": item["oid"],
                "head_ref_oid": item["head_ref_oid"],
                "rule": item["rule"],
                "owner_order": item.get("owner_order") is True,
                "no_pr_lookup": item.get("no_pr_lookup") is True,
                "evidence": item.get("evidence"),
                "plan_item_id": item["plan_item_id"],
                "bundle_bytes": size,
                "bundle_sha256": digest,
            }
            for item in items
        ],
    }
    manifest_path = Path(plan["manifest"])
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    written = json.loads(manifest_path.read_text(encoding="utf-8"))
    events.append({"event": "manifest", "ok": written == manifest})
    if written != manifest:
        return abort("manifest could not be verified")
    state["manifest_written"] = True
    report["applied"] = True
    if scope == "local":
        for item in items:
            label = item["branch"]
            if journal.should_stop():
                return abort(f"{label}: the execution log stopped the batch")
            if pr_lookup is not None:
                waived = item.get("rule") == OWNER_ORDER_RULE and item.get("no_pr_lookup") is True
                blocker = _pr_blocker(repo, item, pr_lookup, waived)
                if blocker:
                    try:
                        journal.result(item["plan_item_id"], item["ref"], "refused", blocker, str(bundle), None)
                    except (OSError, ValueError) as exc:
                        return abort(f"{label}: {blocker} (the refusal could not be logged: {type(exc).__name__})")
                    return abort(f"{label}: {blocker}")
            try:
                attempt_id = journal.attempt(item["plan_item_id"], item["ref"], str(bundle))
            except (OSError, ValueError) as exc:
                return abort(f"{label}: the attempt could not be logged ({type(exc).__name__})")
            outcome = delete_local_branch(repo, item["ref"], item["oid"], git=git, protected=protected)
            events.append({"event": "delete", "ref": item["ref"], "ok": outcome["ok"]})
            if outcome["ok"]:
                report["deleted"].append(item["ref"])
            try:
                journal.result(
                    item["plan_item_id"],
                    item["ref"],
                    "ok" if outcome["ok"] else "failed",
                    outcome["reason"],
                    str(bundle),
                    attempt_id,
                )
            except (OSError, ValueError) as exc:
                return abort(f"{label}: the result could not be logged ({type(exc).__name__})")
            if not outcome["ok"]:
                return abort(f"{label}: {outcome['reason']}")
        return report
    if pr_lookup is None:
        return abort("remote deletion needs a PR lookup")
    summary = delete_remote_branches(
        repo,
        remote,
        items,
        pr_lookup=pr_lookup,
        batch_size=batch_size,
        protected=protected,
        git=git,
        journal=journal,
        backup=str(bundle),
    )
    for outcome in summary["results"]:
        events.append({"event": "delete", "ref": outcome["ref"], "ok": outcome["ok"]})
    report["deleted"] = summary["deleted"]
    report["final_check"] = summary["final_check"]
    if summary["halted"]:
        return abort(summary["halted"])
    if not summary["final_check"]["ok"]:
        return abort("final ls-remote does not match the approved list")
    return report


def _is_reparse(path: Path) -> bool:
    try:
        info = os.lstat(path)
    except OSError:
        return True
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & REPARSE_ATTRIBUTE)


def load_secret_patterns(path: str | Path | None = None) -> tuple[str, ...]:
    source = Path(path) if path is not None else DENYCORE_PATH
    try:
        data = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"secret name list unavailable ({type(exc).__name__})") from exc
    names = data.get("secret_names") if isinstance(data, dict) else None
    if not isinstance(names, list) or not names or not all(isinstance(item, str) and item.strip() for item in names):
        raise ValueError("secret name list unavailable (no valid secret_names)")
    known = {name.casefold() for name in names}
    return (*names, *(name for name in SECRET_NAME_FLOOR if name.casefold() not in known))


def effective_secret_patterns(path: str | Path | None = None) -> tuple[tuple[str, ...], str]:
    try:
        return load_secret_patterns(path), f"{DENYCORE_PATH.name}+embedded-floor"
    except ValueError:
        return SECRET_NAME_FLOOR, "embedded-floor"


def is_secret_shaped(name: str, patterns: Sequence[str] | None = None, relative: str | None = None) -> bool:
    active = effective_secret_patterns()[0] if patterns is None else patterns
    lowered = name.lower()
    path = (relative or name).replace("\\", "/").lower()
    for pattern in active:
        needle = pattern.replace("\\", "/").lower()
        if "/" in needle:
            if fnmatch.fnmatchcase(path, needle) or fnmatch.fnmatchcase(path, "*/" + needle):
                return True
        elif fnmatch.fnmatchcase(lowered, needle):
            return True
    return False


def _tree_size(root: Path) -> int:
    total = 0
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        for entry in entries:
            path = Path(entry.path)
            if _is_reparse(path):
                continue
            try:
                if entry.is_dir(follow_symlinks=False):
                    stack.append(path)
                else:
                    total += entry.stat(follow_symlinks=False).st_size
            except OSError:
                continue
    return total


def scan_tree(root: Path, patterns: Sequence[str] | None = None) -> dict[str, Any]:
    active = effective_secret_patterns()[0] if patterns is None else tuple(patterns)
    members: list[tuple[str, Path]] = []
    secrets: list[str] = []
    skipped: list[str] = []
    total = 0
    node_modules_bytes = 0
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            entries = sorted(os.scandir(current), key=lambda item: item.name)
        except OSError:
            continue
        for entry in entries:
            path = Path(entry.path)
            relative = path.relative_to(root).as_posix()
            if _is_reparse(path):
                skipped.append(relative)
                continue
            try:
                is_dir = entry.is_dir(follow_symlinks=False)
            except OSError:
                continue
            if is_dir and entry.name == NODE_MODULES:
                size = _tree_size(path)
                node_modules_bytes += size
                total += size
            elif is_dir and is_secret_shaped(entry.name, active, relative):
                secrets.append(relative + "/")
                total += _tree_size(path)
            elif is_dir:
                stack.append(path)
            else:
                try:
                    total += entry.stat(follow_symlinks=False).st_size
                except OSError:
                    continue
                if is_secret_shaped(entry.name, active, relative):
                    secrets.append(relative)
                else:
                    members.append((relative, path))
    return {
        "members": sorted(members),
        "secret_shaped": sorted(secrets),
        "skipped_links": sorted(skipped),
        "bytes_total": total,
        "bytes_node_modules": node_modules_bytes,
    }


def _inspect_git_pointer(directory: Path) -> tuple[str, str | None]:
    pointer = directory / ".git"
    if pointer.is_dir() and not _is_reparse(pointer):
        return ("standalone-repo", None) if (pointer / "HEAD").is_file() else ("orphan", None)
    if pointer.is_file():
        try:
            text = pointer.read_text(encoding="utf-8", errors="replace")[:4096]
        except OSError:
            return "orphan", None
        match = re.match(r"gitdir:\s*(.+)", text.strip())
        if not match:
            return "orphan", None
        raw = match.group(1).strip()
        target = Path(raw) if os.path.isabs(raw) else directory / raw
        if target.is_dir() and (target / "HEAD").is_file():
            return "valid-gitdir", raw
        return "orphan", raw
    return "orphan", None


def find_orphan_worktrees(
    repo: str | Path, worktree_roots: Sequence[str | Path] = (), *, git: GitRunner = run_git
) -> list[dict[str, Any]]:
    entries = linked_worktrees(repo, git)
    if entries is None:
        return []
    registered = {os.path.normcase(os.path.realpath(entry["worktree"])) for entry in entries if "worktree" in entry}
    roots = [Path(repo) / ".claude" / "worktrees", *(Path(root) for root in worktree_roots)]
    found: list[dict[str, Any]] = []
    for root in roots:
        if not root.is_dir() or _is_reparse(root):
            continue
        for child in sorted(root.iterdir(), key=lambda item: item.name):
            if child.name.startswith(".") or not child.is_dir():
                continue
            record: dict[str, Any] = {
                "path": str(child),
                "name": child.name,
                "kind": "orphan",
                "orphan": False,
                "gitdir_target": None,
                "gitdir_dangling": False,
                "bytes_total": 0,
                "bytes_node_modules": 0,
                "files_outside_node_modules": 0,
                "secret_shaped": [],
                "secret_shaped_count": 0,
                "skipped_links": [],
                "removal": None,
            }
            if _is_reparse(child):
                record["kind"] = "reparse-point"
            elif os.path.normcase(os.path.realpath(child)) in registered:
                record["kind"] = "linked"
            else:
                kind, target = _inspect_git_pointer(child)
                record["kind"] = kind
                record["gitdir_target"] = target
                if kind == "orphan":
                    scanned = scan_tree(child)
                    record.update(
                        orphan=True,
                        gitdir_dangling=target is not None,
                        bytes_total=scanned["bytes_total"],
                        bytes_node_modules=scanned["bytes_node_modules"],
                        files_outside_node_modules=len(scanned["members"]),
                        secret_shaped=scanned["secret_shaped"],
                        secret_shaped_count=len(scanned["secret_shaped"]),
                        skipped_links=scanned["skipped_links"],
                        removal="remove-as-directory-with-helper-after-zip-and-r-rule",
                    )
            found.append(record)
    return found


def archive_orphan_worktree(
    orphan: dict[str, Any],
    dest_dir: str | Path,
    *,
    apply: bool = False,
    repo: str | Path | None = None,
    cold_storage_root: str | Path | None = None,
    sync_roots: Sequence[str | Path] = (),
    probes: Probes | None = None,
) -> dict[str, Any]:
    if orphan.get("kind") != "orphan" or not orphan.get("orphan"):
        raise ValueError("only a worktree classified as an orphan can be archived")
    source = _absolute(orphan["path"])
    destination = _absolute(dest_dir)
    cold_root = (
        None if cold_storage_root is None or not str(cold_storage_root).strip() else _absolute(cold_storage_root)
    )
    if _inside(source, destination):
        raise ValueError("the archive destination is inside the orphan directory")
    archive = destination / f"{source.name}.zip"
    manifest = destination / f"{source.name}.zip.manifest.json"
    cold = verify_cold_storage(cold_root, sync_roots=sync_roots, repo=repo, probes=probes)
    refusal = cold["reason"]
    if cold["ok"] and (cold_root is None or not _inside(cold_root, destination)):
        refusal = f"{COLD_STORAGE_CODE}: the archive destination is outside the cold storage root"
    patterns, patterns_source = effective_secret_patterns()
    plan: dict[str, Any] = {
        "applied": False,
        "refused": refusal,
        "cold_storage": cold,
        "archive": str(archive),
        "manifest": str(manifest),
        "files": [],
        "excluded_secret_shaped": [],
        "excluded_secret_count": 0,
        "secret_patterns_source": patterns_source,
        "excluded_node_modules_bytes": 0,
        "skipped_links": [],
        "verified": False,
    }
    if refusal:
        return plan
    scanned = scan_tree(source, patterns)
    members = scanned["members"]
    plan.update(
        files=[relative for relative, _ in members],
        excluded_secret_shaped=scanned["secret_shaped"],
        excluded_secret_count=len(scanned["secret_shaped"]),
        excluded_node_modules_bytes=scanned["bytes_node_modules"],
        skipped_links=scanned["skipped_links"],
    )
    if not apply:
        return plan
    if archive.exists():
        raise FileExistsError(str(archive))
    destination.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as bundle:
        for relative, path in members:
            bundle.write(path, relative)
    with zipfile.ZipFile(archive) as check:
        names = check.namelist()
        verified = (
            check.testzip() is None
            and sorted(names) == sorted(plan["files"])
            and not any(
                is_secret_shaped(Path(name).name, patterns, name)
                or any(is_secret_shaped(part, patterns) for part in name.split("/"))
                for name in names
            )
        )
    digest = _sha256(archive)
    record = {**plan, "applied": True, "verified": verified, "bytes": archive.stat().st_size, "sha256": digest}
    manifest.write_text(json.dumps(record, indent=2), encoding="utf-8")
    return record


def default_process_scanner() -> tuple[str, list[dict[str, Any]]]:
    proc_root = Path("/proc")
    if proc_root.is_dir() and (proc_root / "self").exists():
        found = []
        for entry in proc_root.iterdir():
            if not entry.name.isdigit():
                continue
            try:
                cwd = os.readlink(entry / "cwd")
                name = (entry / "comm").read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                continue
            found.append({"pid": int(entry.name), "name": name, "cwd": cwd, "cmdline": None})
        return "ok", found
    shell = shutil.which("pwsh") or shutil.which("powershell")
    if os.name != "nt" or not shell:
        return "unavailable", []
    script = "Get-CimInstance Win32_Process | Select-Object ProcessId,Name,CommandLine | ConvertTo-Json -Compress"
    try:
        proc = subprocess.run(
            [shell, "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdin=subprocess.DEVNULL,
            timeout=60,
            check=False,
        )
        data = json.loads(proc.stdout or "[]")
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
        return "unavailable", []
    if isinstance(data, dict):
        data = [data]
    return "partial", [
        {"pid": item.get("ProcessId"), "name": item.get("Name"), "cwd": None, "cmdline": item.get("CommandLine")}
        for item in data
        if isinstance(item, dict)
    ]


def _normalized(path: str) -> str:
    return os.path.normcase(os.path.normpath(path))


def _git_dir(repo: str | Path, git: GitRunner) -> Path | None:
    value = _ok(git(repo, "rev-parse", "--absolute-git-dir"))
    return Path(value) if value else None


def _recent_git_activity(git_dir: Path, now: float, window: float) -> list[str]:
    names = ["index", "HEAD", "ORIG_HEAD", "logs/HEAD", "index.lock", "HEAD.lock"]
    candidates = [git_dir / name for name in names]
    worktrees = git_dir / "worktrees"
    if worktrees.is_dir():
        for child in worktrees.iterdir():
            candidates.extend([child / "index", child / "HEAD"])
    refs = git_dir / "refs" / "heads"
    if refs.is_dir():
        for current, _, files in os.walk(refs):
            candidates.extend(Path(current) / name for name in files)
    recent = []
    for path in candidates:
        try:
            age = now - path.stat().st_mtime
        except OSError:
            continue
        if path.name.endswith(".lock") or age <= window:
            recent.append(str(path))
    return sorted(recent)


def live_session_guard(
    repo: str | Path,
    *,
    process_scanner: Callable[[], tuple[str, list[dict[str, Any]]]] | None = None,
    now: float | None = None,
    window_seconds: float = 900,
    confirmation: Mapping[str, Any] | None = None,
    ignore_pids: Iterable[int] = (),
    git: GitRunner = run_git,
) -> dict[str, Any]:
    reasons: list[str] = []
    confirmed_by = str(confirmation.get("by") or "").strip() if confirmation else ""
    confirmed = bool(confirmation) and bool(confirmed_by)
    if confirmation and not confirmed:
        reasons.append("the closed-sessions confirmation carries no name")
    roots = {_normalized(str(Path(repo).resolve()))}
    for entry in linked_worktrees(repo, git) or []:
        if entry.get("worktree"):
            roots.add(_normalized(str(Path(entry["worktree"]).resolve())))
    status, processes = (process_scanner or default_process_scanner)()
    skip = {os.getpid(), *ignore_pids}
    matches = []
    for proc in processes:
        if proc.get("pid") in skip:
            continue
        cwd = _normalized(proc["cwd"]) if proc.get("cwd") else None
        cmdline = _normalized(proc["cmdline"]) if proc.get("cmdline") else ""
        for root in roots:
            if (cwd and (cwd == root or cwd.startswith(root + os.sep))) or (cmdline and root in cmdline):
                matches.append({"pid": proc.get("pid"), "name": proc.get("name")})
                break
    if matches:
        reasons.append(f"{len(matches)} process(es) with a working directory or command line in the repository")
    if status != "ok" and not confirmed:
        reasons.append(f"process scan is {status}: the user must confirm that no session uses the repository")
    git_dir = _git_dir(repo, git)
    current = time.time() if now is None else now
    recent = _recent_git_activity(git_dir, current, window_seconds) if git_dir else []
    if recent:
        reasons.append(f"{len(recent)} repository file(s) written within {int(window_seconds)} seconds or locked")
    blocked = bool(reasons)
    recorded = None
    if status != "ok" and confirmed and confirmation:
        recorded = {
            "by": confirmed_by,
            "utc": str(confirmation.get("utc") or datetime.now(UTC).isoformat()),
            "repo": str(confirmation.get("repo") or Path(repo).resolve()),
            "process_scan": status,
        }
    return {
        "blocked": blocked,
        "reasons": reasons,
        "process_scan": "confirmed-closed" if recorded else status,
        "confirmation": recorded,
        "processes": matches,
        "recent_writes": recent,
        "denied_operations": ["branch deletion", "switch", "pull", "gc"] if blocked else [],
    }


def report_unpublished(repo: str | Path, git: GitRunner = run_git) -> dict[str, Any]:
    stashes = []
    listed = git(repo, "stash", "list", "--format=%gd%x09%H%x09%gs")
    for line in listed.stdout.splitlines() if listed.returncode == 0 else []:
        selector, _, rest = line.partition("\t")
        oid, _, subject = rest.partition("\t")
        stashes.append({"selector": selector, "oid": oid, "subject": subject})
    commits = []
    log = git(repo, "log", "--branches", "--not", "--remotes", "--format=%H%x09%s")
    for line in log.stdout.splitlines() if log.returncode == 0 else []:
        oid, _, subject = line.partition("\t")
        commits.append({"oid": oid, "subject": subject})
    per_branch = {}
    heads = git(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads")
    for name in heads.stdout.split() if heads.returncode == 0 else []:
        count = _ok(git(repo, "rev-list", "--count", f"refs/heads/{name}", "--not", "--remotes"))
        if count and count != "0":
            per_branch[name] = int(count)
    return {"stashes": stashes, "unpublished_commits": commits, "unpublished_by_branch": per_branch}


def _local_branch_names(repo: str | Path, remote: str | None) -> list[str]:
    prefix = f"refs/remotes/{remote}/" if remote else "refs/heads/"
    proc = run_git(repo, "for-each-ref", "--format=%(refname)", prefix)
    names = [line[len(prefix) :] for line in proc.stdout.splitlines() if line.startswith(prefix)]
    return sorted(name for name in names if name != "HEAD")


def _confirmation(args: argparse.Namespace, repo_path: str) -> tuple[dict[str, str] | None, str | None]:
    confirmed = getattr(args, "confirmed_closed", None)
    if confirmed is None:
        return None, None
    by = str(getattr(args, "confirmed_by", None) or "").strip()
    if not by:
        return None, "--confirmed-closed needs --confirmed-by naming who confirmed"
    if os.path.normcase(str(_absolute(confirmed))) != os.path.normcase(repo_path):
        return None, "--confirmed-closed must name the repository given in --repo"
    return {"by": by, "utc": datetime.now(UTC).isoformat(), "repo": repo_path}, None


def _emit(payload: Any) -> None:
    sys.stdout.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only predicates and guarded deletions for the projects scope.")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("classify", "delete"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--repo", required=True)
        cmd.add_argument("--base", required=True)
        cmd.add_argument("--remote")
        cmd.add_argument("--protected", action="append", default=[])
        cmd.add_argument("--scratch-clone-root")
        cmd.add_argument("--sync-root", action="append", default=[])
    sub.choices["classify"].add_argument("--branch", action="append", default=[])
    delete = sub.choices["delete"]
    delete.add_argument("--backup-dir", required=True)
    delete.add_argument("--cold-storage-root", required=True)
    delete.add_argument("--plan", required=True)
    delete.add_argument("--expected-plan-sha256", required=True)
    delete.add_argument("--execution-log", required=True)
    delete.add_argument("--lot", default=DEFAULT_LOT)
    delete.add_argument("--apply", action="store_true")
    delete.add_argument("--batch-size", type=int, default=5)
    guard_cmd = sub.add_parser("guard")
    guard_cmd.add_argument("--repo", required=True)
    for cmd in (delete, guard_cmd):
        cmd.add_argument("--confirmed-closed", metavar="REPO")
        cmd.add_argument("--confirmed-by")
        cmd.add_argument("--window-seconds", type=float, default=900)
        cmd.add_argument("--ignore-pid", type=int, action="append", default=[])
    orphans = sub.add_parser("orphans")
    orphans.add_argument("--repo", required=True)
    orphans.add_argument("--root", action="append", default=[])
    sub.add_parser("unpublished").add_argument("--repo", required=True)
    archive = sub.add_parser("archive")
    archive.add_argument("--repo", required=True)
    archive.add_argument("--root", action="append", default=[])
    archive.add_argument("--name", required=True)
    archive.add_argument("--dest", required=True)
    archive.add_argument("--cold-storage-root", required=True)
    archive.add_argument("--sync-root", action="append", default=[])
    archive.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)

    remote_name = getattr(args, "remote", None)
    if remote_name is not None and not _valid_remote(remote_name):
        sys.stderr.write("invalid remote name\n")
        return 2
    if args.command in ("classify", "delete"):
        try:
            configured = load_protected_branches()
        except ValueError as exc:
            sys.stderr.write(f"{exc}\n")
            return 2
        args.protected = list(dict.fromkeys([*configured, *args.protected]))
        scratch = ScratchPolicy(
            root=Path(args.scratch_clone_root) if args.scratch_clone_root else None,
            sync_roots=tuple(args.sync_root),
        )
        repo_path = str(_absolute(args.repo))
        _scratch_base, scratch_refusal = resolve_scratch_root(repo_path, scratch)
        if scratch_refusal:
            sys.stderr.write(f"scratch clone location refused: {scratch_refusal}\n")
            return 2
        if args.command == "classify":
            names = args.branch or _local_branch_names(repo_path, args.remote)
            _emit(
                [
                    classify_branch(
                        repo_path,
                        name,
                        args.base,
                        gh_pr_lookup,
                        remote=args.remote,
                        protected=args.protected,
                        scratch=scratch,
                    )
                    for name in names
                ]
            )
            return 0
        confirmation, confirmation_error = _confirmation(args, repo_path)
        if confirmation_error:
            sys.stderr.write(f"{confirmation_error}\n")
            return 2
        try:
            journal = ExecutionJournal(args.execution_log, args.lot)
        except (OSError, ValueError) as exc:
            sys.stderr.write(f"execution log refused: {exc}\n")
            return 2
        if _inside(Path(repo_path), journal.path):
            sys.stderr.write("execution log refused: it is inside the repository\n")
            return 2

        def local_guard(repo: str | Path) -> dict[str, Any]:
            return live_session_guard(
                repo,
                confirmation=confirmation,
                window_seconds=args.window_seconds,
                ignore_pids=args.ignore_pid,
            )

        result = run_approved_deletion(
            repo_path,
            plan_path=args.plan,
            expected_sha256=args.expected_plan_sha256,
            backup_dir=args.backup_dir,
            base=args.base,
            scope="remote" if args.remote else "local",
            remote=args.remote or "origin",
            pr_lookup=gh_pr_lookup,
            journal=journal,
            apply=args.apply,
            protected=args.protected,
            cold_storage_root=args.cold_storage_root,
            sync_roots=args.sync_root,
            scratch=scratch,
            guard=None if args.remote else local_guard,
            batch_size=args.batch_size,
            cold_verifier=lambda: verify_cold_storage(
                args.cold_storage_root, sync_roots=args.sync_root, repo=repo_path
            ),
        )
        _emit(result)
        return 0 if result["plan"]["ok"] and not result["report"]["aborted"] else 2
    if args.command == "guard":
        confirmation, confirmation_error = _confirmation(args, str(_absolute(args.repo)))
        if confirmation_error:
            sys.stderr.write(f"{confirmation_error}\n")
            return 2
        verdict = live_session_guard(
            args.repo,
            confirmation=confirmation,
            window_seconds=args.window_seconds,
            ignore_pids=args.ignore_pid,
        )
        _emit(verdict)
        return 2 if verdict["blocked"] else 0
    if args.command == "unpublished":
        _emit(report_unpublished(args.repo))
        return 0
    try:
        if args.command == "orphans":
            _emit(find_orphan_worktrees(args.repo, args.root))
            return 0
        found = [item for item in find_orphan_worktrees(args.repo, args.root) if item["name"] == args.name]
        if len(found) != 1:
            sys.stderr.write("exactly one orphan worktree must match --name\n")
            return 2
        record = archive_orphan_worktree(
            found[0],
            args.dest,
            apply=args.apply,
            repo=args.repo,
            cold_storage_root=args.cold_storage_root,
            sync_roots=args.sync_root,
        )
    except ValueError as exc:
        sys.stderr.write(f"{exc}\n")
        return 2
    _emit(record)
    return 2 if record["refused"] or (record["applied"] and not record["verified"]) else 0


if __name__ == "__main__":
    raise SystemExit(main())
