from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
SCRIPT = SCRIPTS / "cleanup_helpers.ps1"
CONFIG_EXAMPLE = ROOT / "config" / "maintenance.example.json"
ALL_SCRIPTS = sorted(SCRIPTS.glob("*.ps1"))
EXPECTED_SCRIPTS = {
    "cleanup_helpers.ps1",
    "denycore.ps1",
    "plan.ps1",
    "measure.ps1",
    "quarantine.ps1",
    "execution_log.ps1",
}

pytestmark = pytest.mark.skipif(shutil.which("pwsh") is None, reason="pwsh is not installed")
needs_windows = pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")


def run_pwsh(command: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["pwsh", "-NoProfile", "-Command", command],
        capture_output=True,
        text=True,
        check=False,
        cwd=str(ROOT),
    )


def test_every_script_is_covered_by_the_parse_gate():
    assert EXPECTED_SCRIPTS <= {path.name for path in ALL_SCRIPTS}


@pytest.mark.parametrize("script", ALL_SCRIPTS, ids=lambda path: path.name)
def test_script_parses_without_errors(script):
    command = (
        "$t=$null;$e=$null;"
        "[void][System.Management.Automation.Language.Parser]::ParseFile("
        f"(Resolve-Path '{script}'),[ref]$t,[ref]$e);"
        "if($e.Count){$e|ForEach-Object{$_.Message};exit 1}"
    )
    result = run_pwsh(command)
    assert result.returncode == 0, result.stdout + result.stderr


@needs_windows
def test_protected_path_is_config_driven():
    command = (
        f". '{SCRIPT}'; "
        f"Import-MaintenanceConfig -Path '{CONFIG_EXAMPLE}' | Out-Null; "
        "if ((Test-ProtectedPath 'C:/x/node_modules/y') -and "
        "-not (Test-ProtectedPath 'C:/x/Documents/report.docx')) "
        "{ exit 0 } else { exit 1 }"
    )
    result = run_pwsh(command)
    assert result.returncode == 0, result.stdout + result.stderr


@needs_windows
def test_missing_config_is_not_configured_and_never_loads_example(tmp_path):
    scripts_dir = tmp_path / "scripts"
    config_dir = tmp_path / "config"
    scripts_dir.mkdir()
    config_dir.mkdir()
    for script in ALL_SCRIPTS:
        shutil.copy(script, scripts_dir / script.name)
    shutil.copy(SCRIPTS / "denycore.json", scripts_dir / "denycore.json")
    shutil.copy(CONFIG_EXAMPLE, config_dir / CONFIG_EXAMPLE.name)
    copied = scripts_dir / SCRIPT.name
    command = (
        f". '{copied}'; "
        "$cfg = Import-MaintenanceConfig; "
        "if ($null -ne $cfg) { 'loaded'; exit 1 }; "
        "if (Test-MaintenanceConfigured) { 'configured'; exit 1 }; "
        "if (-not (Test-ProtectedPath 'C:/x/.git/config')) { 'baseline lost'; exit 1 }; "
        "exit 0"
    )
    result = run_pwsh(command)
    assert result.returncode == 0, result.stdout + result.stderr


def test_safe_delete_removes_junction_without_touching_target(tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    (target / "keep.txt").write_text("keep", encoding="utf-8")
    link = tmp_path / "link"
    try:
        created = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        pytest.skip("cmd is not available")
    if created.returncode != 0:
        pytest.skip("cannot create a junction here")
    command = f". '{SCRIPT}'; (Invoke-SafeDelete -Path '{link}' -Exempt).Status"
    result = run_pwsh(command)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == "link removed"
    assert not link.exists()
    assert (target / "keep.txt").read_text(encoding="utf-8") == "keep"
