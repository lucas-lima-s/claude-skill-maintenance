# ruff: noqa: E501
from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
DENYCORE_PS1 = SCRIPTS / "denycore.ps1"
DENYCORE_JSON = SCRIPTS / "denycore.json"

HAS_PWSH = shutil.which("pwsh") is not None
HAS_WINDOWS_POWERSHELL = shutil.which("powershell") is not None
WINDOWS = sys.platform == "win32"

SHELLS = [
    pytest.param(
        "pwsh",
        id="pwsh7",
        marks=pytest.mark.skipif(not (HAS_PWSH and WINDOWS), reason="needs pwsh on Windows"),
    ),
    pytest.param(
        "powershell",
        id="winps51",
        marks=pytest.mark.skipif(
            not (HAS_WINDOWS_POWERSHELL and WINDOWS), reason="Windows PowerShell 5.1 is not available"
        ),
    ),
]

needs_windows = pytest.mark.skipif(not (HAS_PWSH and WINDOWS), reason="needs pwsh on Windows")

PRELUDE = """$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$data = Get-Content -Raw -LiteralPath $env:TREE_TEST_DATA -Encoding UTF8 | ConvertFrom-Json
. (Join-Path $env:TREE_TEST_SCRIPTS 'denycore.ps1')
"""

PROFILE_PROJECTION = """
function Get-Projection {
    param($Profile)
    $newest = $null
    $oldest = $null
    if ($null -ne $Profile.NewestWriteUtc) { $newest = ([datetimeoffset]([datetime]$Profile.NewestWriteUtc)).ToUnixTimeSeconds() }
    if ($null -ne $Profile.OldestWriteUtc) { $oldest = ([datetimeoffset]([datetime]$Profile.OldestWriteUtc)).ToUnixTimeSeconds() }
    [ordered]@{
        reason          = [string]$Profile.Reason
        entries         = [int]$Profile.Entries
        files           = [int]$Profile.Files
        dirs            = [int]$Profile.Dirs
        bytes           = [long]$Profile.Bytes
        newest          = $newest
        oldest          = $oldest
        links           = [int]$Profile.LinksInside
        secret_shaped   = [int]$Profile.SecretShaped
        protected       = @($Profile.Protected)
        protected_count = [int]$Profile.ProtectedCount
        unverifiable    = [int]$Profile.Unverifiable
        truncated       = [bool]$Profile.Truncated
    }
}
"""

TREE_SCRIPT = (
    PROFILE_PROJECTION
    + """
$original = $script:TreeEntryProvider
if ($data.lock_suffix) {
    $script:TreeEntryProvider = {
        param($ProbeDirectory)
        if ($ProbeDirectory.EndsWith($data.lock_suffix)) { throw (New-Object System.UnauthorizedAccessException 'denied') }
        & $original $ProbeDirectory
    }
}
if ($data.ghost_suffix) {
    $script:TreeEntryProvider = {
        param($ProbeDirectory)
        $items = @(& $original $ProbeDirectory)
        if ($ProbeDirectory.EndsWith($data.ghost_suffix)) {
            $bad = New-Object psobject -Property @{ Name = 'ghost' }
            $bad | Add-Member -MemberType ScriptProperty -Name Attributes -Value { throw 'unreadable' }
            $items += $bad
        }
        $items
    }
}
$call = @{ Path = $data.root; ExtraDeny = @($data.extra) }
if ($data.max) { $call.MaxEntries = [int]$data.max }
$profile = Get-TreeProfile @call
(Get-Projection -Profile $profile) | ConvertTo-Json -Depth 4 -Compress
"""
)


def run_ps(shell: str, workdir: Path, body: str, data: dict) -> dict:
    workdir.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex
    data_file = workdir / f"data_{token}.json"
    data_file.write_text(json.dumps(data), encoding="utf-8")
    script = workdir / f"run_{token}.ps1"
    script.write_text(PRELUDE + body, encoding="utf-8")
    env = {**os.environ, "TREE_TEST_DATA": str(data_file), "TREE_TEST_SCRIPTS": str(SCRIPTS)}
    result = subprocess.run(
        [shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        cwd=str(ROOT),
        check=False,
        timeout=300,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout.strip().splitlines()[-1])


def make_junction(link: Path, target: Path) -> bool:
    created = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, text=True, check=False
    )
    return created.returncode == 0


def make_symlink(link: Path, target: Path) -> bool:
    try:
        os.symlink(target, link, target_is_directory=True)
    except OSError:
        return False
    return True


def write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def stamp(path: Path, seconds: int) -> None:
    os.utime(path, (seconds, seconds))


def unused_drive_letter() -> str:
    for letter in "QRSTUVWXYZ":
        if not os.path.exists(f"{letter}:\\"):
            return letter
    pytest.skip("no unused drive letter is available")


def relative_set(values: list[str]) -> set[str]:
    return {value.lower() for value in values}


T_BASE = 1_700_000_000
T_OLD = 1_600_000_000
T_NEW = 1_800_000_000


def build_main_tree(base: Path) -> Path:
    root = base / "tree"
    write(root / ".env", "abcd")
    write(root / "sub" / ".netrc", "abc")
    write(root / "id_ed25519", "abcde")
    write(root / "plain.txt", "0123456789")
    write(root / "guard" / "secret_note.txt", "1234567")
    write(root / "sub" / "deep" / "a.bin", "ab")
    (root / "emptydir").mkdir()
    for path in sorted(root.rglob("*"), key=lambda item: len(item.parts), reverse=True):
        stamp(path, T_BASE)
    stamp(root / ".env", T_OLD)
    stamp(root / "plain.txt", T_NEW)
    return root


@pytest.mark.parametrize("shell", SHELLS)
def test_tree_profile_counts_secret_shapes_and_protected_descendants(shell, tmp_path):
    root = build_main_tree(tmp_path)
    out = run_ps(shell, tmp_path / "work", TREE_SCRIPT, {"root": str(root), "extra": [str(root / "guard")]})
    assert out["reason"] == ""
    assert out["files"] == 6
    assert out["dirs"] == 4
    assert out["entries"] == 10
    assert out["bytes"] == 4 + 3 + 5 + 10 + 7 + 2
    assert out["oldest"] == T_OLD
    assert out["newest"] == T_NEW
    assert out["links"] == 0
    assert out["secret_shaped"] == 3
    assert relative_set(out["protected"]) == {
        ".env",
        "sub\\.netrc",
        "id_ed25519",
        "guard",
        "guard\\secret_note.txt",
    }
    assert out["protected_count"] == 5
    assert out["unverifiable"] == 0
    assert out["truncated"] is False
    for survivor in (root / ".env", root / "sub" / ".netrc", root / "guard" / "secret_note.txt"):
        assert survivor.exists()


@pytest.mark.parametrize("shell", SHELLS)
def test_tree_profile_without_extra_deny_only_reports_secret_shapes(shell, tmp_path):
    root = build_main_tree(tmp_path)
    out = run_ps(shell, tmp_path / "work", TREE_SCRIPT, {"root": str(root), "extra": []})
    assert relative_set(out["protected"]) == {".env", "sub\\.netrc", "id_ed25519"}
    assert out["protected_count"] == 3
    assert out["secret_shaped"] == 3


@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize("kind", ["junction", "symlink"])
def test_tree_profile_never_follows_links(shell, kind, tmp_path):
    root = tmp_path / "tree"
    external = tmp_path / "external"
    write(root / "a.txt", "abc")
    write(external / "canary.txt", "canary")
    write(external / "x" / "y.txt", "deep")
    link = root / "jlink"
    created = make_junction(link, external) if kind == "junction" else make_symlink(link, external)
    if not created:
        pytest.skip(f"cannot create a {kind} here")
    out = run_ps(shell, tmp_path / "work", TREE_SCRIPT, {"root": str(root), "extra": []})
    assert out["links"] == 1
    assert out["entries"] == 2
    assert out["files"] == 1
    assert out["dirs"] == 1
    assert out["bytes"] == 3
    assert out["protected"] == ["jlink"]
    assert out["protected_count"] == 1
    assert out["unverifiable"] == 0
    assert (external / "canary.txt").read_text(encoding="utf-8") == "canary"
    assert (external / "x" / "y.txt").exists()

    as_root = run_ps(shell, tmp_path / "work", TREE_SCRIPT, {"root": str(link), "extra": []})
    assert as_root["reason"] == "root-is-link"
    assert as_root["entries"] == 0
    assert as_root["unverifiable"] == 1
    assert as_root["links"] == 1


@pytest.mark.parametrize("shell", SHELLS)
def test_tree_profile_truncates_at_the_limit_and_says_so(shell, tmp_path):
    root = tmp_path / "tree"
    for index in range(10):
        write(root / f"f{index}.txt", "x")
    cut = run_ps(shell, tmp_path / "work", TREE_SCRIPT, {"root": str(root), "extra": [], "max": 3})
    assert cut["truncated"] is True
    assert cut["entries"] == 3
    one_short = run_ps(shell, tmp_path / "work", TREE_SCRIPT, {"root": str(root), "extra": [], "max": 9})
    assert one_short["truncated"] is True
    assert one_short["entries"] == 9
    exact = run_ps(shell, tmp_path / "work", TREE_SCRIPT, {"root": str(root), "extra": [], "max": 10})
    assert exact["truncated"] is False
    assert exact["entries"] == 10
    assert exact["files"] == 10


@pytest.mark.parametrize("shell", SHELLS)
def test_tree_profile_caps_the_protected_list_but_counts_everything(shell, tmp_path):
    root = tmp_path / "tree"
    for index in range(205):
        write(root / f".env.{index}", "x")
    out = run_ps(shell, tmp_path / "work", TREE_SCRIPT, {"root": str(root), "extra": []})
    assert out["files"] == 205
    assert out["protected_count"] == 205
    assert len(out["protected"]) == 200
    assert out["secret_shaped"] == 205


@pytest.mark.parametrize("shell", SHELLS)
def test_unreadable_directory_is_unverifiable_never_empty(shell, tmp_path):
    root = tmp_path / "tree"
    write(root / "locked" / "inner.txt", "inner")
    write(root / "ok" / "file.txt", "x")
    write(root / "top.txt", "x")
    out = run_ps(shell, tmp_path / "work", TREE_SCRIPT, {"root": str(root), "extra": [], "lock_suffix": "\\locked"})
    assert out["unverifiable"] == 1
    assert out["entries"] == 4
    assert out["files"] == 2
    assert out["dirs"] == 2
    assert out["reason"] == ""


@pytest.mark.parametrize("shell", SHELLS)
def test_unreadable_entry_metadata_is_unverifiable(shell, tmp_path):
    root = tmp_path / "tree"
    write(root / "ok" / "file.txt", "x")
    write(root / "top.txt", "x")
    out = run_ps(shell, tmp_path / "work", TREE_SCRIPT, {"root": str(root), "extra": [], "ghost_suffix": "\\ok"})
    assert out["unverifiable"] == 1
    assert out["entries"] == 4
    assert out["files"] == 2
    assert out["dirs"] == 1


@pytest.mark.parametrize("shell", SHELLS)
def test_unreadable_root_is_unverifiable(shell, tmp_path):
    root = tmp_path / "tree"
    write(root / "top.txt", "x")
    out = run_ps(shell, tmp_path / "work", TREE_SCRIPT, {"root": str(root), "extra": [], "lock_suffix": "\\tree"})
    assert out["unverifiable"] == 1
    assert out["entries"] == 0


@pytest.mark.parametrize("shell", SHELLS)
def test_tree_profile_root_edge_cases_report_a_reason_and_unverifiable(shell, tmp_path):
    write(tmp_path / "file.txt", "x")
    for target, reason in (
        (tmp_path / "missing", "absent"),
        (tmp_path / "file.txt", "not-a-directory"),
        ("relative\\path", "not-absolute"),
        (str(tmp_path) + "\\*", "invalid-characters"),
        ("\\\\fileserver\\share\\x", "unc-not-allowed"),
    ):
        out = run_ps(shell, tmp_path / "work", TREE_SCRIPT, {"root": str(target), "extra": []})
        assert out["reason"] == reason, (target, out)
        assert out["unverifiable"] == 1
        assert out["entries"] == 0


@needs_windows
def test_tree_profile_reads_metadata_only_even_when_files_are_exclusively_locked(tmp_path):
    root = tmp_path / "tree"
    canary = root / "locked.bin"
    write(canary, "canary-content")
    write(root / "other.txt", "abc")
    kernel32 = ctypes.windll.kernel32
    kernel32.CreateFileW.restype = ctypes.c_void_p
    kernel32.CreateFileW.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
    ]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel32.CreateFileW(str(canary), 0x80000000, 0, None, 3, 0x80, None)
    assert handle not in (None, ctypes.c_void_p(-1).value)
    try:
        with pytest.raises(OSError):
            canary.read_bytes()
        out = run_ps("pwsh", tmp_path / "work", TREE_SCRIPT, {"root": str(root), "extra": []})
    finally:
        kernel32.CloseHandle(handle)
    assert out["files"] == 2
    assert out["bytes"] == len("canary-content") + 3
    assert out["unverifiable"] == 0
    assert canary.read_text(encoding="utf-8") == "canary-content"


CONTENT_READERS = (
    "Get-Content",
    "ReadAll",
    "OpenRead",
    "OpenText",
    "StreamReader",
    "FileStream",
    "Get-FileHash",
    "Sha256",
    "Select-String",
    "[System.IO.File]::Open",
    "Remove-Item",
    "Set-Content",
    "Move-Item",
    "Copy-Item",
)


def function_body(text: str, name: str) -> str:
    match = re.search(rf"^function {re.escape(name)} \{{.*?^\}}$", text, flags=re.MULTILINE | re.DOTALL)
    assert match, name
    return match.group(0)


@pytest.mark.parametrize("name", ["Get-TreeProfile", "Get-DenyVerdict", "Test-SecretShape", "New-DenyContext"])
def test_tree_walk_functions_never_read_content_or_mutate(name):
    body = function_body(DENYCORE_PS1.read_text(encoding="utf-8"), name)
    for token in CONTENT_READERS:
        assert token.lower() not in body.lower(), (name, token)


def test_tree_walk_uses_metadata_enumeration_only():
    text = DENYCORE_PS1.read_text(encoding="utf-8")
    assert "GetFileSystemInfos" in text
    body = function_body(text, "Get-TreeProfile")
    assert "$script:TreeEntryProvider" in body


CORE_SCRIPT = """
$out = [ordered]@{}
$originalList = $script:ProfileListProvider
$originalSid = $script:CurrentSidProvider
$otherPath = $data.other

$script:ProfileListProvider = { throw 'registry unreadable' }
Reset-DenyCore
$core = Get-DenyCore
$out.fail_valid = [bool]$core.Valid
$out.fail_reason = [string]$core.Reason
$verdict = Test-DenyPath -Path $data.allowed
$out.fail_denied = [bool]$verdict.Denied
$out.fail_verdict_reason = [string]$verdict.Reason
$verdictOther = Test-DenyPath -Path $otherPath
$out.fail_other_denied = [bool]$verdictOther.Denied
$out.fail_other_reason = [string]$verdictOther.Reason
$profile = Get-TreeProfile -Path $data.allowed
$out.fail_tree_reason = [string]$profile.Reason
$out.fail_tree_unverifiable = [int]$profile.Unverifiable

$script:ProfileListProvider = { @() }
Reset-DenyCore
$out.empty_reason = [string](Test-DenyPath -Path $data.allowed).Reason

$script:ProfileListProvider = { @([pscustomobject]@{ Sid = 'S-1-5-18'; ImagePath = 'relative\\x' }) }
Reset-DenyCore
$out.invalid_path_reason = [string](Test-DenyPath -Path $data.allowed).Reason

$script:ProfileListProvider = { @([pscustomobject]@{ Sid = 'S-1-5-18'; ImagePath = '%UNDEFINED_VARIABLE_FOR_TEST%\\x' }) }
Reset-DenyCore
$out.unexpandable_reason = [string](Test-DenyPath -Path $data.allowed).Reason

$script:ProfileListProvider = $originalList
$script:CurrentSidProvider = { throw 'sid unreadable' }
Reset-DenyCore
$out.sid_reason = [string](Test-DenyPath -Path $data.allowed).Reason
$script:CurrentSidProvider = $originalSid

Reset-DenyCore
$out.healthy_denied = [bool](Test-DenyPath -Path $data.allowed).Denied
$script:ProfileListProvider = { throw 'registry unreadable again' }
$out.cached_denied = [bool](Test-DenyPath -Path $data.allowed).Denied
$refreshed = Test-DenyPath -Path $data.allowed -Refresh
$out.refresh_denied = [bool]$refreshed.Denied
$out.refresh_reason = [string]$refreshed.Reason
$script:ProfileListProvider = $originalList
$out.recovers_without_refresh = [bool](Test-DenyPath -Path $data.allowed).Denied
$out | ConvertTo-Json -Depth 4 -Compress
"""


@pytest.mark.parametrize("shell", SHELLS)
def test_profile_enumeration_failure_makes_the_core_incomplete_and_denies_everything(shell, tmp_path):
    allowed = tmp_path / "cache" / "item"
    other = tmp_path / "other" / "item"
    out = run_ps(shell, tmp_path / "work", CORE_SCRIPT, {"allowed": str(allowed), "other": str(other)})
    assert out["fail_valid"] is False
    assert out["fail_reason"] == "denycore-incomplete"
    assert out["fail_denied"] is True
    assert out["fail_verdict_reason"] == "denycore-incomplete"
    assert out["fail_other_denied"] is True
    assert out["fail_other_reason"] == "denycore-incomplete"
    assert out["fail_tree_reason"] == "denycore-incomplete"
    assert out["fail_tree_unverifiable"] == 1
    assert out["empty_reason"] == "denycore-incomplete"
    assert out["invalid_path_reason"] == "denycore-incomplete"
    assert out["unexpandable_reason"] == "denycore-incomplete"
    assert out["sid_reason"] == "denycore-incomplete"
    assert out["healthy_denied"] is False
    assert out["cached_denied"] is False
    assert out["refresh_denied"] is True
    assert out["refresh_reason"] == "denycore-incomplete"
    assert out["recovers_without_refresh"] is False


OTHER_VOLUME_SCRIPT = """
$systemRoot = $env:SystemRoot
$script:ProfileListProvider = {
    @(
        [pscustomobject]@{ Sid = 'S-1-5-18'; ImagePath = ($systemRoot + '\\ServiceProfiles\\LocalService') },
        [pscustomobject]@{ Sid = 'S-1-5-21-1-2-3-1001'; ImagePath = ($data.letter + ':\\Profiles\\acct') },
        [pscustomobject]@{ Sid = 'S-1-5-21-1-2-3-1002'; ImagePath = ($data.letter + ':\\Users\\' + $data.own_name) }
    )
}
Reset-DenyCore
$core = Get-DenyCore
$out = [ordered]@{ valid = [bool]$core.Valid }
$out.root = (Test-DenyPath -Path ($data.letter + ':\\Profiles\\acct')).Reason
$out.child = (Test-DenyPath -Path ($data.letter + ':\\Profiles\\acct\\Documents\\x.txt')).Reason
$out.same_name_other_volume = (Test-DenyPath -Path ($data.letter + ':\\Users\\' + $data.own_name + '\\Documents')).Reason
$out.unrelated = [bool](Test-DenyPath -Path ($data.letter + ':\\Profiles\\mine\\x.txt')).Denied
$out.local_service = (Test-DenyPath -Path ($systemRoot + '\\ServiceProfiles\\LocalService\\x')).Reason
$out | ConvertTo-Json -Depth 3 -Compress
"""


@pytest.mark.parametrize("shell", SHELLS)
def test_profile_of_another_account_on_another_volume_is_denied(shell, tmp_path):
    letter = unused_drive_letter()
    out = run_ps(
        shell,
        tmp_path / "work",
        OTHER_VOLUME_SCRIPT,
        {"letter": letter, "own_name": Path(os.environ["USERPROFILE"]).name},
    )
    assert out["valid"] is True
    assert out["root"] == "other-profile"
    assert out["child"] == "other-profile"
    assert out["same_name_other_volume"] == "other-profile"
    assert out["unrelated"] is False
    assert out["local_service"] == "other-profile"


CACHE_SCRIPT = """
$script:Now = [datetime]::SpecifyKind([datetime]'2030-01-01T00:00:00', [System.DateTimeKind]::Utc)
$script:DenyClock = { $script:Now }
$script:Calls = 0
$base = $script:ProfileListProvider
$script:ProfileListProvider = { $script:Calls++; & $base }
$out = [ordered]@{}
Reset-DenyCore
$null = Get-DenyCore
$out.first = $script:Calls
$script:Now = $script:Now.AddSeconds(299)
$null = Get-DenyCore
$out.at_299 = $script:Calls
$script:Now = $script:Now.AddSeconds(2)
$null = Get-DenyCore
$out.at_301 = $script:Calls
$null = Get-DenyCore -Refresh
$out.refresh = $script:Calls
$null = Test-DenyPath -Path $data.allowed -Refresh
$out.test_refresh = $script:Calls
$returned = Reset-DenyCore -Refresh
$out.reset_refresh = $script:Calls
$out.reset_refresh_valid = [bool]$returned.Valid
Reset-DenyCore
$out.reset_alone = $script:Calls
$null = Get-DenyCore
$out.after_reset = $script:Calls
$script:Now = $script:Now.AddSeconds(-10)
$null = Get-DenyCore
$out.clock_backwards = $script:Calls
$script:ProfileListProvider = { $script:Calls++; throw 'down' }
$script:Now = $script:Now.AddSeconds(400)
$invalid = Get-DenyCore
$out.invalid_reason = [string]$invalid.Reason
$null = Get-DenyCore
$out.invalid_not_cached = $script:Calls
$script:ProfileListProvider = $base
$out.recovered = [bool](Get-DenyCore).Valid
$out | ConvertTo-Json -Depth 3 -Compress
"""


@pytest.mark.parametrize("shell", SHELLS)
def test_core_cache_expires_after_300_seconds_and_supports_refresh(shell, tmp_path):
    out = run_ps(shell, tmp_path / "work", CACHE_SCRIPT, {"allowed": str(tmp_path / "x")})
    assert out["first"] == 1
    assert out["at_299"] == 1
    assert out["at_301"] == 2
    assert out["refresh"] == 3
    assert out["test_refresh"] == 4
    assert out["reset_refresh"] == 5
    assert out["reset_refresh_valid"] is True
    assert out["reset_alone"] == 5
    assert out["after_reset"] == 6
    assert out["clock_backwards"] == 7
    assert out["invalid_reason"] == "denycore-incomplete"
    assert out["invalid_not_cached"] == 9
    assert out["recovered"] is True


VERDICT_SCRIPT = """
$out = [ordered]@{}
foreach ($property in $data.cases.PSObject.Properties) {
    $verdict = Test-DenyPath -Path $property.Value
    $out[$property.Name] = [ordered]@{ denied = [bool]$verdict.Denied; reason = [string]$verdict.Reason }
}
$out | ConvertTo-Json -Depth 3 -Compress
"""


@pytest.mark.parametrize("shell", SHELLS)
def test_secret_shapes_are_denied_and_lookalikes_are_allowed(shell, tmp_path):
    base = tmp_path / "area"
    cases = {
        "git_credentials": str(base / ".git-credentials"),
        "npmrc": str(base / "home" / ".npmrc"),
        "claude_credentials": str(base / ".claude" / ".credentials.json"),
        "docker_config": str(base / ".docker" / "config.json"),
        "docker_config_nested": str(base / ".docker" / "config.json" / "x"),
        "pypirc": str(base / ".pypirc"),
        "netrc": str(base / ".netrc"),
        "gh_hosts": str(base / "gh" / "hosts.yml"),
        "kube": str(base / ".kube" / "config"),
        "azure": str(base / ".azure" / "x"),
        "gnupg": str(base / ".gnupg" / "x"),
        "token": str(base / "service.token"),
        "pfx": str(base / "cert.pfx"),
        "kdbx": str(base / "vault.kdbx"),
        "id_rsa": str(base / "id_rsa"),
        "id_ed25519": str(base / "id_ed25519.pub"),
        "docker_other": str(base / ".docker" / "daemon.json"),
        "config_alone": str(base / "config.json"),
        "tokens_txt": str(base / "tokens.txt"),
        "docker_inverted": str(base / "config.json" / ".docker"),
    }
    out = run_ps(shell, tmp_path / "work", VERDICT_SCRIPT, {"cases": cases})
    for name in (
        "git_credentials",
        "npmrc",
        "claude_credentials",
        "docker_config",
        "docker_config_nested",
        "pypirc",
        "netrc",
        "gh_hosts",
        "kube",
        "azure",
        "gnupg",
        "token",
        "pfx",
        "kdbx",
        "id_rsa",
        "id_ed25519",
    ):
        assert out[name] == {"denied": True, "reason": "secret-shape"}, name
    for name in ("docker_other", "config_alone", "tokens_txt", "docker_inverted"):
        assert out[name]["denied"] is False, name


UNC_DEFAULT_SCRIPT = """
$out = [ordered]@{}
foreach ($property in $data.cases.PSObject.Properties) {
    $verdict = Test-DenyPath -Path $property.Value
    $out[$property.Name] = [ordered]@{ denied = [bool]$verdict.Denied; reason = [string]$verdict.Reason; path = $verdict.Path }
}
$out | ConvertTo-Json -Depth 3 -Compress
"""


@pytest.mark.parametrize("shell", SHELLS)
def test_unc_paths_are_denied_by_default_without_touching_the_network(shell, tmp_path):
    cases = {
        "backslash": "\\\\fileserver\\share\\dir\\x",
        "forward": "//fileserver/share/dir/x",
        "extended": "\\\\?\\UNC\\fileserver\\share\\dir\\x",
        "share_root": "\\\\fileserver\\share",
        "server_only": "\\\\fileserver",
        "dotdot": "\\\\fileserver\\share\\a\\..\\b",
    }
    out = run_ps(shell, tmp_path / "work", UNC_DEFAULT_SCRIPT, {"cases": cases})
    for name, verdict in out.items():
        assert verdict["denied"] is True, name
        assert verdict["reason"] == "unc-not-allowed", name
        assert not verdict["path"], name


UNC_ALLOW_SCRIPT = """
$script:DenyCorePath = $data.config
Reset-DenyCore
$out = [ordered]@{}
foreach ($property in $data.cases.PSObject.Properties) {
    $extra = @()
    if ($property.Name -eq 'extra') { $extra = @($data.guard) }
    $verdict = Test-DenyPath -Path $property.Value -ExtraDeny $extra
    $out[$property.Name] = [ordered]@{ denied = [bool]$verdict.Denied; reason = [string]$verdict.Reason }
}
$out | ConvertTo-Json -Depth 3 -Compress
"""


def administrative_share(path: Path) -> str | None:
    resolved = path.resolve()
    drive = resolved.drive
    if len(drive) != 2 or drive[1] != ":":
        return None
    unc = "\\\\localhost\\" + drive[0] + "$" + str(resolved)[2:]
    return unc if os.path.isdir(unc) else None


@pytest.mark.parametrize("shell", SHELLS)
def test_unc_is_allowed_only_by_an_explicit_allow_unc_entry(shell, tmp_path):
    allowed_dir = tmp_path / "share_ok"
    other_dir = tmp_path / "share_other"
    allowed_dir.mkdir()
    other_dir.mkdir()
    allowed_unc = administrative_share(allowed_dir)
    other_unc = administrative_share(other_dir)
    if not allowed_unc or not other_unc:
        pytest.skip("the administrative share of the local drive is not reachable")
    config = json.loads(DENYCORE_JSON.read_text(encoding="utf-8"))
    config["allow_unc"] = ["\\\\localhost", 42, allowed_unc]
    config_file = tmp_path / "with_allow.json"
    config_file.write_text(json.dumps(config), encoding="utf-8")
    cases = {
        "allowed_root": allowed_unc,
        "allowed_child": allowed_unc + "\\a.txt",
        "allowed_forward": allowed_unc.replace("\\", "/") + "/b.txt",
        "allowed_extended": "\\\\?\\UNC\\" + allowed_unc[2:] + "\\c.txt",
        "extra": allowed_unc + "\\guard\\x",
        "secret": allowed_unc + "\\.env",
        "sibling": other_unc + "\\a.txt",
        "server_only_entry": "\\\\localhost\\" + str(tmp_path.resolve().drive)[0] + "$\\anything",
        "prefix_lookalike": allowed_unc + "_more\\a.txt",
        "other_server": "\\\\fileserver\\share\\x",
    }
    out = run_ps(
        shell,
        tmp_path / "work",
        UNC_ALLOW_SCRIPT,
        {"config": str(config_file), "cases": cases, "guard": allowed_unc + "\\guard"},
    )
    assert out["allowed_root"]["denied"] is False, out["allowed_root"]
    assert out["allowed_child"]["denied"] is False, out["allowed_child"]
    assert out["allowed_forward"]["denied"] is False, out["allowed_forward"]
    assert out["allowed_extended"]["denied"] is False, out["allowed_extended"]
    assert out["extra"] == {"denied": True, "reason": "extra-deny"}
    assert out["secret"] == {"denied": True, "reason": "secret-shape"}
    for name in ("sibling", "server_only_entry", "prefix_lookalike", "other_server"):
        assert out[name] == {"denied": True, "reason": "unc-not-allowed"}, name
