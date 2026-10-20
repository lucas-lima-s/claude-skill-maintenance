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
DENYCORE_JSON = SCRIPTS / "denycore.json"

HAS_PWSH = shutil.which("pwsh") is not None
HAS_WINDOWS_POWERSHELL = shutil.which("powershell") is not None
WINDOWS = sys.platform == "win32"

needs_pwsh = pytest.mark.skipif(not HAS_PWSH, reason="pwsh is not installed")
needs_windows = pytest.mark.skipif(not (HAS_PWSH and WINDOWS), reason="needs pwsh on Windows")

PRELUDE = """$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$data = Get-Content -Raw -LiteralPath $env:CLEANUP_TEST_DATA -Encoding UTF8 | ConvertFrom-Json
. (Join-Path $env:CLEANUP_SCRIPTS 'denycore.ps1')
"""

PARSE_COMMAND = (
    "$t=$null;$e=$null;"
    "[void][System.Management.Automation.Language.Parser]::ParseFile("
    "(Resolve-Path -LiteralPath $env:PARSE_TARGET),[ref]$t,[ref]$e);"
    "if($e.Count){$e|ForEach-Object{$_.Message};exit 1}"
)


def run_ps(workdir: Path, body: str, data: dict) -> dict:
    workdir.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex
    data_file = workdir / f"data_{token}.json"
    data_file.write_text(json.dumps(data), encoding="utf-8")
    script = workdir / f"run_{token}.ps1"
    script.write_text(PRELUDE + body, encoding="utf-8")
    env = {**os.environ, "CLEANUP_TEST_DATA": str(data_file), "CLEANUP_SCRIPTS": str(SCRIPTS)}
    result = subprocess.run(
        ["pwsh", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script)],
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


def short_path(path: Path) -> str | None:
    buffer = ctypes.create_unicode_buffer(1024)
    length = ctypes.windll.kernel32.GetShortPathNameW(str(path), buffer, len(buffer))
    if length == 0 or length >= len(buffer):
        return None
    return buffer.value


@pytest.mark.parametrize("name", ["denycore.ps1", "plan.ps1"])
@needs_pwsh
def test_script_parses_under_pwsh(name):
    env = {**os.environ, "PARSE_TARGET": str(SCRIPTS / name)}
    result = subprocess.run(
        ["pwsh", "-NoProfile", "-Command", PARSE_COMMAND], capture_output=True, text=True, env=env, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("name", ["denycore.ps1", "plan.ps1"])
@pytest.mark.skipif(not (HAS_WINDOWS_POWERSHELL and WINDOWS), reason="Windows PowerShell 5.1 is not available")
def test_script_parses_under_windows_powershell(name):
    env = {**os.environ, "PARSE_TARGET": str(SCRIPTS / name)}
    result = subprocess.run(
        ["powershell", "-NoProfile", "-Command", PARSE_COMMAND], capture_output=True, text=True, env=env, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_denycore_json_is_placeholder_only_and_complete():
    data = json.loads(DENYCORE_JSON.read_text(encoding="utf-8"))
    assert data["version"] == 1
    ids = {entry["id"] for entry in data["protected"]}
    assert {"windows-installer", "package-cache", "windows-apps", "system-root", "profile-root"} <= ids
    for entry in data["protected"]:
        assert entry["scope"] in {"root", "tree"}
        assert entry["path"].startswith("%"), entry
        assert not re.search(r"[A-Za-z]:[\\/]", entry["path"]), entry
    names = set(data["secret_names"])
    expected = {".ssh", ".aws", ".env", ".env.*", "*.pem", "*.key", "*.p12", "credentials*"}
    assert expected <= names
    assert set(data["allow_unc"]) == set()
    assert any(name.startswith("Login Data") for name in names)
    assert any(name.startswith("Cookies") for name in names)


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    base = tmp_path_factory.mktemp("core").resolve()
    fixtures = base / "fx"
    for relative in (
        "protected",
        "external",
        "scan",
        "dot",
        "foo",
        "foobar",
        "disposable",
        "work",
        "Long Directory Name",
    ):
        (fixtures / relative).mkdir(parents=True)
    (fixtures / "protected" / "canary.txt").write_text("canary", encoding="utf-8")
    (fixtures / "external" / "canary.txt").write_text("canary", encoding="utf-8")
    (fixtures / "dot" / "canary.txt").write_text("canary", encoding="utf-8")
    (fixtures / "foo.txt").write_text("x", encoding="utf-8")
    (fixtures / "disposable" / "x.txt").write_text("x", encoding="utf-8")
    (fixtures / "Long Directory Name" / "x.txt").write_text("x", encoding="utf-8")
    junction = fixtures / "scan" / "jlink"
    symlink = fixtures / "scan" / "slink"
    return {
        "base": base,
        "fx": fixtures,
        "work": base / "work",
        "junction": junction if make_junction(junction, fixtures / "external") else None,
        "symlink": symlink if make_symlink(symlink, fixtures / "external") else None,
    }


def build_cases(world: dict) -> dict[str, dict]:
    fx: Path = world["fx"]
    home = Path(os.environ["USERPROFILE"])
    system_root = Path(os.environ["SystemRoot"])
    program_data = Path(os.environ["ProgramData"])
    program_files = Path(os.environ.get("ProgramW6432") or os.environ["ProgramFiles"])
    drive = fx.drive

    def case(path: str, *extra: str) -> dict:
        return {"path": path, "extra": list(extra)}

    cases = {
        "other_profile": case(str(home.parent / "zz_other_account" / "Documents")),
        "other_profile_root": case(str(home.parent / "zz_other_account")),
        "profile_root": case(str(home)),
        "profile_root_forward_upper": case(str(home).replace("\\", "/").upper()),
        "profile_root_trailing": case(str(home) + "\\"),
        "profiles_dir": case(str(home.parent)),
        "system_root": case(str(system_root / "System32" / "drivers")),
        "system_root_dotdot": case(f"{system_root}\\..\\{system_root.name}\\System32"),
        "windows_installer": case(str(system_root / "Installer" / "{ABC}" / "x.msi")),
        "package_cache": case(str(program_data / "Package Cache" / "{GUID}")),
        "package_cache_lower": case(str(program_data / "package cache" / "x").lower()),
        "windows_apps": case(str(program_files / "WindowsApps" / "Vendor.App")),
        "secret_ssh": case(str(fx / "secrets" / ".ssh" / "id_x")),
        "secret_aws": case(str(fx / "secrets" / ".aws" / "config")),
        "secret_login_data": case(str(fx / "secrets" / "User Data" / "Default" / "Login Data")),
        "secret_cookies": case(str(fx / "secrets" / "Network" / "Cookies")),
        "secret_env": case(str(fx / "secrets" / "proj" / ".env")),
        "secret_env_dotted": case(str(fx / "secrets" / "proj" / ".env.production")),
        "secret_pem": case(str(fx / "secrets" / "server.pem")),
        "secret_key": case(str(fx / "secrets" / "server.KEY")),
        "secret_p12": case(str(fx / "secrets" / "bundle.p12")),
        "secret_credentials": case(str(fx / "secrets" / "credentials.json")),
        "secret_git_credentials": case(str(fx / "secrets" / ".git-credentials")),
        "secret_npmrc": case(str(fx / "secrets" / ".npmrc")),
        "secret_pypirc": case(str(fx / "secrets" / ".pypirc")),
        "secret_dot_credentials": case(str(fx / "secrets" / ".claude" / ".credentials.json")),
        "secret_docker_config": case(str(fx / "secrets" / ".docker" / "config.json")),
        "secret_docker_config_upper": case(str(fx / "secrets" / ".DOCKER" / "CONFIG.JSON")),
        "secret_kube": case(str(fx / "secrets" / ".kube" / "config")),
        "secret_azure": case(str(fx / "secrets" / ".azure" / "msal_token_cache.json")),
        "secret_gnupg": case(str(fx / "secrets" / ".gnupg" / "pubring.kbx")),
        "secret_netrc": case(str(fx / "secrets" / ".netrc")),
        "secret_gh_hosts": case(str(fx / "secrets" / "gh" / "hosts.yml")),
        "secret_token_file": case(str(fx / "secrets" / "api.token")),
        "secret_pfx": case(str(fx / "secrets" / "bundle.pfx")),
        "secret_kdbx": case(str(fx / "secrets" / "vault.kdbx")),
        "secret_id_rsa": case(str(fx / "secrets" / "id_rsa.pub")),
        "secret_id_ed25519": case(str(fx / "secrets" / "id_ed25519")),
        "lookalike_docker_other": case(str(fx / "work" / ".docker" / "daemon.json")),
        "lookalike_config_json": case(str(fx / "work" / "config.json")),
        "lookalike_tokens": case(str(fx / "work" / "tokens.txt")),
        "unc_share": case("\\\\fileserver\\share\\dir\\x"),
        "unc_forward": case("//fileserver/share/dir/x"),
        "unc_extended": case("\\\\?\\UNC\\fileserver\\share\\dir\\x"),
        "unc_server_only": case("\\\\fileserver"),
        "lookalike_environment": case(str(fx / "work" / "environment.txt")),
        "lookalike_keys": case(str(fx / "work" / "keyboard.keys")),
        "lookalike_monkey": case(str(fx / "work" / "monkey")),
        "drive_root": case(drive + "\\"),
        "drive_root_forward": case(drive.lower() + "/"),
        "drive_root_extended": case("\\\\?\\" + drive + "\\"),
        "drive_root_unused_letter": case("Z:\\"),
        "device_path": case("\\\\.\\PhysicalDrive0"),
        "alternate_stream": case(str(fx / "work" / "a.txt") + ":stream"),
        "relative_path": case("relative\\path"),
        "drive_relative": case(drive + "relative"),
        "empty_path": case(""),
        "wildcard": case(str(fx / "work") + "\\*"),
        "trailing_dot": case(str(fx / "dot") + "."),
        "trailing_space": case(str(fx / "dot") + " "),
        "dots_segment": case(str(fx / "a") + "\\...\\b"),
        "reserved_name": case(str(fx / "work" / "NUL")),
        "extra_equal": case(str(fx / "foo"), str(fx / "foo")),
        "extra_inside": case(str(fx / "foo" / "bar" / "baz"), str(fx / "foo")),
        "extra_sibling_prefix": case(str(fx / "foobar"), str(fx / "foo")),
        "extra_sibling_extension": case(str(fx / "foo.txt"), str(fx / "foo")),
        "extra_case": case(str(fx / "foo" / "x").lower(), str(fx / "foo").upper()),
        "extra_forward_slashes": case(str(fx / "foo" / "x"), str(fx / "foo").replace("\\", "/")),
        "extra_extended_prefix": case("\\\\?\\" + str(fx / "foo" / "x"), str(fx / "foo")),
        "extra_dotdot": case(f"{fx}\\scan\\..\\protected\\canary.txt", str(fx / "protected")),
        "extra_ancestor": case(str(fx), str(fx / "protected")),
        "extra_invalid": case(str(fx / "work" / "x"), "relative\\x"),
        "allowed_new": case(str(fx / "work" / "cache" / "new")),
        "allowed_existing": case(str(fx / "disposable")),
    }
    short_files = short_path(program_files)
    if short_files and short_files.lower() != str(program_files).lower():
        cases["short_name_system"] = case(f"{short_files}\\WindowsApps\\x")
    short_dir = short_path(fx / "Long Directory Name")
    if short_dir and short_dir.lower() != str(fx / "Long Directory Name").lower():
        cases["short_name_extra"] = case(short_dir + "\\x.txt", str(fx / "Long Directory Name"))
    if world["junction"]:
        cases["junction_item"] = case(str(world["junction"]))
        cases["junction_child"] = case(str(world["junction"] / "canary.txt"))
    if world["symlink"]:
        cases["symlink_item"] = case(str(world["symlink"]))
        cases["symlink_child"] = case(str(world["symlink"] / "canary.txt"))
    return cases


EXPECTED = {
    "other_profile": (True, "other-profile"),
    "other_profile_root": (True, "other-profile"),
    "profile_root": (True, "profile-root"),
    "profile_root_forward_upper": (True, "profile-root"),
    "profile_root_trailing": (True, "profile-root"),
    "profiles_dir": (True, "ancestor-of:*"),
    "system_root": (True, "system-root"),
    "system_root_dotdot": (True, "system-root"),
    "windows_installer": (True, "windows-installer"),
    "package_cache": (True, "package-cache"),
    "package_cache_lower": (True, "package-cache"),
    "windows_apps": (True, "windows-apps"),
    "secret_ssh": (True, "secret-shape"),
    "secret_aws": (True, "secret-shape"),
    "secret_login_data": (True, "secret-shape"),
    "secret_cookies": (True, "secret-shape"),
    "secret_env": (True, "secret-shape"),
    "secret_env_dotted": (True, "secret-shape"),
    "secret_pem": (True, "secret-shape"),
    "secret_key": (True, "secret-shape"),
    "secret_p12": (True, "secret-shape"),
    "secret_credentials": (True, "secret-shape"),
    "secret_git_credentials": (True, "secret-shape"),
    "secret_npmrc": (True, "secret-shape"),
    "secret_pypirc": (True, "secret-shape"),
    "secret_dot_credentials": (True, "secret-shape"),
    "secret_docker_config": (True, "secret-shape"),
    "secret_docker_config_upper": (True, "secret-shape"),
    "secret_kube": (True, "secret-shape"),
    "secret_azure": (True, "secret-shape"),
    "secret_gnupg": (True, "secret-shape"),
    "secret_netrc": (True, "secret-shape"),
    "secret_gh_hosts": (True, "secret-shape"),
    "secret_token_file": (True, "secret-shape"),
    "secret_pfx": (True, "secret-shape"),
    "secret_kdbx": (True, "secret-shape"),
    "secret_id_rsa": (True, "secret-shape"),
    "secret_id_ed25519": (True, "secret-shape"),
    "lookalike_docker_other": (False, ""),
    "lookalike_config_json": (False, ""),
    "lookalike_tokens": (False, ""),
    "unc_share": (True, "unc-not-allowed"),
    "unc_forward": (True, "unc-not-allowed"),
    "unc_extended": (True, "unc-not-allowed"),
    "unc_server_only": (True, "unc-not-allowed"),
    "lookalike_environment": (False, ""),
    "lookalike_keys": (False, ""),
    "lookalike_monkey": (False, ""),
    "drive_root": (True, "drive-root"),
    "drive_root_forward": (True, "drive-root"),
    "drive_root_extended": (True, "drive-root"),
    "drive_root_unused_letter": (True, "drive-root"),
    "device_path": (True, "device-path"),
    "alternate_stream": (True, "alternate-data-stream"),
    "relative_path": (True, "not-absolute"),
    "drive_relative": (True, "not-absolute"),
    "empty_path": (True, "empty-path"),
    "wildcard": (True, "invalid-characters"),
    "trailing_dot": (True, "trailing-dot-or-space"),
    "trailing_space": (True, "trailing-dot-or-space"),
    "dots_segment": (True, "trailing-dot-or-space"),
    "reserved_name": (True, "reserved-device-name"),
    "extra_equal": (True, "extra-deny"),
    "extra_inside": (True, "extra-deny"),
    "extra_sibling_prefix": (False, ""),
    "extra_sibling_extension": (False, ""),
    "extra_case": (True, "extra-deny"),
    "extra_forward_slashes": (True, "extra-deny"),
    "extra_extended_prefix": (True, "extra-deny"),
    "extra_dotdot": (True, "extra-deny"),
    "extra_ancestor": (True, "ancestor-of:extra-deny"),
    "extra_invalid": (True, "extra-deny-invalid"),
    "allowed_new": (False, ""),
    "allowed_existing": (False, ""),
    "short_name_system": (True, "windows-apps"),
    "short_name_extra": (True, "extra-deny"),
    "junction_item": (True, "reparse-point"),
    "junction_child": (True, "reparse-ancestor"),
    "symlink_item": (True, "reparse-point"),
    "symlink_child": (True, "reparse-ancestor"),
}

CASES_SCRIPT = """
$results = [ordered]@{}
foreach ($property in $data.cases.PSObject.Properties) {
    $case = $property.Value
    $verdict = Test-DenyPath -Path $case.path -ExtraDeny @($case.extra)
    $results[$property.Name] = [ordered]@{ denied = $verdict.Denied; reason = $verdict.Reason }
}
$results | ConvertTo-Json -Depth 4 -Compress
"""


@pytest.fixture(scope="module")
def verdicts(world):
    cases = build_cases(world)
    return run_ps(world["work"], CASES_SCRIPT, {"cases": cases})


@needs_windows
@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_deny_verdict_per_case(verdicts, name):
    if name not in verdicts:
        pytest.skip(f"{name} could not be built on this machine")
    denied, reason = EXPECTED[name]
    assert verdicts[name]["denied"] is denied, verdicts[name]
    actual = verdicts[name]["reason"] or ""
    if reason.endswith("*"):
        assert actual.startswith(reason[:-1]), verdicts[name]
    else:
        assert actual == reason, verdicts[name]


@needs_windows
def test_every_built_case_has_an_expectation(world, verdicts):
    assert set(build_cases(world)) <= set(EXPECTED)
    assert set(verdicts) == set(build_cases(world))


BOUNDARY_SCRIPT = """
$out = @()
foreach ($row in $data.rows) {
    $out += [ordered]@{ result = (Test-PathBoundaryPrefix -Path $row[0] -Prefix $row[1]) }
}
ConvertTo-Json -InputObject @($out) -Depth 3 -Compress
"""


@needs_windows
def test_boundary_prefix_only_matches_whole_segments(tmp_path):
    rows = [
        ["C:\\foo", "C:\\foo", True],
        ["C:\\foo\\bar", "C:\\foo", True],
        ["C:\\foobar", "C:\\foo", False],
        ["C:\\foo.txt", "C:\\foo", False],
        ["C:\\fo", "C:\\foo", False],
        ["c:/FOO/Bar", "C:\\foo\\", True],
        ["C:\\foo", "C:\\foo\\bar", False],
        ["C:\\anything", "C:\\", True],
        ["D:\\foo", "C:\\foo", False],
        ["\\\\srv\\share\\a", "\\\\srv\\share", True],
        ["\\\\srv\\share2\\a", "\\\\srv\\share", False],
        ["", "C:\\foo", False],
    ]
    result = run_ps(tmp_path, BOUNDARY_SCRIPT, {"rows": [[r[0], r[1]] for r in rows]})
    assert [item["result"] for item in result] == [r[2] for r in rows]


GUARDED_SCRIPT = """
$report = [ordered]@{}
foreach ($case in $data.cases) {
    $verdict = Test-DenyPath -Path $case.path -ExtraDeny @($case.extra)
    if (-not $verdict.Denied) { Remove-Item -LiteralPath $case.path -Recurse -Force }
    $report[$case.name] = $verdict.Denied
}
$report | ConvertTo-Json -Compress
"""


@needs_windows
def test_guarded_delete_never_touches_canaries(world):
    fx: Path = world["fx"]
    cases = [
        {"name": "dot", "path": str(fx / "dot") + ".", "extra": []},
        {"name": "dotdot", "path": f"{fx}\\scan\\..\\protected\\canary.txt", "extra": [str(fx / "protected")]},
        {"name": "protected_dir", "path": str(fx / "protected"), "extra": [str(fx / "protected")]},
    ]
    if world["junction"]:
        cases.append({"name": "junction", "path": str(world["junction"]), "extra": []})
        cases.append({"name": "junction_child", "path": str(world["junction"] / "canary.txt"), "extra": []})
    if world["symlink"]:
        cases.append({"name": "symlink", "path": str(world["symlink"]), "extra": []})
        cases.append({"name": "symlink_child", "path": str(world["symlink"] / "canary.txt"), "extra": []})
    cases.append({"name": "disposable", "path": str(fx / "disposable"), "extra": []})
    report = run_ps(world["work"], GUARDED_SCRIPT, {"cases": cases})
    assert report.pop("disposable") is False
    assert all(report.values()), report
    assert not (fx / "disposable").exists()
    for canary in (fx / "protected" / "canary.txt", fx / "external" / "canary.txt", fx / "dot" / "canary.txt"):
        assert canary.read_text(encoding="utf-8") == "canary"
    if world["junction"]:
        assert world["junction"].exists()
    if world["symlink"]:
        assert world["symlink"].exists()


CORE_OVERRIDE_SCRIPT = """
$out = [ordered]@{}
$script:DenyCorePath = $data.pruned
$out.pruned_profile = (Test-DenyPath -Path $data.profile).Reason
$out.pruned_system = (Test-DenyPath -Path $data.system).Reason
$out.pruned_package_cache = (Test-DenyPath -Path $data.package_cache).Reason
$out.pruned_secret = (Test-DenyPath -Path $data.secret).Reason
$out.pruned_allowed = (Test-DenyPath -Path $data.allowed).Denied
$script:DenyCorePath = $data.broken
$out.broken = (Test-DenyPath -Path $data.allowed).Reason
$script:DenyCorePath = $data.missing
$out.missing = (Test-DenyPath -Path $data.allowed).Reason
$script:DenyCorePath = $data.real
$out.extra_does_not_remove = (Test-DenyPath -Path $data.profile -ExtraDeny @($data.allowed)).Reason
$out.floor_ids = @($script:DenyFloorEntries | ForEach-Object { $_.id })
$out.floor_secrets = @($script:DenyFloorSecretNames)
$out | ConvertTo-Json -Depth 4 -Compress
"""


@needs_windows
def test_config_only_adds_and_never_removes_denials(world, tmp_path):
    pruned = tmp_path / "pruned.json"
    pruned.write_text('{"version": 1, "protected": [], "secret_names": []}', encoding="utf-8")
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    fx: Path = world["fx"]
    result = run_ps(
        world["work"],
        CORE_OVERRIDE_SCRIPT,
        {
            "pruned": str(pruned),
            "broken": str(broken),
            "missing": str(tmp_path / "absent.json"),
            "real": str(DENYCORE_JSON),
            "profile": os.environ["USERPROFILE"],
            "system": str(Path(os.environ["SystemRoot"]) / "System32"),
            "package_cache": str(Path(os.environ["ProgramData"]) / "Package Cache" / "x"),
            "secret": str(fx / "work" / ".ssh" / "id_x"),
            "allowed": str(fx / "work" / "cache"),
        },
    )
    assert result["pruned_profile"] == "profile-root"
    assert result["pruned_system"] == "system-root"
    assert result["pruned_package_cache"] == "package-cache"
    assert result["pruned_secret"] == "secret-shape"
    assert result["pruned_allowed"] is False
    assert result["broken"] == "denycore-invalid"
    assert result["missing"] == "denycore-invalid"
    assert result["extra_does_not_remove"] == "profile-root"
    data = json.loads(DENYCORE_JSON.read_text(encoding="utf-8"))
    json_ids = {entry["id"] for entry in data["protected"]}
    assert set(result["floor_ids"]) <= json_ids
    assert set(result["floor_secrets"]) <= set(data["secret_names"])


STATE_SCRIPT = """
$out = [ordered]@{}
$out.file = Get-PathState -Path $data.file
$out.directory = Get-PathState -Path $data.directory
$out.missing = Get-PathState -Path $data.missing
$out.under_file = Get-PathState -Path ($data.file + '\\child')
$out.under_missing = Get-PathState -Path ($data.missing + '\\a\\b')
$out.trailing_dot = Get-PathState -Path ($data.directory + '.')
$out.wildcard = Get-PathState -Path ($data.directory + '\\*')
$out.relative = Get-PathState -Path 'relative\\path'
$out.empty = Get-PathState -Path ''
$out.dotdot = Get-PathState -Path ($data.directory + '\\..\\' + $data.directory_name)
$original = $script:PathAttributeProvider
$script:PathAttributeProvider = { param($p) throw (New-Object System.UnauthorizedAccessException 'denied') }
$out.injected_denied = Get-PathState -Path $data.file
$script:PathAttributeProvider = { param($p) throw (New-Object System.IO.IOException 'locked') }
$out.injected_io = Get-PathState -Path $data.file
$script:PathAttributeProvider = { param($p) throw (New-Object System.IO.PathTooLongException 'long') }
$out.injected_long = Get-PathState -Path $data.file
$script:PathAttributeProvider = { param($p) throw (New-Object System.Security.SecurityException 'policy') }
$out.injected_security = Get-PathState -Path $data.file
$script:PathAttributeProvider = { param($p) throw (New-Object System.IO.FileNotFoundException 'gone') }
$out.injected_missing = Get-PathState -Path $data.file
$script:PathAttributeProvider = $original
$out.empty_dir = Get-DirectoryEmptyState -Path $data.empty_directory
$out.nonempty_dir = Get-DirectoryEmptyState -Path $data.directory
$out.file_as_dir = Get-DirectoryEmptyState -Path $data.file
$out.missing_dir = Get-DirectoryEmptyState -Path $data.missing
$originalProbe = $script:DirectoryProbe
$script:DirectoryProbe = { param($p) throw (New-Object System.UnauthorizedAccessException 'denied') }
$out.denied_dir = Get-DirectoryEmptyState -Path $data.empty_directory
$script:DirectoryProbe = { param($p) throw (New-Object System.IO.IOException 'io') }
$out.io_dir = Get-DirectoryEmptyState -Path $data.empty_directory
$script:DirectoryProbe = $originalProbe
$out | ConvertTo-Json -Depth 3 -Compress
"""


@needs_windows
def test_path_state_is_tri_valued_and_never_hides_denied(tmp_path):
    directory = tmp_path / "dir"
    directory.mkdir()
    (directory / "a.txt").write_text("a", encoding="utf-8")
    empty = tmp_path / "empty"
    empty.mkdir()
    file = tmp_path / "file.txt"
    file.write_text("x", encoding="utf-8")
    out = run_ps(
        tmp_path / "work",
        STATE_SCRIPT,
        {
            "file": str(file),
            "directory": str(directory),
            "directory_name": directory.name,
            "empty_directory": str(empty),
            "missing": str(tmp_path / "missing"),
        },
    )
    assert out["file"] == "present"
    assert out["directory"] == "present"
    assert out["missing"] == "absent"
    assert out["under_file"] == "absent"
    assert out["under_missing"] == "absent"
    assert out["trailing_dot"] == "unknown"
    assert out["wildcard"] == "unknown"
    assert out["relative"] == "unknown"
    assert out["empty"] == "unknown"
    assert out["dotdot"] == "present"
    assert out["injected_denied"] == "denied"
    assert out["injected_io"] == "unknown"
    assert out["injected_long"] == "unknown"
    assert out["injected_security"] == "unknown"
    assert out["injected_missing"] == "absent"
    assert out["empty_dir"] == "empty"
    assert out["nonempty_dir"] == "nonempty"
    assert out["file_as_dir"] == "unknown"
    assert out["missing_dir"] == "absent"
    assert out["denied_dir"] == "denied"
    assert out["io_dir"] == "unknown"
    for key in ("injected_denied", "injected_io", "injected_long", "injected_security", "denied_dir", "io_dir"):
        assert out[key] not in {"absent", "empty"}


@needs_windows
def test_state_reports_junction_as_present_without_following(world):
    if not world["junction"]:
        pytest.skip("cannot create a junction here")
    script = "(Get-PathState -Path $data.link) | ConvertTo-Json -Compress"
    assert run_ps(world["work"], script, {"link": str(world["junction"])}) == "present"


SECRET_FLOOR_MINIMUM = {
    ".ssh",
    ".aws",
    ".gnupg",
    ".kube",
    ".azure",
    ".netrc",
    ".npmrc",
    ".pypirc",
    ".git-credentials",
    ".docker\\config.json",
    "hosts.yml",
    ".credentials*",
    "credentials*",
    "Login Data*",
    "Cookies*",
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.kdbx",
    "*.token",
    "id_rsa*",
    "id_ed25519*",
    "id_ecdsa*",
    "id_dsa*",
    "*.ppk",
    ".pgpass",
    ".my.cnf",
    "*.p8",
    "*.jks",
    "*.keystore",
    ".vault-token",
    "credentials.env*",
    "credentials.json",
    "Login Data",
    "Cookies",
    "*.tfvars",
    "terraform.tfvars",
    "*.ovpn",
    "id_rsa",
    "id_ed25519",
    "secrets.json",
    "secrets.*.json",
    "service-account*.json",
    "wallet.dat",
}

FLOOR_SCRIPT = """
$core = Get-DenyCore
[ordered]@{
    floor = @($script:DenyFloorSecretNames)
    core = @($core.SecretNames)
} | ConvertTo-Json -Depth 3 -Compress
"""


@needs_windows
def test_embedded_secret_floor_is_exactly_the_minimum_union_and_json_is_a_superset(tmp_path):
    out = run_ps(tmp_path, FLOOR_SCRIPT, {})
    assert set(out["floor"]) == SECRET_FLOOR_MINIMUM
    assert len(out["floor"]) == len(set(out["floor"]))
    data = json.loads(DENYCORE_JSON.read_text(encoding="utf-8"))
    assert SECRET_FLOOR_MINIMUM <= set(data["secret_names"])
    assert set(out["core"]) == SECRET_FLOOR_MINIMUM | set(data["secret_names"])


@needs_windows
def test_json_cannot_remove_a_secret_floor_name(tmp_path):
    pruned = tmp_path / "pruned.json"
    pruned.write_text('{"version": 1, "protected": [], "secret_names": [], "allow_unc": []}', encoding="utf-8")
    script = "$script:DenyCorePath = $data.pruned\n" + FLOOR_SCRIPT
    out = run_ps(tmp_path / "work", script, {"pruned": str(pruned)})
    assert SECRET_FLOOR_MINIMUM <= set(out["core"])
