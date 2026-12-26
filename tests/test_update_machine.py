from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "update_machine.py"

_spec = importlib.util.spec_from_file_location("maintenance_update_machine", SCRIPT)
assert _spec is not None and _spec.loader is not None
um = importlib.util.module_from_spec(_spec)
sys.modules["maintenance_update_machine"] = um
_spec.loader.exec_module(um)


WINGET_SAMPLE = """\
   -
Name                  Id                       Version   Available Source
---------------------------------------------------------------------------
GitHub CLI            GitHub.cli               2.106.0   2.106.1   winget
Battle.net            Blizzard.BattleNet       Unknown   1.2.3     winget
Foo App               Vendor.Foo               1.0.0     2.0.0     winget
Foo App               Vendor.Foo               1.0.0     2.0.0     msstore
Truncated App         Vendor.LongName\u2026          1.0.0     1.1.0     winget
Unknown Ver App       Vendor.Mystery           Unknown   3.0.0     winget
6 upgrades available.
1 package(s) have pins that prevent upgrade.
"""

WINGET_PIN_SAMPLE = """\
Name       Id                 Version Source Pin type
-----------------------------------------------------
Battle.net Blizzard.BattleNet Unknown winget Blocking
"""


def test_parse_winget_upgrades_handles_columns_pins_duplicates_unknown_and_truncation():
    packages, warnings = um.parse_winget_upgrades(WINGET_SAMPLE)
    pins = um.parse_winget_pins(WINGET_PIN_SAMPLE)
    assert "blizzard.battlenet" in pins
    assert len(warnings) == 1
    assert "truncated" in warnings[0]["detail"].lower()
    ids_sources = [(p["id"], p["source"]) for p in packages]
    assert ("GitHub.cli", "winget") in ids_sources
    assert ("Vendor.Foo", "winget") in ids_sources
    assert ("Vendor.Foo", "msstore") in ids_sources
    mystery = next(p for p in packages if p["id"] == "Vendor.Mystery")
    assert mystery["unknown_version"] is True


def test_winget_provider_respects_pins_unknown_and_passes_source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(um.shutil, "which", lambda name: "winget.exe" if name == "winget" else None)
    calls: list[list[str]] = []

    def fake_runner(args: list[str], **kwargs: Any) -> um.CommandResult:
        calls.append(args)
        if args[1:3] == ["pin", "list"]:
            return um.CommandResult(0, WINGET_PIN_SAMPLE, "")
        if args[1] == "upgrade" and "--include-unknown" in args:
            return um.CommandResult(0, WINGET_SAMPLE, "")
        if args[1] == "upgrade" and "--id" in args:
            return um.CommandResult(0, "Successfully installed", "")
        if args[1] == "list":
            return um.CommandResult(0, "2.106.1\n2.0.0", "")
        return um.CommandResult(0, "", "")

    items = um.run_winget_provider(
        apply=True,
        elevated=True,
        timeout=30,
        config={},
        ancestors=set(),
        log_dir=tmp_path,
        runner=fake_runner,
        sleeper=lambda _: None,
    )
    by_name = {(i.name, i.status) for i in items}
    assert ("Blizzard.BattleNet", "skipped-pinned") in by_name
    assert ("Vendor.Mystery", "skipped-unknown-version") in by_name
    assert ("GitHub.cli", "updated") in by_name
    assert any(i.status == "parse-warning" for i in items)
    upgrade_calls = [c for c in calls if len(c) > 2 and c[1] == "upgrade" and "--id" in c]
    assert any("--source" in c and "msstore" in c for c in upgrade_calls)
    assert any("--source" in c and "winget" in c for c in upgrade_calls)


def test_parse_choco_outdated_and_legacy_kb_diagnosis(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    sample = (
        "Chocolatey v2.7.5\n"
        "postgresql18|18.7.2|18.7.3|false\n"
        "keepass|2.62.0|2.63.0|true\n"
        "bad|line|only\n"
        "bad pkg!|1.0|2.0|false\n"
    )
    pkgs, warnings = um.parse_choco_outdated(sample)
    assert len(pkgs) == 2
    assert pkgs[0]["id"] == "postgresql18" and pkgs[0]["pinned"] is False
    assert pkgs[1]["id"] == "keepass" and pkgs[1]["pinned"] is True
    assert len(warnings) == 2

    monkeypatch.setattr(um.shutil, "which", lambda name: "choco.exe" if name == "choco" else None)
    commands: list[list[str]] = []

    def fake_runner(args: list[str], **kwargs: Any) -> um.CommandResult:
        commands.append(args)
        if args[1] == "outdated":
            return um.CommandResult(0, sample, "")
        return um.CommandResult(1, "", "Unable to resolve dependency 'kb2919442' for KB2919355")

    items = um.run_choco_provider(
        apply=True,
        elevated=True,
        timeout=30,
        config={},
        log_dir=tmp_path,
        runner=fake_runner,
        sleeper=lambda _: None,
    )
    pg = next(i for i in items if i.name == "postgresql18")
    assert pg.status == "failed"
    assert "--ignore-dependencies" in pg.suggested_command
    assert not any("--ignore-dependencies" in c for c in commands)
    kp = next(i for i in items if i.name == "keepass")
    assert kp.status == "skipped-pinned"


def test_claude_plugins_json_validation_and_running_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(um.shutil, "which", lambda name: "claude.exe" if name == "claude" else None)

    invalid_items = um.run_claude_plugins_provider(
        apply=True,
        timeout=30,
        config={},
        log_dir=tmp_path,
        runner=lambda args, **kw: um.CommandResult(0, "{not-json", ""),
        running_procs_fn=lambda: set(),
    )
    assert invalid_items[0].status == "parse-error"

    valid_json = json.dumps(
        [
            {"id": "last30days@last30days-skill", "version": "4.6.0", "enabled": True, "scope": "user"},
            {"id": "codex@openai-codex", "version": "1.0.6", "enabled": False, "scope": "user"},
            {"id": "cc-plugin-privacy@builtin", "version": "unknown", "enabled": True, "scope": "user"},
        ]
    )
    blocked = um.run_claude_plugins_provider(
        apply=True,
        timeout=30,
        config={},
        log_dir=tmp_path,
        runner=lambda args, **kw: um.CommandResult(0, valid_json, ""),
        running_procs_fn=lambda: {"claude"},
    )
    assert {i.name: i.status for i in blocked} == {
        "last30days@last30days-skill": "blocked-in-use",
        "codex@openai-codex": "skipped-disabled",
    }


def test_concurrency_lane1_serial_while_other_lanes_parallel_and_msi_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(um.shutil, "which", lambda name: f"{name}.exe" if name in {"winget", "choco", "bun"} else None)
    events: list[tuple[str, str, float]] = []
    lock = threading.Lock()
    parallel_barrier = threading.Barrier(2, timeout=3.0)
    sleeps: list[int] = []

    def record(tag: str, phase: str) -> None:
        with lock:
            events.append((tag, phase, time.monotonic()))

    def fake_runner(args: list[str], **kwargs: Any) -> um.CommandResult:
        exe = Path(args[0]).stem.lower()
        if exe == "winget" and args[1] == "pin":
            return um.CommandResult(0, "", "")
        if exe == "winget" and "--include-unknown" in args:
            return um.CommandResult(
                0,
                "Name       Id           Version  Available  Source\n"
                "--------------------------------------------------\n"
                "Demo       Vendor.Demo  1.0      2.0        winget\n",
                "",
            )
        if exe == "winget" and args[1] == "upgrade":
            record("winget", "start")
            try:
                parallel_barrier.wait()
            except threading.BrokenBarrierError:
                pass
            time.sleep(0.05)
            record("winget", "end")
            return um.CommandResult(1618, "", "ERROR_INSTALL_ALREADY_RUNNING (1618)")
        if exe == "choco" and args[1] == "outdated":
            record("choco", "start")
            time.sleep(0.02)
            record("choco", "end")
            return um.CommandResult(0, "", "")
        if exe == "bun" and args[1] == "--version":
            return um.CommandResult(0, "1.4.2", "")
        if exe == "bun" and args[1] == "upgrade":
            record("bun", "start")
            try:
                parallel_barrier.wait()
            except threading.BrokenBarrierError:
                pass
            record("bun", "end")
            return um.CommandResult(0, "ok", "")
        return um.CommandResult(0, "", "")

    payload = um.orchestrate(
        apply=True,
        providers=["winget", "choco", "cli-managers"],
        workers=4,
        timeout=30,
        global_timeout=60,
        config={},
        log_dir=tmp_path,
        elevated=True,
        ancestors=set(),
        runner=fake_runner,
        sleeper=lambda sec: sleeps.append(sec),
    )
    winget_ends = [t for tag, ph, t in events if tag == "winget" and ph == "end"]
    choco_starts = [t for tag, ph, t in events if tag == "choco" and ph == "start"]
    assert winget_ends and choco_starts
    assert max(winget_ends) <= min(choco_starts)
    assert sleeps == list(um.MSI_RETRY_DELAYS)
    assert any(i["name"] == "Vendor.Demo" and i["status"] == "msi-busy" for i in payload["items"])
    assert payload["exit_code"] == 2


def test_git_deduplication_dirty_and_index_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    repo_dir = tmp_path / "real-repo"
    (repo_dir / ".git").mkdir(parents=True)
    skills_a = tmp_path / "root_a"
    skills_b = tmp_path / "root_b"
    skills_a.mkdir()
    skills_b.mkdir()
    (skills_a / "s1").mkdir()
    (skills_a / "s2").mkdir()
    (skills_b / "s3").mkdir()

    monkeypatch.setattr(um.os.path, "realpath", lambda p: str(repo_dir))
    monkeypatch.delenv("AGENT_WORKBENCH_ROOT", raising=False)
    monkeypatch.setattr(um.Path, "home", classmethod(lambda cls: tmp_path / "empty_home"))

    def rev_runner(args: list[str], **kw: Any) -> um.CommandResult:
        if "rev-parse" in args:
            return um.CommandResult(0, str(repo_dir), "")
        return um.CommandResult(0, "", "")

    repos = um.discover_git_skill_repos(
        {"update_tools": {"extra_skill_roots": [str(skills_a), str(skills_b)]}}, runner=rev_runner
    )
    assert repos == [repo_dir]

    repo_locks: dict[str, threading.Lock] = {}
    guard = threading.Lock()
    (repo_dir / ".git" / "index.lock").write_text("busy", encoding="utf-8")
    locked_item = um._update_single_git_repo(
        repo_dir, apply=True, timeout=30, repo_locks=repo_locks, locks_guard=guard, log_dir=tmp_path, runner=rev_runner
    )
    assert locked_item.status == "failed-lock"
    (repo_dir / ".git" / "index.lock").unlink()

    def dirty_runner(args: list[str], **kw: Any) -> um.CommandResult:
        if "status" in args:
            return um.CommandResult(0, " M file.py\n", "")
        return um.CommandResult(0, "", "")

    dirty_item = um._update_single_git_repo(
        repo_dir,
        apply=True,
        timeout=30,
        repo_locks=repo_locks,
        locks_guard=guard,
        log_dir=tmp_path,
        runner=dirty_runner,
    )
    assert dirty_item.status == "skipped-dirty"


def test_delegate_user_scope_refuses_non_elevated_and_cleans_up_on_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    pkg = [{"id": "astral-sh.uv", "source": "winget", "version": "0.13.10", "available": "0.13.13"}]
    refused = um.delegate_winget_user_scope(pkg, timeout=10, elevated=False, log_dir=tmp_path)
    assert refused[0].status == "failed"
    assert "elevated" in refused[0].detail.lower()

    bad = [{"id": "bad;whoami", "source": "winget", "version": "1", "available": "2"}]
    with pytest.raises(ValueError):
        um.delegate_winget_user_scope(bad, timeout=10, elevated=True, log_dir=tmp_path)

    fake_appdata = tmp_path / "localappdata"
    fake_appdata.mkdir()
    monkeypatch.setenv("LOCALAPPDATA", str(fake_appdata))
    seen_envs: list[dict[str, str]] = []
    seen_cmds: list[str] = []
    ticks = {"count": 0}

    def fake_runner(args: list[str], **kw: Any) -> um.CommandResult:
        cmd_str = " ".join(args)
        seen_cmds.append(cmd_str)
        if kw.get("env"):
            seen_envs.append(kw["env"])
        if "Get-ScheduledTask" in cmd_str:
            ticks["count"] += 1
            if ticks["count"] >= 2:
                return um.CommandResult(0, "Ready", "")
            return um.CommandResult(0, "Running", "")
        return um.CommandResult(0, "", "")

    items = um.delegate_winget_user_scope(
        pkg, timeout=10, elevated=True, log_dir=tmp_path, runner=fake_runner, sleeper=lambda _: None
    )
    assert items[0].status == "failed"
    assert any("Unregister-ScheduledTask" in c for c in seen_cmds)
    assert any("--winget-worker" in e.get("MAINT_ARGS", "") for e in seen_envs)
    assert any(e.get("MAINT_TASK_NAME", "").startswith("MaintenanceUserWinget_") for e in seen_envs)
    leftovers = list((fake_appdata / "maintenance-updates").glob("delegation-*"))
    assert leftovers == []


def test_ai_memory_post_hook_failure_marks_partial_and_exit_code_2(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(um.shutil, "which", lambda name: "ai-memory.exe" if name == "ai-memory" else None)
    calls = {"ver": 0}

    def fake_runner(args: list[str], **kw: Any) -> um.CommandResult:
        if "--version" in args:
            calls["ver"] += 1
            return um.CommandResult(0, "ai-memory 3.5.1" if calls["ver"] == 1 else "ai-memory 3.6.0", "")
        if "upgrade" in args:
            return um.CommandResult(0, "upgraded", "")
        if "cursor_hooks.py" in " ".join(args):
            return um.CommandResult(1, "", "hook parse error")
        return um.CommandResult(0, "", "")

    cfg = {
        "ai_memory_data_dir": str(tmp_path / "aimem"),
        "update_tools": {"ai_memory_post_hook": ["python", "cursor_hooks.py", "--apply"]},
    }
    payload = um.orchestrate(
        apply=True,
        providers=["agent-clis"],
        workers=3,
        timeout=30,
        global_timeout=60,
        config=cfg,
        log_dir=tmp_path,
        elevated=False,
        ancestors=set(),
        runner=fake_runner,
        release_fetcher=lambda repo, timeout=20: ("v3.6.0", ""),
    )
    aim = next(i for i in payload["items"] if i["name"] == "ai-memory")
    assert aim["status"] == "partial"
    assert payload["exit_code"] == 2
    assert (tmp_path / "run.json").is_file()


def test_npm_non_writable_prefix_and_self_host_detection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(um.shutil, "which", lambda name: "npm.cmd" if name == "npm" else None)
    monkeypatch.setattr(um, "_is_dir_writable", lambda p: False)

    def fake_npm_runner(args: list[str], **kw: Any) -> um.CommandResult:
        if "prefix" in args:
            return um.CommandResult(0, str(tmp_path), "")
        if "outdated" in args:
            return um.CommandResult(
                1,
                json.dumps(
                    {
                        "@openai/codex": {"current": "0.172.0", "latest": "0.173.0"},
                        "corepack": {"current": "0.36.0", "latest": "0.37.0"},
                    }
                ),
                "",
            )
        return um.CommandResult(0, "", "")

    items = um.run_npm_global_provider(
        apply=True,
        elevated=False,
        timeout=30,
        ancestors={"codex"},
        config={},
        log_dir=tmp_path,
        runner=fake_npm_runner,
    )
    statuses = {i.name: i.status for i in items}
    assert statuses["@openai/codex"] == "skipped-self-host"
    assert statuses["corepack"] == "requires-elevation"

    table = {100: (50, "python"), 50: (10, "agy"), 10: (1, "orca"), 1: (0, "explorer")}
    ancestors = um.get_ancestor_process_names(pid=100, table=table)
    assert {"python", "agy", "orca"} <= ancestors
    assert um.is_agent_cli_self_host("agy", ancestors, set()) is True
    assert um.is_winget_id_self_host("Stably.Orca", ancestors, set()) is True


def test_idempotent_repeated_run_returns_exit_0(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(um.shutil, "which", lambda name: "choco.exe" if name == "choco" else None)
    state = {"upgraded": False}

    def fake_runner(args: list[str], **kw: Any) -> um.CommandResult:
        if args[1] == "outdated":
            return um.CommandResult(0, "" if state["upgraded"] else "caddy|2.11.8|2.11.9|false\n", "")
        if args[1] == "upgrade":
            state["upgraded"] = True
            return um.CommandResult(0, "upgraded", "")
        return um.CommandResult(0, "", "")

    first = um.orchestrate(
        apply=True,
        providers=["choco"],
        workers=3,
        timeout=30,
        global_timeout=60,
        config={},
        log_dir=tmp_path / "r1",
        elevated=True,
        ancestors=set(),
        runner=fake_runner,
    )
    second = um.orchestrate(
        apply=True,
        providers=["choco"],
        workers=3,
        timeout=30,
        global_timeout=60,
        config={},
        log_dir=tmp_path / "r2",
        elevated=True,
        ancestors=set(),
        runner=fake_runner,
    )
    assert first["exit_code"] == 0
    assert any(i["status"] == "updated" for i in first["items"])
    assert second["exit_code"] == 0
    assert all(i["status"] == "up-to-date" for i in second["items"])


def test_run_hidden_sets_headless_flags_and_public_files_have_no_personal_data(monkeypatch: pytest.MonkeyPatch):
    captured: dict[str, Any] = {}

    def fake_subproc_run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        captured.update(kwargs)
        return subprocess.CompletedProcess(args, 0, "ok", "")

    monkeypatch.setattr(um.subprocess, "run", fake_subproc_run)
    um.run_hidden(["echo", "hi"], timeout=10)
    assert captured["stdin"] is subprocess.DEVNULL
    if os.name == "nt":
        assert captured["creationflags"] == um.CREATE_NO_WINDOW

    for rel in ("scripts/update_machine.py", "config/maintenance.example.json", "references/update-tools.md"):
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert "last30days" not in text, rel
        assert "markitdown-mcp" not in text, rel
        assert "context7" not in text, rel
        assert "Battle.net" not in text, rel
        assert "C:\\Users\\" not in text, rel


def test_local_targets_uv_pip_fallback_and_binary_glob(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    fake_py = tmp_path / "venv" / "python.exe"
    fake_py.parent.mkdir(parents=True)
    fake_py.write_text("", encoding="utf-8")
    monkeypatch.setattr(um.shutil, "which", lambda name: "uv.exe" if name == "uv" else None)

    def fake_uv_runner(args: list[str], **kw: Any) -> um.CommandResult:
        if "-m" in args and "pip" in args:
            return um.CommandResult(1, "", "No module named pip")
        if args[0] == "uv.exe" and args[1:3] == ["pip", "list"]:
            return um.CommandResult(
                0, json.dumps([{"name": "demo-pkg", "version": "1.0.0", "latest_version": "1.1.0"}]), ""
            )
        if args[0] == "uv.exe" and args[1:3] == ["pip", "install"]:
            return um.CommandResult(0, "Installed demo-pkg==1.1.0", "")
        return um.CommandResult(0, "", "")

    item = um.run_local_target(
        {"name": "demo-venv", "kind": "pip-venv", "python": str(fake_py), "packages": ["demo-pkg"]},
        apply=True,
        timeout=30,
        log_dir=tmp_path,
        runner=fake_uv_runner,
    )
    assert item.status == "updated"

    for ver in ("v1.8.0", "v1.12.2", "v1.11.0"):
        b = tmp_path / "mcp" / ver / "tool.exe"
        b.parent.mkdir(parents=True)
        b.write_text("", encoding="utf-8")
    seen_cmd: list[str] = []

    def fake_bin_runner(args: list[str], **kw: Any) -> um.CommandResult:
        seen_cmd.extend(args)
        return um.CommandResult(0, "Version: 1.12.2", "")

    gh_item = um.run_local_target(
        {
            "name": "demo-gh",
            "kind": "github-release",
            "binary_glob": str(tmp_path / "mcp" / "v*" / "tool.exe"),
            "version_command": ["{binary}", "--version"],
            "github_repo": "owner/tool",
        },
        apply=False,
        timeout=30,
        log_dir=tmp_path,
        runner=fake_bin_runner,
        release_fetcher=lambda repo, timeout=20: ("v1.12.2", ""),
    )
    assert gh_item.status == "up-to-date"
    assert "v1.12.2" in seen_cmd[0]


def test_bun_psmodulepath_sanitization_auth_error_and_report_only_hook(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    cleaned = um._env_without_pwsh7_modules(
        {
            "PSMODULEPATH": os.pathsep.join(
                [
                    r"C:\Program Files\WindowsApps\Microsoft.PowerShell_7.7.0.0_x64__8wekyb3d8bbwe\Modules",
                    r"C:\Program Files\PowerShell\7\Modules",
                    r"C:\Windows\system32\WindowsPowerShell\v1.0\Modules",
                ]
            )
        }
    )
    assert "Microsoft.PowerShell_7" not in cleaned["PSMODULEPATH"]
    assert r"\PowerShell\7" not in cleaned["PSMODULEPATH"]
    assert "WindowsPowerShell" in cleaned["PSMODULEPATH"]

    monkeypatch.setattr(um.shutil, "which", lambda name: f"{name}.exe" if name == "cursor-agent" else None)

    def fake_auth_runner(args: list[str], **kw: Any) -> um.CommandResult:
        if "--version" in args:
            return um.CommandResult(0, "2026.11.22", "")
        return um.CommandResult(1, "", "Error: Update failed: [unauthenticated] Error")

    item = um.run_agent_cli_single(
        "cursor-agent",
        apply=True,
        timeout=20,
        config={},
        ancestors=set(),
        log_dir=tmp_path,
        runner=fake_auth_runner,
    )
    assert item is not None
    assert item.status == "failed"
    assert item.suggested_command == "cursor-agent login"

    hooks = um.run_post_hooks(
        {
            "update_tools": {
                "post_hooks": [
                    {
                        "name": "drift-check",
                        "when": "always",
                        "report_only": True,
                        "command": ["pwsh", "-File", "x.ps1"],
                    }
                ]
            }
        },
        [],
        log_dir=tmp_path,
        runner=lambda args, **kw: um.CommandResult(2, "drift", ""),
    )
    assert hooks[0].status == "warn"
    assert um.compute_exit_code([], hooks) == 0
