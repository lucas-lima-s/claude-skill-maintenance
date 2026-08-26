from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "cleanup_helpers.ps1"
CONFIG_EXAMPLE = ROOT / "config" / "maintenance.example.json"

pytestmark = pytest.mark.skipif(shutil.which("pwsh") is None, reason="pwsh is not installed")


def run_pwsh(command: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["pwsh", "-NoProfile", "-Command", command],
        capture_output=True,
        text=True,
        check=False,
        cwd=str(ROOT),
    )


def test_script_parses_without_errors():
    command = (
        "$t=$null;$e=$null;"
        "[void][System.Management.Automation.Language.Parser]::ParseFile("
        f"(Resolve-Path '{SCRIPT}'),[ref]$t,[ref]$e);"
        "if($e.Count){$e|ForEach-Object{$_.Message};exit 1}"
    )
    result = run_pwsh(command)
    assert result.returncode == 0, result.stdout + result.stderr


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
