# ruff: noqa: E501
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "cleanup_helpers.ps1"

pytestmark = [
    pytest.mark.skipif(shutil.which("pwsh") is None, reason="pwsh is not installed"),
    pytest.mark.skipif(sys.platform != "win32", reason="needs Windows"),
]


def ps_quote(value: Path | str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def run_helper(body: str, prelude: str = "", env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["pwsh", "-NoProfile", "-Command", f". {ps_quote(SCRIPT)}; {prelude}{body}"],
        capture_output=True,
        text=True,
        check=False,
        cwd=str(ROOT),
        env={**os.environ, **(env or {})},
    )


ISOLATED_HELPERS = r"""
function Add-Approval([hashtable]$Item) {
    $defaults = @{ decision = 'approved'; decided_by = 'reviewer'; decided_utc = '2026-10-20T10:00:00.0000000Z'; evidence_state = 'ok' }
    foreach ($key in $defaults.Keys) { if (-not $Item.ContainsKey($key)) { $Item[$key] = $defaults[$key] } }
    $Item
}
function New-TestPlan {
    param($Path, $Items)
    $hashes = Get-CurrentProvenanceHashes -ConfigPath $cfgFile -CatalogPath $catFile
    New-CleanupPlan -Path $Path -Items @($Items | ForEach-Object { Add-Approval $_ }) -CodeSha256 $hashes.code -ConfigSha256 $hashes.config -CatalogSha256 $hashes.catalog -SyncRoots @() -Force
}
"""


def isolated(tmp_path: Path, **config) -> tuple[str, dict, Path]:
    support = tmp_path / "support"
    support.mkdir(exist_ok=True)
    config_file = support / "maintenance.json"
    catalog_file = support / "catalog.json"
    settings = {"require_execution_log": False, "in_use_guard": False, "catalog_path": str(catalog_file)}
    settings.update(config)
    config_file.write_text(json.dumps(settings), encoding="utf-8")
    entry = {
        "id": "c-any",
        "pattern": "%REPOS_ROOT%\\**",
        "type": "cache",
        "minAgeDays": 30,
        "exempt": True,
        "regenCost": "low",
        "ownerCheck": "process",
        "neverTouch": False,
        "lastVerified": date.today().isoformat(),
        "status": "verified",
        "notes": "test entry",
    }
    catalog_file.write_text(json.dumps({"schemaVersion": 1, "entries": [entry]}), encoding="utf-8")
    helpers_file = support / "helpers.ps1"
    helpers_file.write_text(ISOLATED_HELPERS, encoding="utf-8")
    prelude = (
        f"$cfgFile = {ps_quote(config_file)}; $catFile = {ps_quote(catalog_file)}; "
        "$script:MaintenanceConfigPath = $cfgFile; "
        "$script:UninstallProvider = { @() }; $script:ServiceProvider = { @() }; $script:ProcessProvider = { @() }; "
        f". {ps_quote(helpers_file)}; "
    )
    return prelude, {"SKILLS_REPOS_ROOT": str(tmp_path)}, catalog_file


def age(path: Path, days: int = 90) -> None:
    stamp = time.time() - days * 86400
    for dirpath, _dirnames, filenames in os.walk(path, topdown=False):
        for name in filenames:
            os.utime(os.path.join(dirpath, name), (stamp, stamp))
        os.utime(dirpath, (stamp, stamp))


def json_output(result: subprocess.CompletedProcess):
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout.strip().splitlines()[-1])


def test_helper_dot_sources_every_module():
    names = (
        "Test-DenyPath",
        "Get-PathState",
        "New-CleanupPlan",
        "Assert-PlanItemUnchanged",
        "Get-AllocatedSize",
        "Move-ToQuarantine",
        "Restore-Quarantine",
        "Get-PathLocker",
        "Invoke-SafeDelete",
    )
    quoted = ",".join(ps_quote(name) for name in names)
    result = run_helper(
        f"$missing = @({quoted} | Where-Object {{ -not (Get-Command $_ -ErrorAction SilentlyContinue) }}); "
        "ConvertTo-Json -InputObject $missing -Compress"
    )
    assert json_output(result) == []


def test_protected_paths_match_on_boundaries_and_globs(tmp_path):
    keep = tmp_path / "keep"
    config = tmp_path / "maintenance.json"
    config.write_text(
        json.dumps({"drives": ["C"], "protected_paths": [str(keep), str(tmp_path / "scratch_*"), "C:/Users/<other>"]}),
        encoding="utf-8",
    )
    paths = {
        "keep": str(keep),
        "inside": str(keep / "a" / "b.txt"),
        "sibling": str(tmp_path / "keeper"),
        "glob": str(tmp_path / "scratch_2026" / "x"),
        "glob_bare": str(tmp_path / "scratch"),
        "forward": str(keep).replace("\\", "/") + "/a",
        "placeholder": "C:/Users/<other>/x",
        "plain": str(tmp_path / "plain" / "file.txt"),
    }
    paths_file = tmp_path / "paths.json"
    paths_file.write_text(json.dumps(paths), encoding="utf-8")
    body = (
        f"Import-MaintenanceConfig -Path {ps_quote(config)} | Out-Null; "
        f"$paths = Get-Content -Raw -LiteralPath {ps_quote(paths_file)} | ConvertFrom-Json; "
        "$out = [ordered]@{}; "
        "foreach ($p in $paths.PSObject.Properties) { $out[$p.Name] = Test-ProtectedPath $p.Value }; "
        "ConvertTo-Json -InputObject $out -Compress"
    )
    assert json_output(run_helper(body)) == {
        "keep": True,
        "inside": True,
        "sibling": False,
        "glob": True,
        "glob_bare": False,
        "forward": True,
        "placeholder": True,
        "plain": False,
    }


def test_safe_delete_requires_a_plan_item_or_a_catalogued_exemption(tmp_path):
    prelude, env, catalog = isolated(tmp_path)
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "f.txt").write_text("x", encoding="utf-8")
    age(victim)
    result = run_helper(f"(Invoke-SafeDelete -Path {ps_quote(victim)}).Status", prelude, env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == "NO-PLAN"
    assert (victim / "f.txt").exists()
    result = run_helper(
        f"$r = Invoke-SafeDelete -Path {ps_quote(victim)} -Exempt; $r.Status + '|' + $r.Reason", prelude, env
    )
    assert result.stdout.strip() == "REFUSED|exempt-not-in-catalog"
    assert (victim / "f.txt").exists()
    exempt = f"-Exempt -CatalogId 'c-any' -CatalogPath {ps_quote(catalog)}"
    result = run_helper(f"(Invoke-SafeDelete -Path {ps_quote(victim)} {exempt}).Status", prelude, env)
    assert result.stdout.strip() == "removed"
    assert not victim.exists()


def test_safe_delete_follows_the_plan_and_refuses_drift_and_other_paths(tmp_path):
    first = tmp_path / "first"
    second = tmp_path / "second"
    other = tmp_path / "other"
    for folder in (first, second, other):
        folder.mkdir()
        (folder / "data.bin").write_bytes(b"x" * 64)
    plan_file = tmp_path / "plan.json"
    prelude, env, _catalog = isolated(tmp_path)
    items = (
        f"@(@{{ id = 'a'; path = {ps_quote(first)}; action = 'delete'; recovery = 'regenerable' }}, "
        f"@{{ id = 'b'; path = {ps_quote(second)}; action = 'delete'; recovery = 'regenerable' }})"
    )
    body = (
        f"$plan = New-TestPlan -Path {ps_quote(plan_file)} -Items {items}; "
        f"[IO.File]::WriteAllBytes({ps_quote(second / 'data.bin')}, [byte[]](1..200)); "
        "$results = [ordered]@{ "
        f"drift = (Invoke-SafeDelete -Path {ps_quote(second)} -Plan $plan -ItemId 'b'); "
        f"wrong_path = (Invoke-SafeDelete -Path {ps_quote(other)} -Plan $plan -ItemId 'a'); "
        f"no_item = (Invoke-SafeDelete -Path {ps_quote(first)} -Plan $plan); "
        f"unknown_item = (Invoke-SafeDelete -Path {ps_quote(first)} -Plan $plan -ItemId 'zzz'); "
        f"good = (Invoke-SafeDelete -Path {ps_quote(first)} -Plan $plan -ItemId 'a') }}; "
        "$summary = [ordered]@{}; "
        "foreach ($k in $results.Keys) { $summary[$k] = @($results[$k].Status, $results[$k].Reason) }; "
        "ConvertTo-Json -InputObject $summary -Compress"
    )
    summary = json_output(run_helper(body, prelude, env))
    assert summary["drift"][0] == "REFUSED"
    assert "size-changed" in summary["drift"][1]
    assert summary["wrong_path"][0] == "REFUSED"
    assert summary["no_item"] == ["REFUSED", "item-id-required"]
    assert summary["unknown_item"] == ["REFUSED", "item-not-in-plan"]
    assert summary["good"][0] == "removed"
    assert not first.exists()
    assert second.exists()
    assert other.exists()


def test_safe_delete_refuses_deny_core_paths_even_when_exempt(tmp_path):
    prelude, env, catalog = isolated(tmp_path)
    secret = tmp_path / ".ssh"
    secret.mkdir()
    (secret / "id_rsa").write_text("x", encoding="utf-8")
    repo_internal = tmp_path / "repo" / ".git"
    repo_internal.mkdir(parents=True)
    exempt = f"-Exempt -CatalogId 'c-any' -CatalogPath {ps_quote(catalog)}"
    body = (
        "$r = [ordered]@{ "
        f"secret = (Invoke-SafeDelete -Path {ps_quote(secret)} {exempt}).Reason; "
        f"git = (Invoke-SafeDelete -Path {ps_quote(repo_internal)} {exempt}).Status; "
        f"profile = (Invoke-SafeDelete -Path $env:USERPROFILE {exempt}).Reason; "
        f"system = (Invoke-SafeDelete -Path $env:SystemRoot {exempt}).Status }}; "
        "ConvertTo-Json -InputObject $r -Compress"
    )
    assert json_output(run_helper(body, prelude, env)) == {
        "secret": "secret-shape",
        "git": "PROTECTED",
        "profile": "profile-root",
        "system": "PROTECTED",
    }
    assert (secret / "id_rsa").exists()
    assert repo_internal.exists()


def test_safe_delete_reports_unverifiable_state_as_doubt_not_absent(tmp_path):
    prelude, env, catalog = isolated(tmp_path)
    body = (
        "$script:PathAttributeProvider = { param($p) throw [System.IO.IOException]::new('simulated') }; "
        f"(Invoke-SafeDelete -Path {ps_quote(tmp_path / 'ghost')} -Exempt -CatalogId 'c-any' -CatalogPath {ps_quote(catalog)}).Status"
    )
    result = run_helper(body, prelude, env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == "unknown"


def test_safe_delete_never_deletes_through_a_junction_inside_a_tree(tmp_path):
    prelude, env, catalog = isolated(tmp_path)
    target = tmp_path / "outside"
    target.mkdir()
    (target / "keep.txt").write_text("keep", encoding="utf-8")
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "own.txt").write_text("own", encoding="utf-8")
    created = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(tree / "link"), str(target)], capture_output=True, text=True, check=False
    )
    if created.returncode != 0:
        pytest.skip("cannot create a junction here")
    exempt = f"-Exempt -CatalogId 'c-any' -CatalogPath {ps_quote(catalog)}"
    refused = run_helper(
        f"$r = Invoke-SafeDelete -Path {ps_quote(tree)} {exempt}; $r.Status + '|' + $r.Reason", prelude, env
    )
    assert refused.returncode == 0, refused.stdout + refused.stderr
    assert refused.stdout.strip() == "REFUSED|links-not-unlinked"
    assert (tree / "own.txt").exists()
    assert (target / "keep.txt").read_text(encoding="utf-8") == "keep"
    plan_file = tmp_path / "plan.json"
    item = f"@{{ id = 'a'; path = {ps_quote(tree)}; action = 'delete'; recovery = 'regenerable'; rule = 'links-unlinked' }}"
    body = (
        f"$plan = New-TestPlan -Path {ps_quote(plan_file)} -Items @({item}); "
        f"(Invoke-SafeDelete -Path {ps_quote(tree)} -Plan $plan -ItemId 'a').Status"
    )
    result = run_helper(body, prelude, env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == "removed"
    assert not tree.exists()
    assert (target / "keep.txt").read_text(encoding="utf-8") == "keep"


def test_remove_empty_folders_only_lists_candidates_and_deletes_nothing(tmp_path):
    root = tmp_path / "sweep"
    (root / "a" / "b" / "c").mkdir(parents=True)
    (root / "keep" / "inner").mkdir(parents=True)
    (root / "keep" / "inner" / "f.txt").write_text("x", encoding="utf-8")
    (root / "repo" / ".git").mkdir(parents=True)
    result = run_helper(f"@(Remove-EmptyFolders -Root {ps_quote(root)} | ForEach-Object {{ $_.Path }}) -join '|'")
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == str(root / "a" / "b" / "c")
    assert (root / "a" / "b" / "c").exists()
    assert (root / "keep" / "inner" / "f.txt").exists()
    assert (root / "repo" / ".git").exists()


def test_remove_empty_folders_skips_a_missing_root_silently(tmp_path):
    result = run_helper(f"Remove-EmptyFolders -Root {ps_quote(tmp_path / 'nope')}")
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == ""


OWNER_CACHE_BODY = r"""
$base = $env:OWNER_CACHE_ROOT
$out = [ordered]@{}
$script:OwnerLocationCache['seeded-value'] = 'seeded-result'
$out.seeded = ConvertTo-OwnerLocation -Value 'seeded-value'
$script:ProgramOwnerCache = [pscustomobject]@{ Uninstall = @(); Service = @(); Process = @(); Failed = @() }
$script:ProgramOwnerBuiltUtc = [datetime]::UtcNow
$null = Get-ProgramOwnerSources
$out.kept_in_ttl = $script:OwnerLocationCache.ContainsKey('seeded-value')
$null = Get-ProgramOwnerSources -UninstallProvider { @() } -ServiceProvider { @() } -ProcessProvider { @() }
$out.cleared_on_rebuild = -not $script:OwnerLocationCache.ContainsKey('seeded-value')
$script:OwnerLocationCache['seeded-value'] = 'seeded-result'
$script:ProgramOwnerBuiltUtc = [datetime]::UtcNow.AddHours(-1)
$script:UninstallProvider = { @() }
$script:ServiceProvider = { @() }
$script:ProcessProvider = { @() }
$null = Get-ProgramOwnerSources
$out.cleared_after_ttl = -not $script:OwnerLocationCache.ContainsKey('seeded-value')
$script:UninstallProvider = $null
$script:ServiceProvider = $null
$script:ProcessProvider = $null
$target = Join-Path $base 'unverifiable-target'
$script:OwnerLocationCache[$target] = $null
$out.cached_null = (Test-ProgramOwnedPath -Path $target).Kind
$script:OwnerLocationCache = @{}
$entries = @(1..40 | ForEach-Object { [pscustomobject]@{ Name = "app$_"; InstallLocation = (Join-Path $base "programs\app$_") } })
$script:ProgramOwnerCache = [pscustomobject]@{ Uninstall = $entries; Service = @(); Process = @(); Failed = @() }
$script:ProgramOwnerBuiltUtc = [datetime]::UtcNow
$null = Get-DenyCore
$script:normalizations = 0
$original = ${function:ConvertTo-DenyPath}
${function:ConvertTo-DenyPath} = { param([string]$Path) $script:normalizations++; & $original -Path $Path }
$kinds = @(1..10 | ForEach-Object { [string](Test-ProgramOwnedPath -Path (Join-Path $base "data\item$_")) })
$owned = Test-ProgramOwnedPath -Path (Join-Path $base 'programs\app7\cache')
$out.normalizations = $script:normalizations
$out.unowned = @($kinds | Where-Object { $_ }).Count
$out.owned = '{0}|{1}' -f $owned.Kind, $owned.Name
ConvertTo-Json -InputObject $out -Compress
"""


def test_owner_location_cache_normalizes_each_value_once_and_resets_with_the_owner_sources(tmp_path):
    result = run_helper(OWNER_CACHE_BODY, env={"OWNER_CACHE_ROOT": str(tmp_path)})
    assert result.returncode == 0, result.stdout + result.stderr
    out = json.loads(result.stdout.strip().splitlines()[-1])
    assert out["seeded"] == "seeded-result"
    assert out["kept_in_ttl"] is True
    assert out["cleared_on_rebuild"] is True
    assert out["cleared_after_ttl"] is True
    assert out["cached_null"] == "unverifiable"
    assert out["unowned"] == 0
    assert out["owned"] == "uninstall|app7"
    assert out["normalizations"] <= 40 + 11


NEVER_TOUCH_BODY = r"""
$profileRoot = $env:USERPROFILE
$document = Get-CatalogDocument -CatalogPath (Join-Path (Split-Path -Parent $env:NEVER_TOUCH_SCRIPTS) 'config\catalog.json')
$out = [ordered]@{}
foreach ($relative in ($env:NEVER_TOUCH_PATHS -split '\|')) {
    $out[$relative] = [string](Get-NeverTouchRefusal -Document $document -ResolvedPath (Join-Path $profileRoot $relative))
}
ConvertTo-Json -InputObject $out -Compress
"""


def test_the_delete_helper_refuses_live_agent_tool_state_but_not_transcripts(tmp_path):
    expected = {
        ".claude/plugins/cache/market/plugin": "never-touch:agent-cli-plugins",
        ".claude/plugins": "never-touch:agent-cli-plugins",
        ".claude": "never-touch:agent-cli-plugins",
        ".claude/settings.local.json": "never-touch:agent-cli-settings",
        ".claude/sessions/4242.json": "never-touch:agent-cli-live-sessions",
        ".codex/auth.json": "never-touch:codex-auth",
        ".codex/config.toml": "never-touch:codex-config",
        ".codex/sqlite/state.db": "never-touch:codex-state-database",
        ".codex/.codex-global-state.json": "never-touch:codex-global-state",
        ".claude/projects/workspace/transcript.jsonl": "",
        ".codex/sessions/2026/10/01/rollout.jsonl": "",
        ".codex/.tmp": "",
        ".claude/cache/old.bin": "",
    }
    expected = {key.replace("/", "\\"): value for key, value in expected.items()}
    env = {
        "USERPROFILE": str(tmp_path),
        "NEVER_TOUCH_SCRIPTS": str(SCRIPT.parent),
        "NEVER_TOUCH_PATHS": "|".join(expected),
    }
    result = run_helper(NEVER_TOUCH_BODY, env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout.strip().splitlines()[-1]) == expected
