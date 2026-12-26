from __future__ import annotations

import argparse
import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
CREATE_NO_WINDOW = 0x08000000
DEFAULT_WORKERS = 4
MIN_WORKERS = 3
DEFAULT_TIMEOUT = 180
DEFAULT_GLOBAL_TIMEOUT = 1800
MSI_RETRY_DELAYS = (15, 30)

WINGET_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,127}$")
WINGET_SOURCE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
CHOCO_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
SEMVER_RE = re.compile(r"v?(\d+\.\d+(?:\.\d+)?(?:[-+][A-Za-z0-9._-]+)?)")

MSI_BUSY_PATTERNS = (
    "1618",
    "another installation is already in progress",
    "error_install_already_running",
)
WINGET_ADMIN_REFUSAL_PATTERNS = (
    "-1978335135",
    "not permitted from an administrator context",
    "cannot be run from an administrator context",
)
WINGET_ELEVATION_PATTERNS = (
    "requires administrator",
    "run as administrator",
    "access is denied",
    "error 740",
    "elevation is required",
)
WINGET_IN_USE_PATTERNS = (
    "restart the application to complete the upgrade",
    "-1978335191",
    "currently running",
    "sharing violation",
    "being used by another process",
    "lock violation",
)
WINGET_FORCE_PORTABLE_PATTERNS = (
    "unable to remove portable package as it has been modified",
    "-1978335145",
)
WINGET_NO_UPGRADE_PATTERNS = (
    "no available upgrade found",
    "no newer package versions are available",
    "-1978335189",
)
CHOCO_KB_ERROR_PATTERNS = ("kb2919442", "kb2919355")

PARTIAL_STATUSES = frozenset(
    {
        "requires-elevation",
        "blocked-in-use",
        "msi-busy",
        "partial",
        "timeout",
        "parse-error",
        "parse-warning",
        "failed",
        "failed-lock",
        "not-covered",
    }
)

DEFAULT_PROVIDERS = (
    "winget",
    "choco",
    "git-skills",
    "agent-clis",
    "claude-plugins",
    "cli-managers",
    "npm-global",
    "ide-extensions",
    "local-targets",
    "github-releases",
    "agy-plugins",
    "pip-outdated",
    "nvm",
)
ALL_PROVIDERS = (*DEFAULT_PROVIDERS, "wsl")

HOST_PROCESS_TARGETS: dict[str, dict[str, tuple[str, ...]]] = {
    "agy": {"agent_clis": ("agy",), "winget_ids": ()},
    "antigravity": {"agent_clis": (), "winget_ids": ("google.antigravity",)},
    "claude": {"agent_clis": ("claude",), "winget_ids": ("anthropic.claude",)},
    "codex": {"npm_pkgs": ("@openai/codex",), "winget_ids": ("openai.chatgpt",)},
    "cursor": {"ides": (), "winget_ids": ("anysphere.cursor",)},
    "cursor-agent": {"agent_clis": ("cursor-agent",), "winget_ids": ()},
    "orca": {"winget_ids": ("stably.orca", "orca")},
    "code": {"ides": (), "winget_ids": ("microsoft.visualstudiocode",)},
}


@dataclass
class CommandResult:
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False
    elapsed: float = 0.0

    @property
    def combined(self) -> str:
        return f"{self.stdout}\n{self.stderr}".strip()


@dataclass
class UpdateItem:
    provider: str
    name: str
    status: str
    current: str = ""
    available: str = ""
    detail: str = ""
    scope: str = ""
    log_file: str = ""
    elapsed: float = 0.0
    suggested_command: str = ""


@dataclass
class PostHookResult:
    name: str
    trigger: str
    status: str
    returncode: int = 0
    detail: str = ""
    log_file: str = ""
    elapsed: float = 0.0


def utc_now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def expand_path_str(raw: str) -> str:
    return os.path.expanduser(os.path.expandvars(raw))


def sanitize_filename(text: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", text).strip("_")
    return cleaned[:96] or "item"


def run_hidden(
    args: list[str],
    *,
    cwd: str | Path | None = None,
    timeout: int = DEFAULT_TIMEOUT,
    env: dict[str, str] | None = None,
    input_text: str | None = None,
) -> CommandResult:
    started = time.monotonic()
    kwargs: dict[str, Any] = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": timeout,
        "cwd": str(cwd) if cwd is not None else None,
        "env": env,
    }
    if input_text is None:
        kwargs["stdin"] = subprocess.DEVNULL
    else:
        kwargs["input"] = input_text
    if os.name == "nt":
        kwargs["creationflags"] = CREATE_NO_WINDOW
    try:
        completed = subprocess.run(args, **kwargs)
        return CommandResult(
            returncode=completed.returncode,
            stdout=completed.stdout or "",
            stderr=completed.stderr or "",
            timed_out=False,
            elapsed=round(time.monotonic() - started, 2),
        )
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        err = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        return CommandResult(
            returncode=-1,
            stdout=out,
            stderr=f"{err}\nTimed out after {timeout}s".strip(),
            timed_out=True,
            elapsed=round(time.monotonic() - started, 2),
        )
    except OSError as exc:
        return CommandResult(
            returncode=-1,
            stdout="",
            stderr=str(exc),
            timed_out=False,
            elapsed=round(time.monotonic() - started, 2),
        )


def is_elevated() -> bool:
    if os.name == "nt":
        try:
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            return False
    geteuid = getattr(os, "geteuid", None)
    return bool(geteuid and geteuid() == 0)


def _win32_process_table() -> dict[int, tuple[int, str]]:
    if os.name != "nt":
        return {}
    from ctypes import wintypes

    class ProcessEntry32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    kernel32 = ctypes.windll.kernel32
    snapshot = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
    if snapshot in (-1, 0):
        return {}
    table: dict[int, tuple[int, str]] = {}
    try:
        entry = ProcessEntry32W()
        entry.dwSize = ctypes.sizeof(ProcessEntry32W)
        ok = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while ok:
            stem = Path(entry.szExeFile).stem.lower()
            table[int(entry.th32ProcessID)] = (int(entry.th32ParentProcessID), stem)
            ok = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    return table


def get_ancestor_process_names(pid: int | None = None, table: dict[int, tuple[int, str]] | None = None) -> set[str]:
    proc_table = _win32_process_table() if table is None else table
    current = os.getpid() if pid is None else pid
    seen: set[int] = set()
    names: set[str] = set()
    for _ in range(32):
        if current in seen or current not in proc_table:
            break
        seen.add(current)
        ppid, stem = proc_table[current]
        names.add(stem)
        if ppid == 0 or ppid == current:
            break
        current = ppid
    return names


def list_running_process_names(table: dict[int, tuple[int, str]] | None = None) -> set[str]:
    proc_table = _win32_process_table() if table is None else table
    return {stem for _, stem in proc_table.values()}


def load_config(config_path: Path | None) -> dict[str, Any]:
    skill_root = Path(__file__).resolve().parent.parent
    candidates = [config_path] if config_path else [skill_root / "config" / "maintenance.json"]
    for candidate in candidates:
        if candidate and candidate.is_file():
            data = json.loads(candidate.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("Configuration root must be a JSON object")
            return data
    return {}


def resolve_log_dir(config: dict[str, Any], explicit_dir: Path | None = None) -> Path:
    if explicit_dir is not None:
        base = explicit_dir
    else:
        env_temp = os.environ.get("AGENT_TEMP")
        scratch = config.get("scratch_root")
        if env_temp:
            base = Path(expand_path_str(env_temp)) / "maintenance-updates"
        elif isinstance(scratch, str) and scratch.strip():
            base = Path(expand_path_str(scratch)) / "maintenance-updates"
        else:
            base = Path(tempfile.gettempdir()) / "maintenance-updates"
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S") + "_" + uuid.uuid4().hex[:6]
    run_dir = base / stamp
    run_dir.mkdir(parents=True, exist_ok=True)
    return run_dir


def write_item_log(log_dir: Path, provider: str, item_name: str, content: str) -> str:
    fname = f"{sanitize_filename(provider)}__{sanitize_filename(item_name)}.log"
    path = log_dir / fname
    path.write_text(content, encoding="utf-8", errors="replace")
    return str(path)


def _match_any(text: str, patterns: tuple[str, ...]) -> bool:
    lowered = text.lower()
    return any(pat in lowered for pat in patterns)


def _header_column_starts(header_line: str) -> dict[str, int] | None:
    aliases = {
        "name": ("name", "nome"),
        "id": ("id",),
        "version": ("version", "versao", "versão"),
        "available": ("available", "disponivel", "disponível"),
        "source": ("source", "origem"),
    }
    lowered = header_line.lower()
    starts: dict[str, int] = {}
    for canonical, words in aliases.items():
        found = -1
        for word in words:
            match = re.search(rf"(?<!\S){re.escape(word)}(?!\S)", lowered)
            if match:
                found = match.start()
                break
        if found < 0 and canonical in ("name", "id", "version", "available"):
            return None
        if found >= 0:
            starts[canonical] = found
    return starts


def parse_winget_upgrades(output: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    lines = [line.rstrip("\r") for line in output.splitlines()]
    sep_idx = -1
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if len(stripped) >= 10 and set(stripped) == {"-"}:
            sep_idx = idx
            break
    if sep_idx <= 0:
        return [], []
    header = lines[sep_idx - 1]
    starts = _header_column_starts(header)
    if not starts:
        return [], [{"name": "winget-header", "detail": f"Unrecognized header line: {header.strip()}"}]
    ordered = sorted(starts.items(), key=lambda pair: pair[1])
    parsed: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    for raw in lines[sep_idx + 1 :]:
        stripped = raw.strip()
        if not stripped:
            continue
        if re.match(r"^\d+\s+upgrades?\s+available", stripped, re.IGNORECASE):
            break
        if re.match(r"^\d+\s+package\(s\)\s+have\s+pins", stripped, re.IGNORECASE):
            break
        if stripped.lower().startswith("the following packages have"):
            break
        fields: dict[str, str] = {}
        for i, (col, start) in enumerate(ordered):
            end = ordered[i + 1][1] if i + 1 < len(ordered) else len(raw)
            fields[col] = raw[start:end].strip() if start < len(raw) else ""
        pkg_id = fields.get("id", "")
        if not pkg_id:
            continue
        if "\u2026" in pkg_id or not WINGET_ID_RE.fullmatch(pkg_id):
            warnings.append(
                {
                    "name": fields.get("name") or pkg_id,
                    "detail": f"Invalid or truncated winget package id: {pkg_id!r}",
                }
            )
            continue
        source = fields.get("source", "") or "winget"
        if not WINGET_SOURCE_RE.fullmatch(source):
            warnings.append({"name": pkg_id, "detail": f"Invalid winget source: {source!r}"})
            continue
        version = fields.get("version", "")
        available = fields.get("available", "")
        unknown_ver = (
            not version
            or version.lower() == "unknown"
            or version.startswith("<")
            or not available
            or available.lower() == "unknown"
        )
        parsed.append(
            {
                "name": fields.get("name", pkg_id),
                "id": pkg_id,
                "version": version,
                "available": available,
                "source": source,
                "unknown_version": unknown_ver,
            }
        )
    return parsed, warnings


def parse_winget_pins(output: str) -> set[str]:
    lines = [line.rstrip("\r") for line in output.splitlines()]
    sep_idx = -1
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if len(stripped) >= 10 and set(stripped) == {"-"}:
            sep_idx = idx
            break
    if sep_idx <= 0:
        return set()
    header = lines[sep_idx - 1]
    match = re.search(r"(?<!\S)id(?!\S)", header.lower())
    if not match:
        return set()
    id_start = match.start()
    pins: set[str] = set()
    for raw in lines[sep_idx + 1 :]:
        if len(raw) <= id_start:
            continue
        tokens = raw[id_start:].strip().split()
        if tokens and WINGET_ID_RE.fullmatch(tokens[0]):
            pins.add(tokens[0].lower())
    return pins


def infer_winget_scope(pkg_id: str, display_name: str = "") -> str:
    if os.name != "nt":
        return "unknown"
    try:
        import winreg
    except ImportError:
        return "unknown"
    needle_id = pkg_id.lower()
    needle_name = display_name.lower()
    hives = (
        ("user", winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
        ("machine", winreg.HKEY_LOCAL_MACHINE, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
        ("machine", winreg.HKEY_LOCAL_MACHINE, r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
    )
    for scope_name, hive, subkey in hives:
        try:
            with winreg.OpenKey(hive, subkey) as root_key:
                count = winreg.QueryInfoKey(root_key)[0]
                for idx in range(count):
                    try:
                        child_name = winreg.EnumKey(root_key, idx)
                        with winreg.OpenKey(root_key, child_name) as item_key:
                            try:
                                disp, _ = winreg.QueryValueEx(item_key, "DisplayName")
                            except OSError:
                                disp = ""
                            disp_low = str(disp).lower()
                            if needle_id in child_name.lower() or (needle_name and needle_name == disp_low):
                                return scope_name
                    except OSError:
                        continue
        except OSError:
            continue
    return "unknown"


def parse_choco_outdated(output: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    packages: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    for raw in output.splitlines():
        line = raw.strip()
        if not line:
            continue
        low = line.lower()
        if low.startswith("chocolatey ") or low.startswith("outdated packages") or low.startswith("output is "):
            continue
        if "|" not in line:
            continue
        parts = line.split("|")
        if len(parts) != 4:
            warnings.append({"name": line[:60], "detail": f"Malformed choco outdated line: {line!r}"})
            continue
        pkg_id, current, available, pinned_raw = (p.strip() for p in parts)
        if not CHOCO_ID_RE.fullmatch(pkg_id):
            warnings.append({"name": pkg_id or "choco-line", "detail": f"Invalid choco package id: {pkg_id!r}"})
            continue
        packages.append(
            {
                "id": pkg_id,
                "current": current,
                "available": available,
                "pinned": pinned_raw.lower() == "true",
            }
        )
    return packages, warnings


def parse_claude_plugins_json(output: str) -> tuple[list[dict[str, Any]] | None, str]:
    try:
        data = json.loads(output)
    except json.JSONDecodeError as exc:
        return None, f"Invalid JSON from claude plugin list: {exc}"
    if not isinstance(data, list):
        return None, "Expected JSON array from claude plugin list"
    validated: list[dict[str, Any]] = []
    for idx, entry in enumerate(data):
        if not isinstance(entry, dict):
            return None, f"Plugin entry #{idx} is not an object"
        pid = entry.get("id")
        enabled = entry.get("enabled")
        scope = entry.get("scope")
        if not isinstance(pid, str) or not pid.strip():
            return None, f"Plugin entry #{idx} missing string id"
        if not isinstance(enabled, bool):
            return None, f"Plugin entry {pid!r} missing boolean enabled"
        if not isinstance(scope, str):
            return None, f"Plugin entry {pid!r} missing string scope"
        validated.append(
            {
                "id": pid,
                "version": str(entry.get("version", "")),
                "enabled": enabled,
                "scope": scope,
            }
        )
    return validated, ""


def fetch_github_latest_tag(repo: str, timeout: int = 20) -> tuple[str | None, str]:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        return None, f"Invalid github_repo: {repo!r}"
    url = f"https://api.github.com/repos/{repo}/releases/latest"
    req = urllib.request.Request(
        url,
        headers={"Accept": "application/vnd.github+json", "User-Agent": "claude-skill-maintenance"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
        tag = payload.get("tag_name")
        if isinstance(tag, str) and tag.strip():
            return tag.strip(), ""
        return None, "Missing tag_name in GitHub response"
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
        return None, str(exc)


def extract_version_line(stdout: str, stderr: str) -> str:
    combined = stdout.strip() or stderr.strip()
    if not combined:
        return ""
    lines = [line.strip() for line in combined.splitlines() if line.strip()]
    for line in lines:
        if SEMVER_RE.search(line):
            return line
    return lines[0]


def _version_tuple(text: str) -> tuple[int, ...] | None:
    match = SEMVER_RE.search(text)
    if not match:
        return None
    core = match.group(1).split("-", 1)[0].split("+", 1)[0]
    try:
        return tuple(int(part) for part in core.split("."))
    except ValueError:
        return None


def is_newer_version(current: str, available: str) -> bool:
    cur_t = _version_tuple(current)
    avail_t = _version_tuple(available)
    if cur_t is not None and avail_t is not None:
        length = max(len(cur_t), len(avail_t))
        c_pad = cur_t + (0,) * (length - len(cur_t))
        a_pad = avail_t + (0,) * (length - len(avail_t))
        return a_pad > c_pad
    return current.lstrip("v") != available.lstrip("v")


def discover_git_skill_repos(config: dict[str, Any], runner: Any = run_hidden) -> list[Path]:
    home = Path.home()
    roots: list[Path] = [
        home / ".claude" / "skills",
        home / ".agents" / "skills",
        home / ".gemini" / "config" / "skills",
    ]
    workbench = os.environ.get("AGENT_WORKBENCH_ROOT")
    if workbench:
        roots.append(Path(expand_path_str(workbench)) / "skills-public")
    update_cfg = config.get("update_tools") or {}
    for extra in update_cfg.get("extra_skill_roots") or []:
        if isinstance(extra, str) and extra.strip():
            roots.append(Path(expand_path_str(extra)))

    candidate_dirs: list[Path] = []
    for root in roots:
        if not root.is_dir():
            continue
        try:
            for child in root.iterdir():
                resolved = Path(os.path.realpath(child))
                if resolved.is_dir():
                    candidate_dirs.append(resolved)
        except OSError:
            continue

    seen_roots: dict[str, Path] = {}
    for directory in candidate_dirs:
        res = runner(["git", "-C", str(directory), "rev-parse", "--show-toplevel"], timeout=15)
        if res.returncode != 0:
            continue
        top = res.stdout.strip()
        if not top:
            continue
        canonical = Path(os.path.realpath(top))
        key = str(canonical).lower() if os.name == "nt" else str(canonical)
        if key not in seen_roots:
            seen_roots[key] = canonical
    return sorted(seen_roots.values(), key=lambda p: p.name.lower())


def is_winget_id_self_host(pkg_id: str, ancestors: set[str], self_exclude: set[str]) -> bool:
    low_id = pkg_id.lower()
    if low_id in self_exclude:
        return True
    for proc in ancestors:
        mapping = HOST_PROCESS_TARGETS.get(proc)
        if not mapping:
            continue
        for blocked in mapping.get("winget_ids", ()):
            if low_id == blocked or (blocked == "orca" and "orca" in low_id):
                return True
    return False


def is_agent_cli_self_host(cli_name: str, ancestors: set[str], self_exclude: set[str]) -> bool:
    low = cli_name.lower()
    if low in self_exclude:
        return True
    for proc in ancestors:
        mapping = HOST_PROCESS_TARGETS.get(proc)
        if mapping and low in mapping.get("agent_clis", ()):
            return True
    return False


def _validate_delegation_parent(local_appdata: Path) -> Path:
    resolved = local_appdata.resolve()
    if local_appdata.is_symlink() or not resolved.is_dir():
        raise ValueError("Unsafe LOCALAPPDATA parent directory for delegation")
    base = resolved / "maintenance-updates"
    if base.is_symlink():
        raise ValueError("Unsafe maintenance-updates symlink under LOCALAPPDATA")
    base.mkdir(parents=True, exist_ok=True)
    return base


def _run_winget_single_with_retry(
    winget_exe: str,
    pkg: dict[str, Any],
    timeout: int,
    *,
    force: bool = False,
    runner: Any = run_hidden,
    sleeper: Any = time.sleep,
) -> tuple[CommandResult, bool]:
    args = [
        winget_exe,
        "upgrade",
        "--id",
        pkg["id"],
        "--source",
        pkg["source"],
        "--exact",
        "--silent",
        "--disable-interactivity",
        "--accept-source-agreements",
        "--accept-package-agreements",
    ]
    if force:
        args.append("--force")
    last_res = CommandResult(returncode=-1, stdout="", stderr="")
    for attempt in range(len(MSI_RETRY_DELAYS) + 1):
        last_res = runner(args, timeout=timeout)
        if last_res.returncode == 0 or last_res.timed_out:
            return last_res, False
        if _match_any(last_res.combined, MSI_BUSY_PATTERNS):
            if attempt < len(MSI_RETRY_DELAYS):
                sleeper(MSI_RETRY_DELAYS[attempt])
                continue
            return last_res, True
        return last_res, False
    return last_res, True


def _verify_winget_upgraded(winget_exe: str, pkg: dict[str, Any], runner: Any = run_hidden) -> bool:
    res = runner(
        [
            winget_exe,
            "list",
            "--id",
            pkg["id"],
            "--source",
            pkg["source"],
            "--exact",
            "--disable-interactivity",
        ],
        timeout=30,
    )
    if res.returncode != 0:
        return True
    return pkg["available"] in res.stdout or pkg["version"] not in res.stdout


def delegate_winget_user_scope(
    packages: list[dict[str, Any]],
    *,
    timeout: int,
    elevated: bool,
    log_dir: Path,
    runner: Any = run_hidden,
    sleeper: Any = time.sleep,
) -> list[UpdateItem]:
    if not elevated:
        return [
            UpdateItem(
                provider="winget",
                name=pkg["id"],
                status="failed",
                current=pkg["version"],
                available=pkg["available"],
                scope="user",
                detail="Delegated user-scope task is permitted only from an elevated session",
            )
            for pkg in packages
        ]
    for pkg in packages:
        if not WINGET_ID_RE.fullmatch(pkg["id"]) or not WINGET_SOURCE_RE.fullmatch(pkg["source"]):
            raise ValueError(f"Refusing unsafe winget package metadata: {pkg!r}")
    python_exe = Path(sys.executable).resolve()
    script_path = Path(__file__).resolve()
    if not python_exe.is_file() or not script_path.is_file():
        raise ValueError("Resolved Python executable or script path is missing")
    local_appdata_raw = os.environ.get("LOCALAPPDATA")
    if not local_appdata_raw:
        raise ValueError("LOCALAPPDATA environment variable is unset")
    base = _validate_delegation_parent(Path(local_appdata_raw))
    token = uuid.uuid4().hex[:16]
    work_dir = base / f"delegation-{token}"
    work_dir.mkdir(mode=0o700, parents=False, exist_ok=False)
    manifest_path = work_dir / "manifest.json"
    result_path = work_dir / "results.json"
    task_name = f"MaintenanceUserWinget_{token}"
    user_domain = os.environ.get("USERDOMAIN", "")
    user_name = os.environ.get("USERNAME", "")
    user_id = f"{user_domain}\\{user_name}" if user_domain else user_name
    manifest_payload = {
        "items": [
            {"id": p["id"], "source": p["source"], "version": p["version"], "available": p["available"]}
            for p in packages
        ],
        "timeout": timeout,
        "result_path": str(result_path),
    }
    manifest_path.write_text(json.dumps(manifest_payload, indent=2), encoding="utf-8")
    ps_exe = shutil.which("pwsh") or shutil.which("powershell") or "powershell.exe"
    worker_args = f'"{script_path}" --winget-worker "{manifest_path}"'
    ps_env = dict(os.environ)
    ps_env["MAINT_TASK_NAME"] = task_name
    ps_env["MAINT_PY"] = str(python_exe)
    ps_env["MAINT_ARGS"] = worker_args
    ps_env["MAINT_USER"] = user_id
    register_cmd = (
        "$a = New-ScheduledTaskAction -Execute $env:MAINT_PY -Argument $env:MAINT_ARGS; "
        "$p = New-ScheduledTaskPrincipal -UserId $env:MAINT_USER -LogonType Interactive -RunLevel Limited; "
        "Register-ScheduledTask -TaskName $env:MAINT_TASK_NAME -Action $a -Principal $p -Force | Out-Null; "
        "Start-ScheduledTask -TaskName $env:MAINT_TASK_NAME"
    )
    state_cmd = "(Get-ScheduledTask -TaskName $env:MAINT_TASK_NAME -ErrorAction SilentlyContinue).State"
    cleanup_cmd = (
        "Stop-ScheduledTask -TaskName $env:MAINT_TASK_NAME -ErrorAction SilentlyContinue; "
        "Unregister-ScheduledTask -TaskName $env:MAINT_TASK_NAME -Confirm:$false -ErrorAction SilentlyContinue"
    )
    items: list[UpdateItem] = []
    try:
        reg_res = runner([ps_exe, "-NoProfile", "-Command", register_cmd], timeout=30, env=ps_env)
        if reg_res.returncode != 0:
            log_file = write_item_log(log_dir, "winget", "delegation_register", reg_res.combined)
            return [
                UpdateItem(
                    provider="winget",
                    name=pkg["id"],
                    status="failed",
                    current=pkg["version"],
                    available=pkg["available"],
                    scope="user",
                    detail=f"Failed to register limited scheduled task: {reg_res.stderr.strip()[:200]}",
                    log_file=log_file,
                )
                for pkg in packages
            ]
        total_budget = max(timeout * len(packages) + 30, 120)
        deadline = time.monotonic() + total_budget
        timed_out = False
        while True:
            st = runner([ps_exe, "-NoProfile", "-Command", state_cmd], timeout=15, env=ps_env)
            if st.stdout.strip().lower() != "running":
                break
            if time.monotonic() >= deadline:
                timed_out = True
                break
            sleeper(2)
        if result_path.is_file():
            raw_results = json.loads(result_path.read_text(encoding="utf-8"))
            for row in raw_results:
                log_file = write_item_log(log_dir, "winget", row["name"], row.get("log_text", ""))
                items.append(
                    UpdateItem(
                        provider="winget",
                        name=row["name"],
                        status=row["status"],
                        current=row.get("current", ""),
                        available=row.get("available", ""),
                        scope="user",
                        detail=row.get("detail", ""),
                        log_file=log_file,
                        elapsed=float(row.get("elapsed", 0.0)),
                    )
                )
        else:
            status = "timeout" if timed_out else "failed"
            detail = (
                "Delegated limited task timed out without writing results"
                if timed_out
                else "Delegated limited task produced no results file"
            )
            for pkg in packages:
                items.append(
                    UpdateItem(
                        provider="winget",
                        name=pkg["id"],
                        status=status,
                        current=pkg["version"],
                        available=pkg["available"],
                        scope="user",
                        detail=detail,
                    )
                )
    finally:
        runner([ps_exe, "-NoProfile", "-Command", cleanup_cmd], timeout=30, env=ps_env)
        shutil.rmtree(work_dir, ignore_errors=True)
    return items


def run_winget_worker_mode(manifest_path: Path, runner: Any = run_hidden, sleeper: Any = time.sleep) -> int:
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    winget_exe = shutil.which("winget")
    if not winget_exe:
        raise SystemExit("winget executable not found")
    timeout = int(data.get("timeout", DEFAULT_TIMEOUT))
    result_path = Path(data["result_path"])
    results: list[dict[str, Any]] = []
    for pkg in data.get("items", []):
        pkg_id = str(pkg.get("id", ""))
        source = str(pkg.get("source", "winget"))
        if not WINGET_ID_RE.fullmatch(pkg_id) or not WINGET_SOURCE_RE.fullmatch(source):
            results.append(
                {
                    "name": pkg_id or "invalid",
                    "status": "failed",
                    "detail": "Rejected unsafe package id/source in worker manifest",
                }
            )
            continue
        res, msi_busy = _run_winget_single_with_retry(winget_exe, pkg, timeout, runner=runner, sleeper=sleeper)
        combined = res.combined
        if res.timed_out:
            status, detail = "timeout", f"Timed out after {timeout}s"
        elif msi_busy:
            status, detail = "msi-busy", "Windows Installer busy (1618) after retries"
        elif res.returncode == 0 or _match_any(combined, WINGET_NO_UPGRADE_PATTERNS):
            if _match_any(combined, WINGET_IN_USE_PATTERNS):
                status, detail = "blocked-in-use", "Application restart required to finish MSIX/app upgrade"
            else:
                status, detail = "updated", "Upgraded via limited user-scope worker"
        elif _match_any(combined, WINGET_FORCE_PORTABLE_PATTERNS):
            status, detail = "failed", "Portable package modified locally; retry with --force if desired"
        elif _match_any(combined, WINGET_IN_USE_PATTERNS):
            status, detail = "blocked-in-use", "Locked by running application"
        else:
            status, detail = "failed", f"winget exit {res.returncode}"
        results.append(
            {
                "name": pkg_id,
                "status": status,
                "current": pkg.get("version", ""),
                "available": pkg.get("available", ""),
                "detail": detail,
                "elapsed": res.elapsed,
                "log_text": combined,
            }
        )
    tmp = result_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(results, indent=2), encoding="utf-8")
    os.replace(tmp, result_path)
    return 0


def run_winget_provider(
    *,
    apply: bool,
    elevated: bool,
    timeout: int,
    config: dict[str, Any],
    ancestors: set[str],
    log_dir: Path,
    runner: Any = run_hidden,
    sleeper: Any = time.sleep,
) -> list[UpdateItem]:
    winget_exe = shutil.which("winget")
    if not winget_exe:
        return [UpdateItem(provider="winget", name="winget", status="not-covered", detail="winget not found on PATH")]
    update_cfg = config.get("update_tools") or {}
    include_unknown = bool(update_cfg.get("include_unknown_versions", False))
    delegate_user = bool(update_cfg.get("delegate_user_scope", False))
    allow_force_portable = bool(update_cfg.get("winget_force_portable", False))
    self_exclude = {str(x).lower() for x in (update_cfg.get("self_exclude") or [])}

    pin_res = runner([winget_exe, "pin", "list", "--disable-interactivity"], timeout=60)
    pinned_ids = parse_winget_pins(pin_res.stdout) if pin_res.returncode == 0 else set()

    list_res = runner(
        [winget_exe, "upgrade", "--include-unknown", "--accept-source-agreements", "--disable-interactivity"],
        timeout=max(timeout, 180),
    )
    list_log = write_item_log(log_dir, "winget", "_discovery", list_res.combined)
    if list_res.timed_out:
        return [
            UpdateItem(
                provider="winget", name="winget", status="timeout", detail="Discovery timed out", log_file=list_log
            )
        ]
    packages, warnings = parse_winget_upgrades(list_res.stdout)
    items: list[UpdateItem] = [
        UpdateItem(provider="winget", name=w["name"], status="parse-warning", detail=w["detail"], log_file=list_log)
        for w in warnings
    ]
    if not packages and not warnings:
        return [
            UpdateItem(
                provider="winget",
                name="winget",
                status="up-to-date",
                detail="No pending winget upgrades",
                log_file=list_log,
            )
        ]

    user_delegation_queue: list[dict[str, Any]] = []
    for pkg in packages:
        pkg_id = pkg["id"]
        scope_hint = infer_winget_scope(pkg_id, pkg["name"])
        if pkg_id.lower() in pinned_ids:
            items.append(
                UpdateItem(
                    provider="winget",
                    name=pkg_id,
                    status="skipped-pinned",
                    current=pkg["version"],
                    available=pkg["available"],
                    scope=scope_hint,
                    detail="Pinned in winget",
                )
            )
            continue
        if pkg["unknown_version"] and not include_unknown:
            items.append(
                UpdateItem(
                    provider="winget",
                    name=pkg_id,
                    status="skipped-unknown-version",
                    current=pkg["version"],
                    available=pkg["available"],
                    scope=scope_hint,
                    detail="Unknown installed version; skipped unless include_unknown_versions is true",
                )
            )
            continue
        if is_winget_id_self_host(pkg_id, ancestors, self_exclude):
            items.append(
                UpdateItem(
                    provider="winget",
                    name=pkg_id,
                    status="skipped-self-host",
                    current=pkg["version"],
                    available=pkg["available"],
                    scope=scope_hint,
                    detail="Active host process ancestor; update outside this session",
                )
            )
            continue
        if not apply:
            items.append(
                UpdateItem(
                    provider="winget",
                    name=pkg_id,
                    status="available",
                    current=pkg["version"],
                    available=pkg["available"],
                    scope=scope_hint,
                    detail=f"source={pkg['source']}",
                )
            )
            continue
        res, msi_busy = _run_winget_single_with_retry(winget_exe, pkg, timeout, runner=runner, sleeper=sleeper)
        combined = res.combined
        if res.returncode != 0 and allow_force_portable and _match_any(combined, WINGET_FORCE_PORTABLE_PATTERNS):
            res, msi_busy = _run_winget_single_with_retry(
                winget_exe, pkg, timeout, force=True, runner=runner, sleeper=sleeper
            )
            combined = res.combined
        log_file = write_item_log(log_dir, "winget", pkg_id, combined)
        if res.timed_out:
            items.append(
                UpdateItem(
                    provider="winget",
                    name=pkg_id,
                    status="timeout",
                    current=pkg["version"],
                    available=pkg["available"],
                    scope=scope_hint,
                    detail=f"Installer timed out after {timeout}s",
                    log_file=log_file,
                    elapsed=res.elapsed,
                )
            )
        elif msi_busy:
            items.append(
                UpdateItem(
                    provider="winget",
                    name=pkg_id,
                    status="msi-busy",
                    current=pkg["version"],
                    available=pkg["available"],
                    scope=scope_hint,
                    detail="Windows Installer mutex busy (1618) after retries",
                    log_file=log_file,
                    elapsed=res.elapsed,
                )
            )
        elif _match_any(combined, WINGET_ADMIN_REFUSAL_PATTERNS):
            if elevated and delegate_user:
                user_delegation_queue.append(pkg)
            else:
                cmd = f"winget upgrade --id {pkg_id} --source {pkg['source']} --exact --silent"
                items.append(
                    UpdateItem(
                        provider="winget",
                        name=pkg_id,
                        status="requires-elevation" if not elevated else "failed",
                        current=pkg["version"],
                        available=pkg["available"],
                        scope="user",
                        detail=(
                            "User-scope package refused in elevated context; "
                            "run from a standard session or enable delegate_user_scope"
                        ),
                        log_file=log_file,
                        elapsed=res.elapsed,
                        suggested_command=cmd,
                    )
                )
        elif res.returncode == 0 or _match_any(combined, WINGET_NO_UPGRADE_PATTERNS):
            if _match_any(combined, WINGET_IN_USE_PATTERNS):
                items.append(
                    UpdateItem(
                        provider="winget",
                        name=pkg_id,
                        status="blocked-in-use",
                        current=pkg["version"],
                        available=pkg["available"],
                        scope=scope_hint,
                        detail="Application/service still running; close it and re-run to finalize upgrade",
                        log_file=log_file,
                        elapsed=res.elapsed,
                    )
                )
            else:
                verified = _verify_winget_upgraded(winget_exe, pkg, runner=runner)
                items.append(
                    UpdateItem(
                        provider="winget",
                        name=pkg_id,
                        status="updated" if verified else "partial",
                        current=pkg["version"],
                        available=pkg["available"],
                        scope=scope_hint,
                        detail="Upgraded and verified"
                        if verified
                        else "Installer exited 0 but old version still reported",
                        log_file=log_file,
                        elapsed=res.elapsed,
                    )
                )
        elif not elevated and _match_any(combined, WINGET_ELEVATION_PATTERNS):
            cmd = f"winget upgrade --id {pkg_id} --source {pkg['source']} --exact --silent"
            items.append(
                UpdateItem(
                    provider="winget",
                    name=pkg_id,
                    status="requires-elevation",
                    current=pkg["version"],
                    available=pkg["available"],
                    scope="machine",
                    detail="Requires elevated session",
                    log_file=log_file,
                    elapsed=res.elapsed,
                    suggested_command=cmd,
                )
            )
        elif _match_any(combined, WINGET_IN_USE_PATTERNS):
            items.append(
                UpdateItem(
                    provider="winget",
                    name=pkg_id,
                    status="blocked-in-use",
                    current=pkg["version"],
                    available=pkg["available"],
                    scope=scope_hint,
                    detail="Files locked by running application",
                    log_file=log_file,
                    elapsed=res.elapsed,
                )
            )
        elif _match_any(combined, WINGET_FORCE_PORTABLE_PATTERNS):
            cmd = f"winget upgrade --id {pkg_id} --source {pkg['source']} --exact --force --silent"
            items.append(
                UpdateItem(
                    provider="winget",
                    name=pkg_id,
                    status="failed",
                    current=pkg["version"],
                    available=pkg["available"],
                    scope=scope_hint,
                    detail="Modified portable package requires --force",
                    log_file=log_file,
                    elapsed=res.elapsed,
                    suggested_command=cmd,
                )
            )
        else:
            items.append(
                UpdateItem(
                    provider="winget",
                    name=pkg_id,
                    status="failed",
                    current=pkg["version"],
                    available=pkg["available"],
                    scope=scope_hint,
                    detail=f"winget exit {res.returncode}",
                    log_file=log_file,
                    elapsed=res.elapsed,
                )
            )

    if user_delegation_queue:
        delegated = delegate_winget_user_scope(
            user_delegation_queue,
            timeout=timeout,
            elevated=elevated,
            log_dir=log_dir,
            runner=runner,
            sleeper=sleeper,
        )
        items.extend(delegated)
    return items


def _choco_kb_deps_installed(choco_exe: str, runner: Any = run_hidden) -> bool:
    res = runner([choco_exe, "list", "--id-only"], timeout=30)
    if res.returncode != 0:
        return False
    installed = {line.strip().lower().split()[0] for line in res.stdout.splitlines() if line.strip()}
    return {"kb2919355", "kb2919442", "vcredist140"} <= installed


def run_choco_provider(
    *,
    apply: bool,
    elevated: bool,
    timeout: int,
    config: dict[str, Any],
    log_dir: Path,
    runner: Any = run_hidden,
    sleeper: Any = time.sleep,
) -> list[UpdateItem]:
    choco_exe = shutil.which("choco")
    if not choco_exe:
        return [UpdateItem(provider="choco", name="choco", status="not-covered", detail="choco not found on PATH")]
    update_cfg = config.get("update_tools") or {}
    retry_kb = bool(update_cfg.get("choco_retry_ignore_deps_on_kb_error", False))
    list_res = runner([choco_exe, "outdated", "-r"], timeout=60)
    list_log = write_item_log(log_dir, "choco", "_discovery", list_res.combined)
    if list_res.timed_out:
        return [
            UpdateItem(
                provider="choco", name="choco", status="timeout", detail="choco outdated timed out", log_file=list_log
            )
        ]
    packages, warnings = parse_choco_outdated(list_res.stdout)
    items: list[UpdateItem] = [
        UpdateItem(provider="choco", name=w["name"], status="parse-warning", detail=w["detail"], log_file=list_log)
        for w in warnings
    ]
    if not packages and not warnings:
        return [
            UpdateItem(
                provider="choco", name="choco", status="up-to-date", detail="0 outdated packages", log_file=list_log
            )
        ]

    for pkg in packages:
        pkg_id = pkg["id"]
        if pkg["pinned"]:
            items.append(
                UpdateItem(
                    provider="choco",
                    name=pkg_id,
                    status="skipped-pinned",
                    current=pkg["current"],
                    available=pkg["available"],
                    detail="Pinned in Chocolatey",
                )
            )
            continue
        if not apply:
            items.append(
                UpdateItem(
                    provider="choco",
                    name=pkg_id,
                    status="available",
                    current=pkg["current"],
                    available=pkg["available"],
                    scope="machine",
                    detail="Requires elevation to apply" if not elevated else "Ready",
                )
            )
            continue
        if not elevated:
            items.append(
                UpdateItem(
                    provider="choco",
                    name=pkg_id,
                    status="requires-elevation",
                    current=pkg["current"],
                    available=pkg["available"],
                    scope="machine",
                    detail="Chocolatey upgrade requires an elevated session",
                    suggested_command=f"choco upgrade {pkg_id} -y",
                )
            )
            continue
        args = [choco_exe, "upgrade", pkg_id, "-y", "--no-progress"]
        res = CommandResult(returncode=-1, stdout="", stderr="")
        msi_busy = False
        for attempt in range(len(MSI_RETRY_DELAYS) + 1):
            res = runner(args, timeout=timeout)
            if res.returncode == 0 or res.timed_out:
                break
            if _match_any(res.combined, MSI_BUSY_PATTERNS):
                if attempt < len(MSI_RETRY_DELAYS):
                    sleeper(MSI_RETRY_DELAYS[attempt])
                    continue
                msi_busy = True
            break
        if res.returncode != 0 and retry_kb and _match_any(res.combined, CHOCO_KB_ERROR_PATTERNS):
            if _choco_kb_deps_installed(choco_exe, runner=runner):
                res = runner([*args, "--ignore-dependencies"], timeout=timeout)
        log_file = write_item_log(log_dir, "choco", pkg_id, res.combined)
        if res.timed_out:
            status, detail, suggested = "timeout", f"Timed out after {timeout}s", ""
        elif msi_busy:
            status, detail, suggested = "msi-busy", "Windows Installer mutex busy (1618) after retries", ""
        elif res.returncode == 0:
            status, detail, suggested = "updated", "Upgraded via Chocolatey", ""
        elif _match_any(res.combined, CHOCO_KB_ERROR_PATTERNS):
            status = "failed"
            detail = "Legacy KB2919355/kb2919442 dependency resolution failure"
            suggested = f"choco upgrade {pkg_id} --ignore-dependencies -y"
        else:
            status, detail, suggested = "failed", f"choco exit {res.returncode}", ""
        items.append(
            UpdateItem(
                provider="choco",
                name=pkg_id,
                status=status,
                current=pkg["current"],
                available=pkg["available"],
                scope="machine",
                detail=detail,
                log_file=log_file,
                elapsed=res.elapsed,
                suggested_command=suggested,
            )
        )
    return items


def _update_single_git_repo(
    repo: Path,
    *,
    apply: bool,
    timeout: int,
    repo_locks: dict[str, threading.Lock],
    locks_guard: threading.Lock,
    log_dir: Path,
    runner: Any = run_hidden,
) -> UpdateItem:
    key = str(repo).lower() if os.name == "nt" else str(repo)
    with locks_guard:
        lock = repo_locks.setdefault(key, threading.Lock())
    with lock:
        started = time.monotonic()
        index_lock = repo / ".git" / "index.lock"
        if index_lock.exists():
            return UpdateItem(
                provider="git-skills",
                name=repo.name,
                status="failed-lock",
                detail="External .git/index.lock detected",
            )
        fetch_res = runner(["git", "-C", str(repo), "fetch", "--quiet"], timeout=min(timeout, 60))
        if fetch_res.timed_out:
            lf = write_item_log(log_dir, "git-skills", repo.name, fetch_res.combined)
            return UpdateItem(
                provider="git-skills", name=repo.name, status="timeout", detail="git fetch timed out", log_file=lf
            )
        if fetch_res.returncode != 0:
            lf = write_item_log(log_dir, "git-skills", repo.name, fetch_res.combined)
            return UpdateItem(
                provider="git-skills",
                name=repo.name,
                status="failed",
                detail=f"git fetch exit {fetch_res.returncode}",
                log_file=lf,
            )
        status_res = runner(["git", "-C", str(repo), "status", "--porcelain"], timeout=15)
        if status_res.stdout.strip():
            return UpdateItem(
                provider="git-skills", name=repo.name, status="skipped-dirty", detail="Working tree has local changes"
            )
        head_res = runner(["git", "-C", str(repo), "rev-parse", "--short", "HEAD"], timeout=15)
        current_sha = head_res.stdout.strip()
        behind_res = runner(["git", "-C", str(repo), "rev-list", "--count", "HEAD..@{u}"], timeout=15)
        if behind_res.returncode != 0:
            return UpdateItem(
                provider="git-skills",
                name=repo.name,
                status="up-to-date",
                current=current_sha,
                detail="No upstream tracking branch",
            )
        behind = int(behind_res.stdout.strip() or "0")
        if behind == 0:
            return UpdateItem(
                provider="git-skills",
                name=repo.name,
                status="up-to-date",
                current=current_sha,
                available=current_sha,
                elapsed=round(time.monotonic() - started, 2),
            )
        upstream_res = runner(["git", "-C", str(repo), "rev-parse", "--short", "@{u}"], timeout=15)
        upstream_sha = upstream_res.stdout.strip()
        if not apply:
            return UpdateItem(
                provider="git-skills",
                name=repo.name,
                status="available",
                current=current_sha,
                available=upstream_sha,
                detail=f"{behind} commit(s) behind",
                elapsed=round(time.monotonic() - started, 2),
            )
        pull_res = runner(["git", "-C", str(repo), "pull", "--ff-only", "--no-autostash"], timeout=min(timeout, 90))
        lf = write_item_log(log_dir, "git-skills", repo.name, pull_res.combined)
        elapsed = round(time.monotonic() - started, 2)
        if pull_res.timed_out:
            return UpdateItem(
                provider="git-skills",
                name=repo.name,
                status="timeout",
                current=current_sha,
                available=upstream_sha,
                detail="git pull timed out",
                log_file=lf,
                elapsed=elapsed,
            )
        if pull_res.returncode == 0:
            new_head = runner(["git", "-C", str(repo), "rev-parse", "--short", "HEAD"], timeout=15).stdout.strip()
            return UpdateItem(
                provider="git-skills",
                name=repo.name,
                status="updated",
                current=current_sha,
                available=new_head or upstream_sha,
                detail=f"Pulled {behind} commit(s)",
                log_file=lf,
                elapsed=elapsed,
            )
        low = pull_res.combined.lower()
        if "index.lock" in low or "unable to create" in low:
            status = "failed-lock"
        elif "overwritten by merge" in low or "not possible to fast-forward" in low or "diverg" in low:
            status = "skipped-dirty"
        else:
            status = "failed"
        return UpdateItem(
            provider="git-skills",
            name=repo.name,
            status=status,
            current=current_sha,
            available=upstream_sha,
            detail=f"git pull exit {pull_res.returncode}",
            log_file=lf,
            elapsed=elapsed,
        )


def _run_ai_memory_item(
    exe: str,
    *,
    apply: bool,
    timeout: int,
    config: dict[str, Any],
    log_dir: Path,
    runner: Any = run_hidden,
    release_fetcher: Any = fetch_github_latest_tag,
) -> UpdateItem:
    update_cfg = config.get("update_tools") or {}
    repo = str(update_cfg.get("ai_memory_repo", "akitaonrails/ai-memory"))
    ver_res = runner([exe, "--version"], timeout=15)
    current = ver_res.stdout.strip() or ver_res.stderr.strip()
    latest, fetch_err = release_fetcher(repo, timeout=20)
    if not apply:
        if fetch_err or not latest:
            return UpdateItem(
                provider="agent-clis",
                name="ai-memory",
                status="available",
                current=current,
                detail=f"Release check failed: {fetch_err}",
            )
        if is_newer_version(current, latest):
            return UpdateItem(
                provider="agent-clis", name="ai-memory", status="available", current=current, available=latest
            )
        return UpdateItem(
            provider="agent-clis", name="ai-memory", status="up-to-date", current=current, available=latest
        )
    if latest and not is_newer_version(current, latest):
        return UpdateItem(
            provider="agent-clis", name="ai-memory", status="up-to-date", current=current, available=latest
        )
    data_dir_raw = str(config.get("ai_memory_data_dir", "%LOCALAPPDATA%\\ai-memory"))
    cfg_src = Path(expand_path_str(data_dir_raw)) / "config.toml"
    if cfg_src.is_file():
        bdir = log_dir / "backups" / "ai-memory"
        bdir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(cfg_src, bdir / "config.toml")
    up_res = runner([exe, "upgrade"], timeout=timeout)
    lf = write_item_log(log_dir, "agent-clis", "ai-memory", up_res.combined)
    if up_res.timed_out:
        return UpdateItem(
            provider="agent-clis",
            name="ai-memory",
            status="timeout",
            current=current,
            available=latest or "",
            detail="ai-memory upgrade timed out",
            log_file=lf,
            elapsed=up_res.elapsed,
        )
    if up_res.returncode != 0:
        if _match_any(up_res.combined, WINGET_IN_USE_PATTERNS) or "access is denied" in up_res.combined.lower():
            return UpdateItem(
                provider="agent-clis",
                name="ai-memory",
                status="blocked-in-use",
                current=current,
                available=latest or "",
                detail="ai-memory binary or daemon locked",
                log_file=lf,
                elapsed=up_res.elapsed,
            )
        return UpdateItem(
            provider="agent-clis",
            name="ai-memory",
            status="failed",
            current=current,
            available=latest or "",
            detail=f"ai-memory upgrade exit {up_res.returncode}",
            log_file=lf,
            elapsed=up_res.elapsed,
        )
    post_ver = runner([exe, "--version"], timeout=15).stdout.strip()
    post_hook = update_cfg.get("ai_memory_post_hook")
    if isinstance(post_hook, list) and post_hook and all(isinstance(x, str) for x in post_hook):
        expanded_cmd = [expand_path_str(x) for x in post_hook]
        hook_res = runner(expanded_cmd, timeout=60)
        hook_log = write_item_log(log_dir, "agent-clis", "ai-memory-post-hook", hook_res.combined)
        if hook_res.returncode != 0:
            return UpdateItem(
                provider="agent-clis",
                name="ai-memory",
                status="partial",
                current=current,
                available=post_ver or (latest or ""),
                detail=f"Binary upgraded but post-hook failed (exit {hook_res.returncode}, log: {hook_log})",
                log_file=lf,
                elapsed=up_res.elapsed,
            )
    changed = bool(post_ver and post_ver != current)
    return UpdateItem(
        provider="agent-clis",
        name="ai-memory",
        status="updated" if changed else "up-to-date",
        current=current,
        available=post_ver or (latest or ""),
        detail="Upgraded and verified" if changed else "Already up-to-date",
        log_file=lf,
        elapsed=up_res.elapsed,
    )


def run_agent_cli_single(
    cli_name: str,
    *,
    apply: bool,
    timeout: int,
    config: dict[str, Any],
    ancestors: set[str],
    log_dir: Path,
    runner: Any = run_hidden,
    release_fetcher: Any = fetch_github_latest_tag,
) -> UpdateItem | None:
    exe = shutil.which(cli_name)
    if not exe:
        return None
    update_cfg = config.get("update_tools") or {}
    self_exclude = {str(x).lower() for x in (update_cfg.get("self_exclude") or [])}
    if is_agent_cli_self_host(cli_name, ancestors, self_exclude):
        return UpdateItem(
            provider="agent-clis",
            name=cli_name,
            status="skipped-self-host",
            detail="Active host process ancestor; update outside this session",
        )
    if cli_name == "ai-memory":
        return _run_ai_memory_item(
            exe,
            apply=apply,
            timeout=timeout,
            config=config,
            log_dir=log_dir,
            runner=runner,
            release_fetcher=release_fetcher,
        )
    ver_res = runner([exe, "--version"], timeout=15)
    current = extract_version_line(ver_res.stdout, ver_res.stderr)
    if not apply:
        return UpdateItem(
            provider="agent-clis",
            name=cli_name,
            status="available",
            current=current,
            detail="Self-updater supports apply-time check",
        )
    up_res = runner([exe, "update"], timeout=timeout)
    lf = write_item_log(log_dir, "agent-clis", cli_name, up_res.combined)
    if up_res.timed_out:
        return UpdateItem(
            provider="agent-clis",
            name=cli_name,
            status="timeout",
            current=current,
            detail="CLI update timed out",
            log_file=lf,
            elapsed=up_res.elapsed,
        )
    if up_res.returncode != 0:
        low = up_res.combined.lower()
        if "unauthenticated" in low or "not logged in" in low or "login required" in low:
            return UpdateItem(
                provider="agent-clis",
                name=cli_name,
                status="failed",
                current=current,
                detail=f"Authentication required; run '{cli_name} login'",
                log_file=lf,
                elapsed=up_res.elapsed,
                suggested_command=f"{cli_name} login",
            )
        if _match_any(up_res.combined, WINGET_IN_USE_PATTERNS):
            return UpdateItem(
                provider="agent-clis",
                name=cli_name,
                status="blocked-in-use",
                current=current,
                detail="Binary in use",
                log_file=lf,
                elapsed=up_res.elapsed,
            )
        return UpdateItem(
            provider="agent-clis",
            name=cli_name,
            status="failed",
            current=current,
            detail=f"{cli_name} update exit {up_res.returncode}",
            log_file=lf,
            elapsed=up_res.elapsed,
        )
    new_ver_res = runner([exe, "--version"], timeout=15)
    new_ver = extract_version_line(new_ver_res.stdout, new_ver_res.stderr)
    changed = bool(new_ver and current and new_ver != current)
    return UpdateItem(
        provider="agent-clis",
        name=cli_name,
        status="updated" if changed else "up-to-date",
        current=current,
        available=new_ver or current,
        detail="Updated" if changed else "Already up-to-date",
        log_file=lf,
        elapsed=up_res.elapsed,
    )


def run_claude_plugins_provider(
    *,
    apply: bool,
    timeout: int,
    config: dict[str, Any],
    log_dir: Path,
    runner: Any = run_hidden,
    running_procs_fn: Any = list_running_process_names,
) -> list[UpdateItem]:
    claude_exe = shutil.which("claude")
    if not claude_exe:
        return [
            UpdateItem(
                provider="claude-plugins", name="claude", status="not-covered", detail="claude not found on PATH"
            )
        ]
    update_cfg = config.get("update_tools") or {}
    include_disabled = bool(update_cfg.get("include_disabled_plugins", False))
    allow_running = bool(update_cfg.get("allow_when_claude_running", False))

    list_res = runner([claude_exe, "plugin", "list", "--json"], timeout=30)
    lf = write_item_log(log_dir, "claude-plugins", "_list", list_res.combined)
    if list_res.returncode != 0:
        return [
            UpdateItem(
                provider="claude-plugins",
                name="claude-plugins",
                status="failed",
                detail=f"plugin list exit {list_res.returncode}",
                log_file=lf,
            )
        ]
    plugins, err = parse_claude_plugins_json(list_res.stdout)
    if plugins is None:
        return [
            UpdateItem(provider="claude-plugins", name="claude-plugins", status="parse-error", detail=err, log_file=lf)
        ]
    user_plugins = [p for p in plugins if not p["id"].endswith("@builtin")]
    if not user_plugins:
        return [
            UpdateItem(
                provider="claude-plugins",
                name="claude-plugins",
                status="up-to-date",
                detail="No user plugins installed",
                log_file=lf,
            )
        ]

    items: list[UpdateItem] = []
    if apply and not allow_running and "claude" in running_procs_fn():
        for plugin in user_plugins:
            if not plugin["enabled"] and not include_disabled:
                items.append(
                    UpdateItem(
                        provider="claude-plugins",
                        name=plugin["id"],
                        status="skipped-disabled",
                        current=plugin["version"],
                        detail="Disabled plugin",
                    )
                )
            else:
                items.append(
                    UpdateItem(
                        provider="claude-plugins",
                        name=plugin["id"],
                        status="blocked-in-use",
                        current=plugin["version"],
                        detail="Active claude process detected; close Claude before updating plugins",
                    )
                )
        return items

    if apply:
        mp_res = runner([claude_exe, "plugin", "marketplace", "update"], timeout=timeout)
        mp_log = write_item_log(log_dir, "claude-plugins", "_marketplaces", mp_res.combined)
        if mp_res.returncode != 0:
            items.append(
                UpdateItem(
                    provider="claude-plugins",
                    name="marketplaces",
                    status="failed",
                    detail=f"marketplace update exit {mp_res.returncode}",
                    log_file=mp_log,
                    elapsed=mp_res.elapsed,
                )
            )

    to_update: list[dict[str, Any]] = []
    for plugin in user_plugins:
        if not plugin["enabled"] and not include_disabled:
            items.append(
                UpdateItem(
                    provider="claude-plugins",
                    name=plugin["id"],
                    status="skipped-disabled",
                    current=plugin["version"],
                    detail="Disabled plugin",
                )
            )
            continue
        if not apply:
            items.append(
                UpdateItem(
                    provider="claude-plugins",
                    name=plugin["id"],
                    status="available",
                    current=plugin["version"],
                    detail="Eligible for marketplace + plugin update",
                )
            )
            continue
        to_update.append(plugin)

    if not apply or not to_update:
        return items

    for plugin in to_update:
        up_res = runner([claude_exe, "plugin", "update", plugin["id"]], timeout=timeout)
        plog = write_item_log(log_dir, "claude-plugins", plugin["id"], up_res.combined)
        if up_res.timed_out:
            items.append(
                UpdateItem(
                    provider="claude-plugins",
                    name=plugin["id"],
                    status="timeout",
                    current=plugin["version"],
                    detail="Plugin update timed out",
                    log_file=plog,
                    elapsed=up_res.elapsed,
                )
            )
        elif up_res.returncode != 0:
            items.append(
                UpdateItem(
                    provider="claude-plugins",
                    name=plugin["id"],
                    status="failed",
                    current=plugin["version"],
                    detail=f"plugin update exit {up_res.returncode}",
                    log_file=plog,
                    elapsed=up_res.elapsed,
                )
            )
        else:
            items.append(
                UpdateItem(
                    provider="claude-plugins",
                    name=plugin["id"],
                    status="up-to-date",
                    current=plugin["version"],
                    detail="Checked/updated",
                    log_file=plog,
                    elapsed=up_res.elapsed,
                )
            )

    after_res = runner([claude_exe, "plugin", "list", "--json"], timeout=30)
    after_plugins, _ = parse_claude_plugins_json(after_res.stdout) if after_res.returncode == 0 else (None, "")
    if after_plugins is not None:
        after_map = {p["id"]: p["version"] for p in after_plugins}
        for item in items:
            if item.status == "up-to-date" and item.name in after_map:
                new_ver = after_map[item.name]
                item.available = new_ver
                if new_ver != item.current:
                    item.status = "updated"
                    item.detail = "Updated to latest version"
    return items


def _is_dir_writable(path: Path) -> bool:
    try:
        with tempfile.TemporaryFile(dir=str(path)):
            return True
    except OSError:
        return False


def run_npm_global_provider(
    *,
    apply: bool,
    elevated: bool,
    timeout: int,
    ancestors: set[str],
    config: dict[str, Any],
    log_dir: Path,
    runner: Any = run_hidden,
) -> list[UpdateItem]:
    npm_exe = shutil.which("npm")
    if not npm_exe:
        return [UpdateItem(provider="npm-global", name="npm", status="not-covered", detail="npm not found on PATH")]
    prefix_res = runner([npm_exe, "prefix", "-g"], timeout=20)
    prefix_dir = Path(prefix_res.stdout.strip()) if prefix_res.returncode == 0 and prefix_res.stdout.strip() else None
    out_res = runner([npm_exe, "outdated", "-g", "--json"], timeout=60)
    lf = write_item_log(log_dir, "npm-global", "_outdated", out_res.combined)
    if out_res.timed_out:
        return [
            UpdateItem(
                provider="npm-global", name="npm-global", status="timeout", detail="npm outdated timed out", log_file=lf
            )
        ]
    if out_res.returncode not in (0, 1):
        return [
            UpdateItem(
                provider="npm-global",
                name="npm-global",
                status="failed",
                detail=f"npm outdated exit {out_res.returncode}",
                log_file=lf,
            )
        ]
    raw_json = out_res.stdout.strip()
    if not raw_json or raw_json == "{}":
        return [
            UpdateItem(
                provider="npm-global",
                name="npm-global",
                status="up-to-date",
                detail="All global npm packages up-to-date",
                log_file=lf,
            )
        ]
    try:
        data = json.loads(raw_json)
        if not isinstance(data, dict):
            raise ValueError("Expected JSON object")
    except (json.JSONDecodeError, ValueError) as exc:
        return [
            UpdateItem(provider="npm-global", name="npm-global", status="parse-error", detail=str(exc), log_file=lf)
        ]

    update_cfg = config.get("update_tools") or {}
    self_exclude = {str(x).lower() for x in (update_cfg.get("self_exclude") or [])}
    writable = True if (prefix_dir is None or elevated) else _is_dir_writable(prefix_dir)
    items: list[UpdateItem] = []
    for pkg_name, meta in sorted(data.items()):
        if not isinstance(meta, dict):
            continue
        current = str(meta.get("current", ""))
        latest = str(meta.get("latest", ""))
        if not latest or current == latest:
            continue
        is_host = pkg_name.lower() in self_exclude or any(
            pkg_name.lower() in HOST_PROCESS_TARGETS.get(proc, {}).get("npm_pkgs", ()) for proc in ancestors
        )
        if is_host:
            items.append(
                UpdateItem(
                    provider="npm-global",
                    name=pkg_name,
                    status="skipped-self-host",
                    current=current,
                    available=latest,
                    detail="Active host CLI",
                )
            )
            continue
        if not apply:
            items.append(
                UpdateItem(
                    provider="npm-global",
                    name=pkg_name,
                    status="available",
                    current=current,
                    available=latest,
                    detail="Requires elevation" if not writable else "Ready",
                )
            )
            continue
        if not writable:
            items.append(
                UpdateItem(
                    provider="npm-global",
                    name=pkg_name,
                    status="requires-elevation",
                    current=current,
                    available=latest,
                    detail=f"Global npm prefix {prefix_dir} is not writable without elevation",
                    suggested_command=f"npm install -g {pkg_name}@latest",
                )
            )
            continue
        inst_res = runner([npm_exe, "install", "-g", f"{pkg_name}@latest"], timeout=timeout)
        plog = write_item_log(log_dir, "npm-global", pkg_name, inst_res.combined)
        if inst_res.timed_out:
            status, detail = "timeout", f"Timed out after {timeout}s"
        elif inst_res.returncode == 0:
            status, detail = "updated", "Installed latest global version"
        elif "eperm" in inst_res.combined.lower() or "eacces" in inst_res.combined.lower():
            status, detail = "requires-elevation", "Permission denied writing global npm prefix"
        else:
            status, detail = "failed", f"npm install exit {inst_res.returncode}"
        items.append(
            UpdateItem(
                provider="npm-global",
                name=pkg_name,
                status=status,
                current=current,
                available=latest,
                detail=detail,
                log_file=plog,
                elapsed=inst_res.elapsed,
            )
        )
    return items or [
        UpdateItem(provider="npm-global", name="npm-global", status="up-to-date", detail="No newer global versions")
    ]


def _env_without_pwsh7_modules(base_env: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ if base_env is None else base_env)
    key = next((k for k in env if k.lower() == "psmodulepath"), None)
    if not key:
        return env
    parts = [
        p
        for p in env[key].split(os.pathsep)
        if p and "microsoft.powershell_7" not in p.lower() and "\\powershell\\7" not in p.lower()
    ]
    env[key] = os.pathsep.join(parts)
    return env


def run_cli_managers_provider(
    *,
    apply: bool,
    timeout: int,
    log_dir: Path,
    runner: Any = run_hidden,
) -> list[UpdateItem]:
    items: list[UpdateItem] = []

    bun_exe = shutil.which("bun")
    if bun_exe:
        ver = runner([bun_exe, "--version"], timeout=15).stdout.strip()
        if not apply:
            items.append(
                UpdateItem(
                    provider="cli-managers",
                    name="bun",
                    status="available",
                    current=ver,
                    detail="Self-updater supports apply-time check",
                )
            )
        else:
            res = runner([bun_exe, "upgrade"], timeout=timeout, env=_env_without_pwsh7_modules())
            lf = write_item_log(log_dir, "cli-managers", "bun", res.combined)
            new_ver = runner([bun_exe, "--version"], timeout=15).stdout.strip()
            if res.timed_out:
                items.append(
                    UpdateItem(
                        provider="cli-managers",
                        name="bun",
                        status="timeout",
                        current=ver,
                        log_file=lf,
                        elapsed=res.elapsed,
                    )
                )
            elif res.returncode != 0:
                items.append(
                    UpdateItem(
                        provider="cli-managers",
                        name="bun",
                        status="failed",
                        current=ver,
                        detail=f"bun upgrade exit {res.returncode}",
                        log_file=lf,
                        elapsed=res.elapsed,
                    )
                )
            else:
                changed = bool(new_ver and ver and new_ver != ver)
                items.append(
                    UpdateItem(
                        provider="cli-managers",
                        name="bun",
                        status="updated" if changed else "up-to-date",
                        current=ver,
                        available=new_ver or ver,
                        log_file=lf,
                        elapsed=res.elapsed,
                    )
                )

    dotnet_exe = shutil.which("dotnet")
    if dotnet_exe:
        dt_res = runner([dotnet_exe, "tool", "list", "-g"], timeout=30)
        if dt_res.returncode == 0:
            lines = [line.strip() for line in dt_res.stdout.splitlines() if line.strip()]
            sep = next((i for i, line in enumerate(lines) if set(line) == {"-"}), -1)
            tools = []
            if sep >= 0:
                for line in lines[sep + 1 :]:
                    cols = line.split()
                    if len(cols) >= 2:
                        tools.append((cols[0], cols[1]))
            for pkg_id, cur in tools:
                if not apply:
                    items.append(
                        UpdateItem(
                            provider="cli-managers",
                            name=f"dotnet:{pkg_id}",
                            status="available",
                            current=cur,
                            detail="dotnet global tool",
                        )
                    )
                else:
                    up = runner([dotnet_exe, "tool", "update", "-g", pkg_id], timeout=timeout)
                    lf = write_item_log(log_dir, "cli-managers", f"dotnet_{pkg_id}", up.combined)
                    if up.timed_out:
                        items.append(
                            UpdateItem(
                                provider="cli-managers",
                                name=f"dotnet:{pkg_id}",
                                status="timeout",
                                current=cur,
                                log_file=lf,
                                elapsed=up.elapsed,
                            )
                        )
                    elif up.returncode != 0:
                        items.append(
                            UpdateItem(
                                provider="cli-managers",
                                name=f"dotnet:{pkg_id}",
                                status="failed",
                                current=cur,
                                detail=f"dotnet tool update exit {up.returncode}",
                                log_file=lf,
                                elapsed=up.elapsed,
                            )
                        )
                    else:
                        reinstalled = "reinstalled" in up.combined.lower() or "already" in up.combined.lower()
                        items.append(
                            UpdateItem(
                                provider="cli-managers",
                                name=f"dotnet:{pkg_id}",
                                status="up-to-date" if reinstalled else "updated",
                                current=cur,
                                log_file=lf,
                                elapsed=up.elapsed,
                            )
                        )

    uv_exe = shutil.which("uv")
    if uv_exe:
        uv_list = runner([uv_exe, "tool", "list"], timeout=20)
        has_tools = (
            uv_list.returncode == 0
            and bool(uv_list.stdout.strip())
            and "no tools installed" not in uv_list.stdout.lower()
        )
        if has_tools:
            if not apply:
                items.append(
                    UpdateItem(
                        provider="cli-managers",
                        name="uv-tools",
                        status="available",
                        detail="Installed uv tools detected",
                    )
                )
            else:
                up = runner([uv_exe, "tool", "upgrade", "--all"], timeout=timeout)
                lf = write_item_log(log_dir, "cli-managers", "uv_tools", up.combined)
                status = "timeout" if up.timed_out else ("updated" if up.returncode == 0 else "failed")
                items.append(
                    UpdateItem(provider="cli-managers", name="uv-tools", status=status, log_file=lf, elapsed=up.elapsed)
                )

    gh_exe = shutil.which("gh")
    if gh_exe:
        gh_list = runner([gh_exe, "extension", "list"], timeout=20)
        if gh_list.returncode == 0 and gh_list.stdout.strip():
            if not apply:
                items.append(
                    UpdateItem(
                        provider="cli-managers",
                        name="gh-extensions",
                        status="available",
                        detail="Installed gh extensions detected",
                    )
                )
            else:
                up = runner([gh_exe, "extension", "upgrade", "--all"], timeout=timeout)
                lf = write_item_log(log_dir, "cli-managers", "gh_extensions", up.combined)
                status = "timeout" if up.timed_out else ("updated" if up.returncode == 0 else "failed")
                items.append(
                    UpdateItem(
                        provider="cli-managers", name="gh-extensions", status=status, log_file=lf, elapsed=up.elapsed
                    )
                )

    return items or [
        UpdateItem(
            provider="cli-managers", name="cli-managers", status="up-to-date", detail="No managed CLI tools pending"
        )
    ]


def run_ide_extensions_provider(
    *,
    apply: bool,
    timeout: int,
    config: dict[str, Any],
    log_dir: Path,
    runner: Any = run_hidden,
) -> list[UpdateItem]:
    update_cfg = config.get("update_tools") or {}
    self_exclude = {str(x).lower() for x in (update_cfg.get("self_exclude") or [])}
    items: list[UpdateItem] = []
    for cli in ("code", "cursor"):
        exe = shutil.which(cli)
        if not exe:
            continue
        if cli in self_exclude:
            items.append(
                UpdateItem(
                    provider="ide-extensions", name=cli, status="skipped-self-host", detail="Excluded by self_exclude"
                )
            )
            continue
        ext_res = runner([exe, "--list-extensions"], timeout=30)
        count = len([line for line in ext_res.stdout.splitlines() if line.strip()]) if ext_res.returncode == 0 else 0
        if not apply:
            items.append(
                UpdateItem(
                    provider="ide-extensions",
                    name=f"{cli}-extensions",
                    status="available",
                    current=f"{count} installed",
                    detail="CLI updates all extensions in apply mode",
                )
            )
        else:
            up = runner([exe, "--update-extensions"], timeout=max(timeout, 240))
            lf = write_item_log(log_dir, "ide-extensions", cli, up.combined)
            if up.timed_out:
                status, detail = "timeout", "Extension update timed out"
            elif up.returncode != 0:
                status, detail = "failed", f"{cli} --update-extensions exit {up.returncode}"
            else:
                upgraded = "was successfully installed" in up.combined.lower() or "updating" in up.combined.lower()
                status = "updated" if upgraded else "up-to-date"
                detail = f"Checked {count} extension(s)"
            items.append(
                UpdateItem(
                    provider="ide-extensions",
                    name=f"{cli}-extensions",
                    status=status,
                    current=f"{count} installed",
                    detail=detail,
                    log_file=lf,
                    elapsed=up.elapsed,
                )
            )
    return items


def run_local_target(
    target: dict[str, Any],
    *,
    apply: bool,
    timeout: int,
    log_dir: Path,
    runner: Any = run_hidden,
    release_fetcher: Any = fetch_github_latest_tag,
) -> UpdateItem:
    name = str(target.get("name", "local-target"))
    kind = str(target.get("kind", ""))
    if kind == "npm-dir":
        npm_exe = shutil.which("npm")
        raw_path = target.get("path")
        if not npm_exe or not isinstance(raw_path, str):
            return UpdateItem(provider="local-targets", name=name, status="not-covered", detail="npm or path missing")
        folder = Path(expand_path_str(raw_path))
        if not folder.is_dir():
            return UpdateItem(
                provider="local-targets", name=name, status="not-covered", detail="Target directory absent"
            )
        out = runner([npm_exe, "outdated", "--json"], cwd=folder, timeout=60)
        raw = out.stdout.strip()
        if out.returncode not in (0, 1):
            return UpdateItem(
                provider="local-targets", name=name, status="failed", detail=f"npm outdated exit {out.returncode}"
            )
        if not raw or raw == "{}":
            return UpdateItem(provider="local-targets", name=name, status="up-to-date", detail="No outdated packages")
        if not apply:
            return UpdateItem(
                provider="local-targets", name=name, status="available", detail="Outdated npm packages in local target"
            )
        up = runner([npm_exe, "update"], cwd=folder, timeout=timeout)
        lf = write_item_log(log_dir, "local-targets", name, up.combined)
        return UpdateItem(
            provider="local-targets",
            name=name,
            status="updated" if up.returncode == 0 else "failed",
            detail="npm update completed" if up.returncode == 0 else f"npm update exit {up.returncode}",
            log_file=lf,
            elapsed=up.elapsed,
        )
    if kind == "pip-venv":
        py_raw = target.get("python")
        pkgs = target.get("packages")
        if not isinstance(py_raw, str) or not isinstance(pkgs, list) or not all(isinstance(p, str) for p in pkgs):
            return UpdateItem(
                provider="local-targets", name=name, status="failed", detail="Invalid pip-venv target schema"
            )
        py_path = Path(expand_path_str(py_raw))
        if not py_path.is_file():
            return UpdateItem(provider="local-targets", name=name, status="not-covered", detail="Venv python absent")
        use_uv = False
        out = runner([str(py_path), "-m", "pip", "list", "--outdated", "--format=json"], timeout=60)
        if out.returncode != 0 and "no module named pip" in out.combined.lower():
            uv_exe = shutil.which("uv")
            if uv_exe:
                use_uv = True
                out = runner(
                    [uv_exe, "pip", "list", "--python", str(py_path), "--outdated", "--format=json"], timeout=60
                )
        if out.returncode != 0:
            return UpdateItem(
                provider="local-targets", name=name, status="failed", detail=f"pip list exit {out.returncode}"
            )
        try:
            outdated = json.loads(out.stdout or "[]")
        except json.JSONDecodeError as exc:
            return UpdateItem(provider="local-targets", name=name, status="parse-error", detail=str(exc))
        wanted = {p.lower() for p in pkgs}
        hits = [row for row in outdated if isinstance(row, dict) and str(row.get("name", "")).lower() in wanted]
        if not hits:
            return UpdateItem(
                provider="local-targets", name=name, status="up-to-date", detail="Pinned target packages up-to-date"
            )
        summary = ", ".join(f"{h['name']} {h.get('version')}->{h.get('latest_version')}" for h in hits)
        if not apply:
            return UpdateItem(provider="local-targets", name=name, status="available", detail=summary)
        pkg_names = [h["name"] for h in hits]
        if use_uv:
            uv_exe = shutil.which("uv") or "uv"
            up_cmd = [uv_exe, "pip", "install", "--python", str(py_path), "--upgrade", *pkg_names]
        else:
            up_cmd = [str(py_path), "-m", "pip", "install", "--upgrade", *pkg_names]
        up = runner(up_cmd, timeout=timeout)
        lf = write_item_log(log_dir, "local-targets", name, up.combined)
        return UpdateItem(
            provider="local-targets",
            name=name,
            status="updated" if up.returncode == 0 else "failed",
            detail=summary,
            log_file=lf,
            elapsed=up.elapsed,
        )
    if kind == "github-release":
        cmd = target.get("version_command")
        repo = target.get("github_repo")
        binary_glob = target.get("binary_glob")
        if (
            not isinstance(cmd, list)
            or not cmd
            or not all(isinstance(x, str) for x in cmd)
            or not isinstance(repo, str)
        ):
            return UpdateItem(
                provider="local-targets", name=name, status="failed", detail="Invalid github-release target schema"
            )
        resolved_bin = ""
        if isinstance(binary_glob, str) and binary_glob.strip():
            expanded_glob = expand_path_str(binary_glob)
            glob_path = Path(expanded_glob)
            anchor = Path(glob_path.anchor) if glob_path.anchor else Path(".")
            rel_pattern = str(glob_path.relative_to(anchor)) if glob_path.anchor else expanded_glob
            matches = [p for p in anchor.glob(rel_pattern) if p.is_file()]
            if matches:
                matches.sort(key=lambda p: _version_tuple(str(p)) or (0,), reverse=True)
                resolved_bin = str(matches[0])
        expanded = [resolved_bin if x == "{binary}" else expand_path_str(x) for x in cmd]
        if not expanded[0] or (not Path(expanded[0]).is_file() and not shutil.which(expanded[0])):
            return UpdateItem(provider="local-targets", name=name, status="not-covered", detail="Binary absent")
        vres = runner(expanded, timeout=20)
        cur = extract_version_line(vres.stdout, vres.stderr)
        latest, err = release_fetcher(repo, timeout=20)
        if err or not latest:
            return UpdateItem(
                provider="local-targets",
                name=name,
                status="failed",
                current=cur,
                detail=f"GitHub release check failed: {err}",
            )
        if is_newer_version(cur, latest):
            return UpdateItem(
                provider="local-targets",
                name=name,
                status="available",
                current=cur,
                available=latest,
                detail=f"Report-only: https://github.com/{repo}/releases/latest",
            )
        return UpdateItem(provider="local-targets", name=name, status="up-to-date", current=cur, available=latest)
    return UpdateItem(
        provider="local-targets", name=name, status="failed", detail=f"Unsupported local_target kind: {kind!r}"
    )


def run_github_releases_provider(
    config: dict[str, Any],
    runner: Any = run_hidden,
    release_fetcher: Any = fetch_github_latest_tag,
) -> list[UpdateItem]:
    tools = config.get("tools") or []
    items: list[UpdateItem] = []
    for entry in tools:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name", "tool"))
        raw_cmd = entry.get("version_command")
        repo = entry.get("github_repo")
        if isinstance(raw_cmd, str):
            cmd = raw_cmd.split()
        elif isinstance(raw_cmd, list) and all(isinstance(x, str) for x in raw_cmd):
            cmd = raw_cmd
        else:
            items.append(
                UpdateItem(provider="github-releases", name=name, status="failed", detail="Invalid version_command")
            )
            continue
        if not isinstance(repo, str):
            items.append(
                UpdateItem(provider="github-releases", name=name, status="failed", detail="Missing github_repo")
            )
            continue
        expanded = [expand_path_str(x) for x in cmd]
        vres = runner(expanded, timeout=20)
        cur = extract_version_line(vres.stdout, vres.stderr)
        latest, err = release_fetcher(repo, timeout=20)
        if err or not latest:
            items.append(UpdateItem(provider="github-releases", name=name, status="failed", current=cur, detail=err))
        elif is_newer_version(cur, latest):
            items.append(
                UpdateItem(
                    provider="github-releases",
                    name=name,
                    status="available",
                    current=cur,
                    available=latest,
                    detail=f"Report-only: https://github.com/{repo}/releases/latest",
                )
            )
        else:
            items.append(
                UpdateItem(provider="github-releases", name=name, status="up-to-date", current=cur, available=latest)
            )
    return items


def run_report_only_provider(
    provider: str,
    *,
    log_dir: Path,
    runner: Any = run_hidden,
) -> list[UpdateItem]:
    if provider == "agy-plugins":
        agy_exe = shutil.which("agy")
        if not agy_exe:
            return []
        res = runner([agy_exe, "plugin", "list", "--json"], timeout=20)
        if res.returncode != 0:
            return [
                UpdateItem(
                    provider="agy-plugins",
                    name="agy-plugins",
                    status="failed",
                    detail=f"agy plugin list exit {res.returncode}",
                )
            ]
        try:
            data = json.loads(res.stdout or "[]")
            count = len(data) if isinstance(data, list) else 0
        except json.JSONDecodeError as exc:
            return [UpdateItem(provider="agy-plugins", name="agy-plugins", status="parse-error", detail=str(exc))]
        return [
            UpdateItem(
                provider="agy-plugins",
                name="agy-plugins",
                status="up-to-date",
                current=f"{count} installed",
                detail="Report-only (agy plugin CLI has no update subcommand)",
            )
        ]
    if provider == "pip-outdated":
        py = os.environ.get("SKILLS_PYTHON") or sys.executable
        res = runner([py, "-m", "pip", "list", "--outdated", "--format=json"], timeout=60)
        if res.returncode != 0:
            return [
                UpdateItem(
                    provider="pip-outdated",
                    name="skills-python",
                    status="failed",
                    detail=f"pip list exit {res.returncode}",
                )
            ]
        try:
            rows = json.loads(res.stdout or "[]")
        except json.JSONDecodeError as exc:
            return [UpdateItem(provider="pip-outdated", name="skills-python", status="parse-error", detail=str(exc))]
        lf = write_item_log(log_dir, "pip-outdated", "skills_python", json.dumps(rows, indent=2))
        return [
            UpdateItem(
                provider="pip-outdated",
                name="skills-python",
                status="up-to-date",
                current=f"{len(rows)} outdated (report-only)",
                detail="Report-only to preserve venv dependency pins",
                log_file=lf,
            )
        ]
    if provider == "nvm":
        nvm_exe = shutil.which("nvm")
        if not nvm_exe:
            return []
        res = runner([nvm_exe, "list"], timeout=15)
        active = next((line.strip() for line in res.stdout.splitlines() if "*" in line), "")
        return [
            UpdateItem(
                provider="nvm",
                name="node",
                status="up-to-date",
                current=active,
                detail="Report-only (never auto-switch Node runtime)",
            )
        ]
    return []


def run_wsl_provider(
    *,
    apply: bool,
    elevated: bool,
    timeout: int,
    config: dict[str, Any],
    log_dir: Path,
    runner: Any = run_hidden,
) -> list[UpdateItem]:
    wsl_exe = shutil.which("wsl")
    if not wsl_exe:
        return [UpdateItem(provider="wsl", name="wsl", status="not-covered", detail="wsl not found")]
    update_cfg = config.get("update_tools") or {}
    do_apt = bool(update_cfg.get("wsl_apt", False))
    do_kernel = bool(update_cfg.get("wsl_update", False))
    items: list[UpdateItem] = []
    if do_kernel:
        if not apply:
            items.append(
                UpdateItem(provider="wsl", name="wsl-kernel", status="available", detail="wsl --update (opt-in)")
            )
        elif not elevated:
            items.append(
                UpdateItem(
                    provider="wsl", name="wsl-kernel", status="requires-elevation", suggested_command="wsl --update"
                )
            )
        else:
            res = runner([wsl_exe, "--update"], timeout=timeout)
            lf = write_item_log(log_dir, "wsl", "kernel", res.combined)
            items.append(
                UpdateItem(
                    provider="wsl",
                    name="wsl-kernel",
                    status="updated" if res.returncode == 0 else "failed",
                    log_file=lf,
                    elapsed=res.elapsed,
                )
            )
    if do_apt:
        distros_raw = runner([wsl_exe, "--list", "--quiet"], timeout=15).stdout.replace("\x00", "")
        distros = [
            d.strip()
            for d in distros_raw.splitlines()
            if d.strip() and not d.strip().lower().startswith("docker-desktop")
        ]
        for distro in distros:
            if not apply:
                items.append(
                    UpdateItem(
                        provider="wsl", name=f"wsl:{distro}", status="available", detail="apt-get upgrade (opt-in)"
                    )
                )
            else:
                res = runner(
                    [
                        wsl_exe,
                        "-d",
                        distro,
                        "-u",
                        "root",
                        "--",
                        "sh",
                        "-lc",
                        (
                            "DEBIAN_FRONTEND=noninteractive apt-get update && "
                            "DEBIAN_FRONTEND=noninteractive apt-get upgrade -y"
                        ),
                    ],
                    timeout=max(timeout, 300),
                )
                lf = write_item_log(log_dir, "wsl", distro, res.combined)
                items.append(
                    UpdateItem(
                        provider="wsl",
                        name=f"wsl:{distro}",
                        status="updated" if res.returncode == 0 else "failed",
                        log_file=lf,
                        elapsed=res.elapsed,
                    )
                )
    return items or [
        UpdateItem(
            provider="wsl",
            name="wsl",
            status="skipped-disabled",
            detail="Opt-in disabled (wsl_apt=false, wsl_update=false)",
        )
    ]


def run_post_hooks(
    config: dict[str, Any],
    items: list[UpdateItem],
    *,
    log_dir: Path,
    runner: Any = run_hidden,
) -> list[PostHookResult]:
    update_cfg = config.get("update_tools") or {}
    hooks = update_cfg.get("post_hooks") or []
    results: list[PostHookResult] = []
    git_updated = any(i.provider == "git-skills" and i.status == "updated" for i in items)
    for hook in hooks:
        if not isinstance(hook, dict):
            continue
        name = str(hook.get("name", "post-hook"))
        trigger = str(hook.get("when", "always"))
        cmd = hook.get("command")
        if trigger == "git-skills-updated" and not git_updated:
            results.append(PostHookResult(name=name, trigger=trigger, status="skipped", detail="No git-skills updated"))
            continue
        if not isinstance(cmd, list) or not cmd or not all(isinstance(x, str) for x in cmd):
            results.append(
                PostHookResult(
                    name=name, trigger=trigger, status="failed", returncode=1, detail="Invalid hook command array"
                )
            )
            continue
        expanded = [expand_path_str(x) for x in cmd]
        report_only = bool(hook.get("report_only", False))
        res = runner(expanded, timeout=120)
        lf = write_item_log(log_dir, "post-hook", name, res.combined)
        if res.returncode == 0:
            status = "ok"
        elif res.timed_out:
            status = "timeout"
        elif report_only:
            status = "warn"
        else:
            status = "failed"
        results.append(
            PostHookResult(
                name=name,
                trigger=trigger,
                status=status,
                returncode=res.returncode,
                detail="" if res.returncode == 0 else f"exit {res.returncode}",
                log_file=lf,
                elapsed=res.elapsed,
            )
        )
    return results


def compute_exit_code(items: list[UpdateItem], post_hooks: list[PostHookResult], *, fatal: bool = False) -> int:
    if fatal:
        return 1
    if any(item.status in PARTIAL_STATUSES for item in items):
        return 2
    if any(hook.status in ("failed", "timeout") for hook in post_hooks):
        return 2
    return 0


def orchestrate(
    *,
    apply: bool,
    providers: list[str],
    workers: int,
    timeout: int,
    global_timeout: int,
    config: dict[str, Any],
    log_dir: Path,
    elevated: bool | None = None,
    ancestors: set[str] | None = None,
    runner: Any = run_hidden,
    sleeper: Any = time.sleep,
    release_fetcher: Any = fetch_github_latest_tag,
    running_procs_fn: Any = list_running_process_names,
) -> dict[str, Any]:
    started_utc = utc_now_iso()
    started_mono = time.monotonic()
    log_dir.mkdir(parents=True, exist_ok=True)
    is_admin = is_elevated() if elevated is None else elevated
    host_ancestors = get_ancestor_process_names() if ancestors is None else ancestors
    worker_count = max(workers, MIN_WORKERS)
    selected = set(providers)
    update_cfg = config.get("update_tools") or {}
    local_targets = [t for t in (update_cfg.get("local_targets") or []) if isinstance(t, dict)]
    msi_local_targets = [t for t in local_targets if t.get("uses_msi")]
    parallel_local_targets = [t for t in local_targets if not t.get("uses_msi")]

    all_items: list[UpdateItem] = []
    repo_locks: dict[str, threading.Lock] = {}
    locks_guard = threading.Lock()

    def lane_1_installers() -> list[UpdateItem]:
        lane_items: list[UpdateItem] = []
        if "winget" in selected:
            lane_items.extend(
                run_winget_provider(
                    apply=apply,
                    elevated=is_admin,
                    timeout=timeout,
                    config=config,
                    ancestors=host_ancestors,
                    log_dir=log_dir,
                    runner=runner,
                    sleeper=sleeper,
                )
            )
        if "choco" in selected:
            lane_items.extend(
                run_choco_provider(
                    apply=apply,
                    elevated=is_admin,
                    timeout=timeout,
                    config=config,
                    log_dir=log_dir,
                    runner=runner,
                    sleeper=sleeper,
                )
            )
        if "local-targets" in selected:
            for target in msi_local_targets:
                lane_items.append(
                    run_local_target(
                        target,
                        apply=apply,
                        timeout=timeout,
                        log_dir=log_dir,
                        runner=runner,
                        release_fetcher=release_fetcher,
                    )
                )
        return lane_items

    tasks: list[tuple[str, Any]] = []
    if selected & {"winget", "choco"} or ("local-targets" in selected and msi_local_targets):
        tasks.append(("lane-1-installers", lane_1_installers))
    if "git-skills" in selected:
        repos = discover_git_skill_repos(config, runner=runner)
        for repo in repos:
            tasks.append(
                (
                    f"git:{repo.name}",
                    lambda r=repo: [
                        _update_single_git_repo(
                            r,
                            apply=apply,
                            timeout=timeout,
                            repo_locks=repo_locks,
                            locks_guard=locks_guard,
                            log_dir=log_dir,
                            runner=runner,
                        )
                    ],
                )
            )
    if "agent-clis" in selected:
        standalone_clis = ("agy", "cursor-agent", "ai-memory")
        if "claude-plugins" not in selected:
            standalone_clis = ("claude", *standalone_clis)
        for cli in standalone_clis:
            tasks.append(
                (
                    f"cli:{cli}",
                    lambda c=cli: [
                        item
                        for item in [
                            run_agent_cli_single(
                                c,
                                apply=apply,
                                timeout=timeout,
                                config=config,
                                ancestors=host_ancestors,
                                log_dir=log_dir,
                                runner=runner,
                                release_fetcher=release_fetcher,
                            )
                        ]
                        if item is not None
                    ],
                )
            )
    if "claude-plugins" in selected:

        def claude_serial_lane() -> list[UpdateItem]:
            lane_items: list[UpdateItem] = []
            if "agent-clis" in selected:
                cli_item = run_agent_cli_single(
                    "claude",
                    apply=apply,
                    timeout=timeout,
                    config=config,
                    ancestors=host_ancestors,
                    log_dir=log_dir,
                    runner=runner,
                    release_fetcher=release_fetcher,
                )
                if cli_item is not None:
                    lane_items.append(cli_item)
            lane_items.extend(
                run_claude_plugins_provider(
                    apply=apply,
                    timeout=timeout,
                    config=config,
                    log_dir=log_dir,
                    runner=runner,
                    running_procs_fn=running_procs_fn,
                )
            )
            return lane_items

        tasks.append(("claude-lane", claude_serial_lane))
    if "cli-managers" in selected:
        tasks.append(
            (
                "cli-managers",
                lambda: run_cli_managers_provider(apply=apply, timeout=timeout, log_dir=log_dir, runner=runner),
            )
        )
    if "npm-global" in selected:
        tasks.append(
            (
                "npm-global",
                lambda: run_npm_global_provider(
                    apply=apply,
                    elevated=is_admin,
                    timeout=timeout,
                    ancestors=host_ancestors,
                    config=config,
                    log_dir=log_dir,
                    runner=runner,
                ),
            )
        )
    if "ide-extensions" in selected:
        tasks.append(
            (
                "ide-extensions",
                lambda: run_ide_extensions_provider(
                    apply=apply, timeout=timeout, config=config, log_dir=log_dir, runner=runner
                ),
            )
        )
    if "local-targets" in selected:
        for target in parallel_local_targets:
            tasks.append(
                (
                    f"local:{target.get('name', 'target')}",
                    lambda t=target: [
                        run_local_target(
                            t,
                            apply=apply,
                            timeout=timeout,
                            log_dir=log_dir,
                            runner=runner,
                            release_fetcher=release_fetcher,
                        )
                    ],
                )
            )
    if "github-releases" in selected and (config.get("tools") or []):
        tasks.append(
            (
                "github-releases",
                lambda: run_github_releases_provider(config, runner=runner, release_fetcher=release_fetcher),
            )
        )
    for ro in ("agy-plugins", "pip-outdated", "nvm"):
        if ro in selected:
            tasks.append((ro, lambda p=ro: run_report_only_provider(p, log_dir=log_dir, runner=runner)))
    if "wsl" in selected:
        tasks.append(
            (
                "wsl",
                lambda: run_wsl_provider(
                    apply=apply, elevated=is_admin, timeout=timeout, config=config, log_dir=log_dir, runner=runner
                ),
            )
        )

    with ThreadPoolExecutor(max_workers=worker_count) as pool:
        future_map = {pool.submit(fn): label for label, fn in tasks}
        try:
            for future in as_completed(future_map, timeout=global_timeout):
                label = future_map[future]
                try:
                    res_items = future.result()
                    all_items.extend(res_items)
                except Exception as exc:
                    all_items.append(
                        UpdateItem(provider=label.split(":", 1)[0], name=label, status="failed", detail=str(exc))
                    )
        except TimeoutError:
            for future, label in future_map.items():
                if not future.done():
                    all_items.append(
                        UpdateItem(
                            provider=label.split(":", 1)[0],
                            name=label,
                            status="timeout",
                            detail=f"Exceeded global timeout ({global_timeout}s)",
                        )
                    )

    post_hooks = run_post_hooks(config, all_items, log_dir=log_dir, runner=runner) if apply else []
    counts: dict[str, int] = {}
    for item in all_items:
        counts[item.status] = counts.get(item.status, 0) + 1
    exit_code = compute_exit_code(all_items, post_hooks)
    payload = {
        "schema_version": SCHEMA_VERSION,
        "started_utc": started_utc,
        "finished_utc": utc_now_iso(),
        "elapsed_seconds": round(time.monotonic() - started_mono, 2),
        "mode": "apply" if apply else "check",
        "elevated": is_admin,
        "workers": worker_count,
        "exit_code": exit_code,
        "counts": counts,
        "items": [asdict(i) for i in all_items],
        "post_hooks": [asdict(h) for h in post_hooks],
        "log_dir": str(log_dir),
    }
    (log_dir / "run.json").write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return payload


def format_human_summary(payload: dict[str, Any]) -> str:
    lines: list[str] = []
    mode_label = "APPLY" if payload["mode"] == "apply" else "CHECK (dry-run)"
    lines.append(
        f"Maintenance Update [{mode_label}] | elevated={payload['elevated']} | workers={payload['workers']} | "
        f"elapsed={payload['elapsed_seconds']}s | exit={payload['exit_code']}"
    )
    counts = payload.get("counts") or {}
    if counts:
        summary_parts = [f"{k}={v}" for k, v in sorted(counts.items())]
        lines.append("Counts: " + ", ".join(summary_parts))
    lines.append("")
    lines.append(f"{'PROVIDER':<16} {'ITEM':<34} {'STATUS':<23} {'VERSION':<28} DETAIL")
    lines.append("-" * 120)
    for item in sorted(payload.get("items") or [], key=lambda x: (x["provider"], x["name"])):
        ver = (
            f"{item['current']} -> {item['available']}"
            if item.get("available") and item.get("current")
            else (item.get("current") or item.get("available") or "-")
        )
        row = (
            f"{item['provider']:<16} {item['name'][:33]:<34} "
            f"{item['status']:<23} {ver[:27]:<28} {item.get('detail', '')}"
        )
        lines.append(row)
    hooks = payload.get("post_hooks") or []
    if hooks:
        lines.append("")
        lines.append("Post-hooks:")
        for hook in hooks:
            lines.append(f"  - {hook['name']} ({hook['trigger']}): {hook['status']} {hook.get('detail', '')}".rstrip())
    elev_cmds = [i["suggested_command"] for i in payload.get("items") or [] if i.get("suggested_command")]
    if elev_cmds:
        lines.append("")
        lines.append("Suggested follow-up commands:")
        for cmd in dict.fromkeys(elev_cmds):
            lines.append(f"  {cmd}")
    lines.append("")
    lines.append(f"Log directory: {payload['log_dir']}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Parallel headless machine update routine for maintenance skill.")
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--check", action="store_true", help="Dry-run discovery across enabled providers (default)."
    )
    mode_group.add_argument("--apply", action="store_true", help="Execute upgrades across enabled providers.")
    parser.add_argument("--workers", type=int, default=DEFAULT_WORKERS, help="Parallel worker threads (minimum 3).")
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT, help="Per-item timeout in seconds.")
    parser.add_argument(
        "--global-timeout", type=int, default=DEFAULT_GLOBAL_TIMEOUT, help="Whole-run timeout in seconds."
    )
    parser.add_argument("--only", type=str, default="", help="Comma-separated list of providers to run.")
    parser.add_argument("--exclude", type=str, default="", help="Comma-separated list of providers to skip.")
    parser.add_argument("--config", type=Path, default=None, help="Path to maintenance.json.")
    parser.add_argument("--log-dir", type=Path, default=None, help="Directory for run logs.")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit structured JSON output.")
    parser.add_argument("--winget-worker", type=Path, default=None, help=argparse.SUPPRESS)
    return parser


def resolve_providers(only: str, exclude: str, config: dict[str, Any]) -> list[str]:
    if only.strip():
        chosen = [p.strip() for p in only.split(",") if p.strip()]
        invalid = [p for p in chosen if p not in ALL_PROVIDERS]
        if invalid:
            raise ValueError(f"Unknown providers: {', '.join(invalid)}")
    else:
        update_cfg = config.get("update_tools") or {}
        chosen = list(DEFAULT_PROVIDERS)
        if update_cfg.get("wsl_apt") or update_cfg.get("wsl_update"):
            chosen.append("wsl")
    skip = {p.strip() for p in exclude.split(",") if p.strip()}
    update_cfg = config.get("update_tools") or {}
    skip.update(str(p).strip() for p in (update_cfg.get("disabled_providers") or []))
    return [p for p in chosen if p not in skip]


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.winget_worker is not None:
        return run_winget_worker_mode(args.winget_worker)
    try:
        config = load_config(args.config)
        providers = resolve_providers(args.only, args.exclude, config)
        if not providers:
            raise ValueError("No providers selected")
        log_dir = resolve_log_dir(config, args.log_dir)
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    payload = orchestrate(
        apply=bool(args.apply),
        providers=providers,
        workers=args.workers,
        timeout=args.timeout,
        global_timeout=args.global_timeout,
        config=config,
        log_dir=log_dir,
    )
    if args.as_json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        print(format_human_summary(payload))
    return int(payload["exit_code"])


if __name__ == "__main__":
    raise SystemExit(main())
