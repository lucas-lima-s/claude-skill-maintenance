from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from test_projects_git import (
    ROOT,
    UNKNOWN_OID,
    FakeGh,
    Recorder,
    approval_for,
    build_safe_branches,
    classify,
    commit,
    delete_args,
    git,
    gp,
    local_plan_items,
    make_dangling_orphan,
    make_log,
    new_repo,
    plan_item,
    quiet_probes,
    run_cli,
    write_plan,
)

SCRIPTS = ROOT / "scripts"
PWSH = shutil.which("pwsh")
needs_pwsh = pytest.mark.skipif(PWSH is None, reason="PowerShell 7 is not installed")
CONFIRM = ["--confirmed-closed", "{repo}", "--confirmed-by", "the repository owner", "--window-seconds", "0"]


@pytest.fixture(autouse=True)
def isolated_git_environment(tmp_path_factory, monkeypatch):
    config = tmp_path_factory.mktemp("gitconfig") / "empty.gitconfig"
    config.write_text("", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Test Author")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "author@invalid.example")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "Test Author")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "author@invalid.example")


@pytest.fixture(autouse=True)
def neutral_probes(monkeypatch):
    monkeypatch.setattr(gp, "PROBES", quiet_probes())


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return new_repo(tmp_path / "repo")


@pytest.fixture
def cold_root(tmp_path: Path) -> Path:
    root = tmp_path / "cold"
    root.mkdir()
    return root


@pytest.fixture
def journal(tmp_path: Path):
    return gp.ExecutionJournal(make_log(tmp_path), "test-lot")


@pytest.fixture
def remote_pair(tmp_path: Path):
    origin = tmp_path / "origin.git"
    origin.mkdir()
    git(origin, "init", "-q", "--bare", "-b", "main")
    work = new_repo(tmp_path / "work")
    git(work, "remote", "add", "origin", str(origin))
    git(work, "push", "-q", "origin", "main")
    git(work, "switch", "-q", "-c", "feature/remote-one")
    commit(work, "remote-one.txt")
    git(work, "switch", "-q", "main")
    git(work, "merge", "-q", "--ff-only", "feature/remote-one")
    git(work, "push", "-q", "origin", "main", "feature/remote-one")
    return origin, work


def pwsh(script: Path, *args: str) -> str:
    assert PWSH is not None
    proc = subprocess.run(
        [PWSH, "-NoProfile", "-NonInteractive", "-File", str(script), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    return proc.stdout.strip()


def confirm_args(repo: Path) -> list[str]:
    return [part.replace("{repo}", str(repo)) for part in CONFIRM]


def log_lines(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def run_delete(repo: Path, cold_root: Path, tmp_path: Path, items: list[dict[str, Any]], *extra: str):
    plan_file = tmp_path / "plan.json"
    digest = write_plan(plan_file, items)
    log = make_log(tmp_path)
    args = delete_args(repo, cold_root, plan_file, digest, log, *extra)
    return plan_file, digest, log, args


@pytest.mark.parametrize("name", ["Main", "MAIN", "mAiN"])
def test_a_case_variant_of_main_is_never_classified_or_deleted(repo: Path, name: str):
    oid = git(repo, "rev-parse", "main")
    result = classify(repo, name, FakeGh())
    assert result["status"] == "pending" and result["never"] is True
    outcome = gp.delete_local_branch(repo, f"refs/heads/{name}", oid)
    assert outcome["ok"] is False
    assert git(repo, "rev-parse", "refs/heads/main") == oid
    assert git(repo, "for-each-ref", "--format=%(refname)", "refs/heads") == "refs/heads/main"


def test_a_case_variant_of_a_protected_name_is_refused_even_when_the_ref_exists(repo: Path):
    git(repo, "branch", "Dev")
    git(repo, "branch", "Release/2026")
    oid = git(repo, "rev-parse", "main")
    for name in ("Dev", "Release/2026"):
        result = classify(repo, name, FakeGh())
        assert result["status"] == "pending" and result["never"] is True, name
        assert gp.delete_local_branch(repo, f"refs/heads/{name}", oid)["ok"] is False
    assert {"refs/heads/Dev", "refs/heads/Release/2026"} <= set(
        git(repo, "for-each-ref", "--format=%(refname)", "refs/heads").splitlines()
    )


def test_a_case_variant_of_main_is_refused_when_main_is_checked_out_in_a_linked_worktree(repo: Path, tmp_path: Path):
    git(repo, "switch", "-q", "-c", "side")
    git(repo, "worktree", "add", "-q", str(tmp_path / "wt-main"), "main")
    oid = git(repo, "rev-parse", "main")
    assert classify(repo, "Main", FakeGh())["never"] is True
    assert gp.delete_local_branch(repo, "refs/heads/Main", oid)["ok"] is False
    assert git(repo, "rev-parse", "main") == oid


def test_a_case_variant_is_refused_after_the_refs_are_packed(repo: Path):
    git(repo, "branch", "feature/Packed")
    git(repo, "pack-refs", "--all")
    oid = git(repo, "rev-parse", "feature/Packed")
    result = classify(repo, "feature/packed", FakeGh())
    assert result["status"] == "pending" and "case" in result["reason"]
    outcome = gp.delete_local_branch(repo, "refs/heads/feature/packed", oid)
    assert outcome["ok"] is False and "case" in outcome["reason"]
    assert git(repo, "rev-parse", "refs/heads/feature/Packed") == oid


def test_the_plan_refuses_an_entry_whose_ref_differs_only_in_case(repo: Path, cold_root: Path):
    entry = build_safe_branches(repo, 1)[0]
    git(repo, "branch", "feature/Hidden", entry["tip_oid"])
    forged = dict(entry, branch="feature/hidden", ref="refs/heads/feature/hidden")
    plan = gp.plan_branch_deletion(repo, [forged], cold_root / "backup", cold_storage_root=cold_root)
    assert plan["ok"] is False


def test_remote_case_variant_and_protected_remote_names_are_refused(remote_pair):
    origin, work = remote_pair
    oid = git(work, "rev-parse", "refs/remotes/origin/feature/remote-one")
    for name in ("Feature/Remote-One", "MAIN", "Release/2026"):
        outcome = gp.delete_remote_branch(work, "origin", name, oid, pr_lookup=FakeGh())
        assert outcome["ok"] is False, name
    heads = git(origin, "for-each-ref", "--format=%(refname)", "refs/heads").splitlines()
    assert sorted(heads) == ["refs/heads/feature/remote-one", "refs/heads/main"]


@pytest.mark.parametrize(
    "name",
    [
        "-x",
        "--upload-pack=x",
        "a..b",
        "a b",
        "a\tb",
        "a\nb",
        "a:b",
        "+refs/heads/x:refs/heads/y",
        "refs/heads/main",
        "HEAD",
        "a@{1}",
        "x.lock",
        "/x",
        "x/",
        ".hidden",
        "a//b",
        "feature\n",
        "a/.b",
        "a/b.lock/c",
        "",
    ],
)
def test_unsafe_branch_names_and_refspecs_are_refused_everywhere(repo: Path, name: str):
    assert classify(repo, name, FakeGh())["reason"] == "unsupported branch name"
    assert gp.delete_local_branch(repo, name, git(repo, "rev-parse", "main"))["ok"] is False
    recorder = Recorder()
    outcome = gp.delete_remote_branch(
        repo, "origin", name, git(repo, "rev-parse", "main"), pr_lookup=FakeGh(), git=recorder
    )
    assert outcome["ok"] is False and not [call for call in recorder.calls if call[0] == "push"]


@pytest.mark.parametrize("remote", ["--upload-pack=x", "-o", "a b", "", "x..y", "origin/evil", "a;b"])
def test_unsafe_remote_names_are_refused_before_any_git_call(repo: Path, cold_root: Path, remote: str, journal):
    recorder = Recorder()
    outcome = gp.delete_remote_branch(
        repo, remote, "feature/x", git(repo, "rev-parse", "main"), pr_lookup=FakeGh(), git=recorder
    )
    assert outcome["ok"] is False and recorder.calls == []
    entries = build_safe_branches(repo, 1)
    plan = gp.plan_branch_deletion(
        repo, entries, cold_root / "backup", remote=remote, cold_storage_root=cold_root, git=recorder
    )
    assert plan["ok"] is False and "invalid remote name" in plan["errors"]
    forged = {
        "ok": True,
        "scope": "remote",
        "remote": remote,
        "items": entries,
        "cold_storage": {"ok": True, "root": str(cold_root)},
        "steps": [],
        "bundle": str(cold_root / "x.bundle"),
        "manifest": str(cold_root / "x.manifest"),
        "approval": approval_for(entries),
    }
    report = gp.execute_deletion_plan(repo, forged, apply=True, pr_lookup=FakeGh(), git=recorder, journal=journal)
    assert report["aborted"] == "invalid remote name"
    assert [call for call in recorder.calls if call[0] in ("fetch", "push", "ls-remote")] == []


def test_the_cli_refuses_an_unsafe_remote_name(repo: Path, capsys):
    code = gp.main(["classify", "--repo", str(repo), "--base", "main", "--remote=--upload-pack=x"])
    assert code == 2 and capsys.readouterr().out == ""


def merged_branch_without_ancestry(repo: Path) -> tuple[str, str]:
    git(repo, "switch", "-q", "-c", "feature/unique")
    tip = commit(repo, "unique.txt")
    git(repo, "switch", "-q", "main")
    return "feature/unique", tip


def test_a_merged_pr_into_a_missing_preserved_base_does_not_prove_integration(repo: Path):
    name, tip = merged_branch_without_ancestry(repo)
    cases = [("master", None), ("dev", UNKNOWN_OID), ("main", None)]
    for number, (base, merge_commit) in enumerate(cases, start=100):
        gh = FakeGh()
        gh.add(number, name, base, "MERGED", tip, merge_commit)
        result = classify(repo, name, gh)
        assert result["status"] == "pending", (base, merge_commit)
        assert result["rule"] is None and result["delete_flag"] is None


def test_a_merge_commit_reachable_from_an_existing_preserved_remote_ref_is_integrated(repo: Path):
    name, tip = merged_branch_without_ancestry(repo)
    git(repo, "switch", "-q", "-c", "line", "main")
    git(repo, "merge", "-q", "--no-ff", "-m", "merge unique", name)
    merge = git(repo, "rev-parse", "HEAD")
    git(repo, "switch", "-q", "main")
    git(repo, "update-ref", "refs/remotes/origin/dev", merge)
    git(repo, "branch", "-q", "-D", "line")
    gh = FakeGh()
    gh.add(110, name, "dev", "MERGED", tip, merge)
    result = classify(repo, name, gh)
    assert (result["rule"], result["status"]) == (2, "safe")
    git(repo, "update-ref", "-d", "refs/remotes/origin/dev")
    assert classify(repo, name, gh)["status"] == "pending"


def test_a_merge_commit_that_only_an_unpreserved_branch_reaches_does_not_prove_integration(repo: Path):
    name, tip = merged_branch_without_ancestry(repo)
    git(repo, "switch", "-q", "-c", "scratch-line", "main")
    git(repo, "merge", "-q", "--no-ff", "-m", "merge unique", name)
    merge = git(repo, "rev-parse", "HEAD")
    git(repo, "switch", "-q", "main")
    gh = FakeGh()
    gh.add(111, name, "dev", "MERGED", tip, merge)
    assert classify(repo, name, gh)["status"] == "pending"


def test_a_merged_pr_must_report_a_merge_commit_even_when_its_head_is_inside_a_preserved_ref(repo: Path):
    git(repo, "switch", "-q", "-c", "feature/inside")
    tip = commit(repo, "inside.txt")
    git(repo, "switch", "-q", "-c", "dev", "main")
    git(repo, "merge", "-q", "--no-ff", "-m", "merge inside", "feature/inside")
    git(repo, "switch", "-q", "main")
    assert subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor", tip, "main"]).returncode == 1
    reported = FakeGh()
    reported.add(112, "feature/inside", "dev", "MERGED", tip, UNKNOWN_OID)
    result = classify(repo, "feature/inside", reported)
    assert (result["rule"], result["status"]) == (2, "safe")
    missing = FakeGh()
    missing.add(113, "feature/inside", "dev", "MERGED", tip, None)
    assert classify(repo, "feature/inside", missing)["status"] == "pending"


@pytest.mark.parametrize(
    ("sddl", "expected"),
    [
        ("O:BAG:SYD:PAI(A;OICI;CC;;;WD)", ["Everyone"]),
        ("O:BAG:SYD:PAI(A;OICI;CCSWLORC;;;WD)", ["Everyone"]),
        ("O:BAG:SYD:PAI(A;OICI;DC;;;BU)", ["Users"]),
        ("O:BAG:SYD:PAI(A;OICI;LC;;;AU)", ["Authenticated Users"]),
        ("O:BAG:SYD:PAI(A;OICI;RC;;;WD)", ["Everyone"]),
        ("O:BAG:SYD:PAI(A;OICI;SW;;;WD)", ["Everyone"]),
        ("O:BAG:SYD:PAI(A;OICI;LO;;;WD)", ["Everyone"]),
        ("O:BAG:SYD:PAI(A;OICI;FR;;;IU)", ["Interactive"]),
        ("O:BAG:SYD:PAI(A;OICI;FR;;;S-1-5-4)", ["Interactive"]),
        ("O:BAG:SYD:PAI(A;OICI;FR;;;AN)", ["Anonymous"]),
        ("O:BAG:SYD:PAI(A;OICI;FR;;;S-1-5-7)", ["Anonymous"]),
        ("O:BAG:SYD:PAI(A;OICI;FR;;;BG)", ["Batch"]),
        ("O:BAG:SYD:PAI(A;OICI;GR;;;NU)", ["Network"]),
        ("O:BAG:SYD:PAI(A;OICI;GA;;;S-1-1-0)", ["Everyone"]),
        ("O:BAG:SYD:PAI(A;OICI;FR;;;S-1-5-21-1-2-3-513)", ["Domain Users"]),
        ("O:BAG:SYD:PAI(A;OICI;FR;;;DU)", ["Domain Users"]),
        ("O:BAG:SYD:PAI(A;OICI;FR;;;LG)", ["Guests"]),
        ("O:BAG:SYD:PAI(A;OICI;CCDCLCSWRPWPDTLOCRSDRCWDWO;;;WD)", ["Everyone"]),
        ("O:BAG:SYD:PAI(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;S-1-5-21-1-2-3-1001)", []),
        ("O:BAG:SYD:PAI(A;OICI;FA;;;S-1-5-21-1-2-3-500)(A;OICI;FA;;;CO)", []),
        ("O:BAG:SYD:PAI(A;;0x100000;;;WD)", []),
        ("O:BAG:SYD:PAI(D;;CC;;;WD)(A;;FA;;;SY)", []),
    ],
)
def test_sddl_recognises_specific_rights_and_every_broad_principal(sddl: str, expected: list[str]):
    assert gp.sddl_read_grants(sddl) == expected


def test_a_broad_ace_with_an_unknown_right_token_is_inconclusive():
    assert gp.sddl_read_grants("O:BAG:SYD:PAI(A;OICI;ZZ;;;WD)") is None
    assert gp.sddl_read_grants("O:BAG:SYD:PAI(A;OICI;ZZ;;;SY)") == []


@needs_pwsh
def test_every_sddl_token_matches_what_windows_renders(tmp_path: Path):
    if sys.platform != "win32":
        pytest.skip("the Windows SDDL renderer is required")
    script = tmp_path / "render.ps1"
    script.write_text(
        "$masks = 0x1,0x2,0x4,0x8,0x10,0x20,0x40,0x80,0x100,0x20000,0x20089\n"
        "$masks += 0x120089,0x1200a0,0x1200a9,0x10000000,0x80000000\n"
        "$out = foreach ($mask in $masks) {\n"
        "  $sd = New-Object System.Security.AccessControl.RawSecurityDescriptor('O:BAG:SYD:PAI(A;OICI;FA;;;SY)')\n"
        "  $sid = New-Object System.Security.Principal.SecurityIdentifier('S-1-1-0')\n"
        "  $ace = New-Object System.Security.AccessControl.CommonAce([System.Security.AccessControl.AceFlags]::None,"
        " [System.Security.AccessControl.AceQualifier]::AccessAllowed, [int]$mask, $sid, $false, $null)\n"
        "  $sd.DiscretionaryAcl.InsertAce(0, $ace)\n"
        "  $sd.GetSddlForm('Access')\n"
        "}\n"
        "$out | ConvertTo-Json -Compress\n",
        encoding="utf-8",
    )
    rendered = json.loads(pwsh(script))
    assert len(rendered) == 16
    for sddl in rendered:
        assert gp.sddl_read_grants(sddl) == ["Everyone"], sddl


def test_cold_storage_with_a_specific_bit_grant_is_refused(cold_root: Path):
    sddl = "O:BAG:SYD:PAI(A;OICI;FA;;;SY)(A;OICI;CCSWLORC;;;WD)"
    result = gp.verify_cold_storage(cold_root, probes=quiet_probes(sddl_reader=lambda _path: sddl))
    assert result["ok"] is False and result["checks"]["access"]["status"] == "fail"
    assert "Everyone" in result["checks"]["access"]["detail"]


def test_a_relative_backup_directory_is_resolved_before_any_check(
    repo: Path, tmp_path: Path, cold_root: Path, monkeypatch, journal
):
    (repo / "bk").mkdir()
    entries = build_safe_branches(repo, 1)
    monkeypatch.chdir(cold_root)
    plan = gp.plan_branch_deletion(
        repo, entries, "bk", cold_storage_root=".", stamp="20260101T000000Z", approval=approval_for(entries)
    )
    assert plan["ok"] is True
    assert Path(plan["bundle"]).is_absolute() and Path(plan["bundle"]).parent == gp._absolute(cold_root) / "bk"
    assert plan["cold_storage"]["root"] == str(gp._absolute(cold_root))
    report = gp.execute_deletion_plan(
        repo, plan, apply=True, guard=lambda _repo: {"blocked": False, "reasons": []}, journal=journal
    )
    assert report["aborted"] is None
    assert Path(plan["bundle"]).is_file()
    assert not list((repo / "bk").iterdir())
    assert git(repo, "status", "--porcelain") == ""


def test_a_relative_cold_storage_root_inside_the_repository_is_refused(repo: Path, monkeypatch):
    inside = repo / "inside"
    inside.mkdir()
    monkeypatch.chdir(inside)
    entries = build_safe_branches(repo, 1)
    plan = gp.plan_branch_deletion(repo, entries, "backup", cold_storage_root=".")
    assert plan["ok"] is False
    assert any("target repository" in error for error in plan["errors"])
    assert not (inside / "backup").exists()


def test_a_relative_archive_destination_is_resolved_before_the_cold_storage_gate(
    repo: Path, tmp_path: Path, monkeypatch
):
    worktrees = repo / ".claude" / "worktrees"
    make_dangling_orphan(worktrees, "orphan-dangling")
    orphan = next(item for item in gp.find_orphan_worktrees(repo) if item["name"] == "orphan-dangling")
    cold = tmp_path / "cold"
    cold.mkdir()
    monkeypatch.chdir(cold)
    record = gp.archive_orphan_worktree(orphan, "zips", apply=True, repo=repo, cold_storage_root=".")
    assert record["refused"] is None and record["verified"] is True
    assert Path(record["archive"]).parent == gp._absolute(cold) / "zips"
    inside = repo / "cold-inside"
    inside.mkdir()
    monkeypatch.chdir(inside)
    refused = gp.archive_orphan_worktree(orphan, "zips", apply=True, repo=repo, cold_storage_root=".")
    assert "cold-storage-unverified" in refused["refused"] and not (inside / "zips").exists()


EXTRA_SECRET_FILES = [
    "id_ecdsa",
    "id_dsa",
    "sub/id_ecdsa_sk",
    "key.ppk",
    ".pgpass",
    ".my.cnf",
    "auth.p8",
    "release.jks",
    "store.keystore",
    ".vault-token",
    "secrets.json",
    "terraform.tfvars",
    "wallet.dat",
    "service-account-prod.json",
    "office.ovpn",
]


def test_the_embedded_secret_floor_covers_the_deny_core_floor_and_the_new_shapes():
    text = (SCRIPTS / "denycore.ps1").read_text(encoding="utf-8")
    block = re.search(r"\$script:DenyFloorSecretNames = @\((.*?)\)", text, re.S)
    assert block is not None
    powershell_floor = re.findall(r"'([^']+)'", block.group(1))
    assert powershell_floor
    covered = {name.casefold() for name in gp.SECRET_NAME_FLOOR}
    assert {name.casefold() for name in powershell_floor} <= covered
    for required in ("id_ecdsa*", "*.ppk", ".pgpass", ".my.cnf", "*.p8", "*.jks", "*.keystore"):
        assert required in gp.SECRET_NAME_FLOOR
    json_names = json.loads((SCRIPTS / "denycore.json").read_text(encoding="utf-8"))["secret_names"]
    assert {name.casefold() for name in json_names} <= {name.casefold() for name in gp.load_secret_patterns()}


def test_the_archive_never_copies_the_extra_secret_shapes(repo: Path, tmp_path: Path):
    orphan_dir = repo / ".claude" / "worktrees" / "orphan-extra"
    orphan_dir.mkdir(parents=True)
    (orphan_dir / ".git").write_text("gitdir: /nonexistent/metadata/worktrees/gone\n", encoding="utf-8")
    (orphan_dir / "keep.txt").write_text("keep", encoding="utf-8")
    for name in EXTRA_SECRET_FILES:
        target = orphan_dir / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("placeholder", encoding="utf-8")
    orphan = next(item for item in gp.find_orphan_worktrees(repo) if item["name"] == "orphan-extra")
    assert sorted(orphan["secret_shaped"]) == sorted(EXTRA_SECRET_FILES)
    cold = tmp_path / "cold"
    cold.mkdir()
    record = gp.archive_orphan_worktree(orphan, cold / "zips", apply=True, cold_storage_root=cold)
    assert record["verified"] is True and record["excluded_secret_count"] == len(EXTRA_SECRET_FILES)
    with zipfile.ZipFile(record["archive"]) as bundle:
        assert sorted(bundle.namelist()) == [".git", "keep.txt"]


def test_the_cli_archive_exits_non_zero_when_the_archive_is_not_verified(
    repo: Path, tmp_path: Path, capsys, monkeypatch
):
    worktrees = repo / ".claude" / "worktrees"
    make_dangling_orphan(worktrees, "orphan-dangling")
    cold = tmp_path / "cold"
    cold.mkdir()
    real = gp.archive_orphan_worktree

    def unverified(*args: Any, **kwargs: Any) -> dict[str, Any]:
        return {**real(*args, **kwargs), "verified": False}

    monkeypatch.setattr(gp, "archive_orphan_worktree", unverified)
    code, record = run_cli(
        capsys,
        "archive",
        "--repo",
        str(repo),
        "--name",
        "orphan-dangling",
        "--dest",
        str(cold / "zips"),
        "--cold-storage-root",
        str(cold),
        "--apply",
    )
    assert code == 2 and record["verified"] is False and record["refused"] is None


def test_the_cli_confirmation_must_name_the_repository_and_who_confirmed(
    repo: Path, tmp_path: Path, cold_root: Path, capsys, monkeypatch
):
    monkeypatch.setattr(gp, "gh_pr_lookup", FakeGh())
    entries = build_safe_branches(repo, 1)
    _plan_file, _digest, log, args = run_delete(
        repo, cold_root, tmp_path, local_plan_items(entries), "--apply", "--window-seconds", "0"
    )
    for extra in (
        ["--confirmed-closed", str(repo)],
        ["--confirmed-closed", str(tmp_path), "--confirmed-by", "someone"],
    ):
        assert gp.main([*args, *extra]) == 2
        assert capsys.readouterr().out == ""
    assert log.read_bytes() == b""
    assert git(repo, "rev-parse", entries[0]["ref"]) == entries[0]["tip_oid"]
    guard_code = gp.main(["guard", "--repo", str(repo), "--confirmed-closed", str(repo)])
    assert guard_code == 2
    capsys.readouterr()


def test_the_guard_records_who_confirmed_and_when(repo: Path, capsys):
    code, verdict = run_cli(
        capsys,
        "guard",
        "--repo",
        str(repo),
        "--confirmed-closed",
        str(repo),
        "--confirmed-by",
        "the repository owner",
        "--window-seconds",
        "0",
    )
    assert code == 0
    if verdict["process_scan"] != "ok":
        recorded = verdict["confirmation"]
        assert recorded["by"] == "the repository owner" and recorded["repo"] == str(gp._absolute(repo))
        assert recorded["utc"] and recorded["process_scan"] in ("partial", "unavailable")


def test_a_bundle_left_behind_by_a_failed_list_heads_is_reported(repo: Path, cold_root: Path, journal):
    entries = build_safe_branches(repo, 2)
    plan = gp.plan_branch_deletion(
        repo, entries, cold_root / "backup", cold_storage_root=cold_root, approval=approval_for(entries)
    )
    report = gp.execute_deletion_plan(
        repo,
        plan,
        apply=True,
        guard=lambda _repo: {"blocked": False, "reasons": []},
        git=Recorder(fail_prefix=("bundle", "list-heads")),
        journal=journal,
    )
    assert report["aborted"] == "bundle heads do not match the approved list"
    assert report["orphan_bundle"] == plan["bundle"] and Path(plan["bundle"]).is_file()
    for entry in entries:
        assert git(repo, "rev-parse", entry["ref"]) == entry["tip_oid"]


def test_a_pr_opened_after_the_classification_stops_the_local_deletion(repo: Path, cold_root: Path, journal):
    entries = build_safe_branches(repo, 2)
    plan = gp.plan_branch_deletion(
        repo, entries, cold_root / "backup", cold_storage_root=cold_root, approval=approval_for(entries)
    )
    gh = FakeGh()
    gh.add(500, entries[0]["branch"], "main", "OPEN", entries[0]["tip_oid"])
    report = gp.execute_deletion_plan(
        repo,
        plan,
        apply=True,
        pr_lookup=gh,
        guard=lambda _repo: {"blocked": False, "reasons": []},
        journal=journal,
    )
    assert "open PR" in report["aborted"] and report["deleted"] == []
    for entry in entries:
        assert git(repo, "rev-parse", entry["ref"]) == entry["tip_oid"]
    lines = log_lines(journal.path)
    assert [(line["status"], line.get("phase")) for line in lines] == [("refused", None)]


def test_delete_requires_the_plan_the_hash_and_the_execution_log_and_has_no_branch_selector(
    repo: Path, tmp_path: Path, cold_root: Path
):
    entries = build_safe_branches(repo, 1)
    _plan_file, _digest, _log, args = run_delete(repo, cold_root, tmp_path, local_plan_items(entries))
    for flag in ("--plan", "--expected-plan-sha256", "--execution-log"):
        trimmed = list(args)
        position = trimmed.index(flag)
        del trimmed[position : position + 2]
        with pytest.raises(SystemExit) as raised:
            gp.main(trimmed)
        assert raised.value.code == 2, flag
    with pytest.raises(SystemExit):
        gp.main([*args, "--branch", entries[0]["branch"]])
    assert git(repo, "rev-parse", entries[0]["ref"]) == entries[0]["tip_oid"]


def test_only_the_items_of_the_approved_plan_are_deleted_never_every_safe_branch(
    repo: Path, tmp_path: Path, cold_root: Path, monkeypatch, capsys
):
    monkeypatch.setattr(gp, "gh_pr_lookup", FakeGh())
    entries = build_safe_branches(repo, 3)
    approved = entries[:2]
    _plan_file, _digest, log, args = run_delete(
        repo, cold_root, tmp_path, local_plan_items(approved), "--apply", *confirm_args(repo)
    )
    code, payload = run_cli(capsys, *args)
    assert code == 0 and payload["report"]["aborted"] is None
    assert sorted(payload["report"]["deleted"]) == sorted(entry["ref"] for entry in approved)
    assert git(repo, "rev-parse", entries[2]["ref"]) == entries[2]["tip_oid"]
    assert {line["plan_item_id"] for line in log_lines(log)} == {"i0", "i1"}


def test_an_attempt_line_is_durable_before_each_ref_is_touched(repo: Path, tmp_path: Path, cold_root: Path, journal):
    entries = build_safe_branches(repo, 2)
    plan = gp.plan_branch_deletion(
        repo, entries, cold_root / "backup", cold_storage_root=cold_root, approval=approval_for(entries)
    )
    seen: list[list[tuple[str | None, str]]] = []

    def inspect(args: tuple[str, ...]) -> None:
        if args[:2] == ("update-ref", "-d"):
            seen.append([(line.get("phase"), line["status"]) for line in log_lines(journal.path)])

    report = gp.execute_deletion_plan(
        repo,
        plan,
        apply=True,
        guard=lambda _repo: {"blocked": False, "reasons": []},
        git=Recorder(before=inspect),
        journal=journal,
    )
    assert report["aborted"] is None
    assert seen == [
        [("attempt", "unknown")],
        [("attempt", "unknown"), ("result", "ok"), ("attempt", "unknown")],
    ]
    lines = log_lines(journal.path)
    assert [line["action"] for line in lines] == ["branch-delete"] * 4
    assert lines[0]["attempt_id"] == lines[1]["attempt_id"] != lines[2]["attempt_id"]
    assert lines[0]["path"] == entries[0]["ref"] and lines[0]["backup"] == plan["bundle"]


def test_the_batch_stops_at_the_first_failed_item_and_logs_it(repo: Path, cold_root: Path, journal):
    entries = build_safe_branches(repo, 3)
    plan = gp.plan_branch_deletion(
        repo, entries, cold_root / "backup", cold_storage_root=cold_root, approval=approval_for(entries)
    )
    calls = {"count": 0}

    def fail_second(repo_arg, *args, **kwargs):
        if args[:2] == ("update-ref", "-d"):
            calls["count"] += 1
            if calls["count"] == 2:
                return subprocess.CompletedProcess(args, 1, "", "forced failure")
        return gp.run_git(repo_arg, *args, **kwargs)

    report = gp.execute_deletion_plan(
        repo,
        plan,
        apply=True,
        guard=lambda _repo: {"blocked": False, "reasons": []},
        git=fail_second,
        journal=journal,
    )
    assert report["aborted"] and report["deleted"] == [entries[0]["ref"]]
    assert git(repo, "rev-parse", entries[1]["ref"]) == entries[1]["tip_oid"]
    assert git(repo, "rev-parse", entries[2]["ref"]) == entries[2]["tip_oid"]
    statuses = [(line["plan_item_id"], line.get("phase"), line["status"]) for line in log_lines(journal.path)]
    assert statuses == [
        ("item-0000", "attempt", "unknown"),
        ("item-0000", "result", "ok"),
        ("item-0001", "attempt", "unknown"),
        ("item-0001", "result", "failed"),
    ]
    assert journal.should_stop() is True


def test_an_open_attempt_or_a_failure_already_in_the_log_blocks_the_whole_run(repo: Path, cold_root: Path, journal):
    entries = build_safe_branches(repo, 1)
    plan = gp.plan_branch_deletion(
        repo, entries, cold_root / "backup", cold_storage_root=cold_root, approval=approval_for(entries)
    )
    journal.attempt("earlier-item", "refs/heads/earlier", None)
    recorder = Recorder()
    report = gp.execute_deletion_plan(
        repo, plan, apply=True, guard=lambda _repo: {"blocked": False, "reasons": []}, git=recorder, journal=journal
    )
    assert "execution log" in report["aborted"]
    assert recorder.index("bundle") == -1 and not Path(plan["bundle"]).exists()


def test_apply_needs_an_approved_plan_and_an_execution_log(repo: Path, cold_root: Path, journal):
    entries = build_safe_branches(repo, 1)
    plain = gp.plan_branch_deletion(repo, entries, cold_root / "backup", cold_storage_root=cold_root)
    approved = gp.plan_branch_deletion(
        repo, entries, cold_root / "backup", cold_storage_root=cold_root, approval=approval_for(entries)
    )
    quiet = {"guard": lambda _repo: {"blocked": False, "reasons": []}}
    assert "approved plan" in gp.execute_deletion_plan(repo, plain, apply=True, journal=journal, **quiet)["aborted"]
    assert "execution log" in gp.execute_deletion_plan(repo, approved, apply=True, **quiet)["aborted"]
    forged = dict(
        approved, approval={**approved["approval"], "items": {entries[0]["ref"]: {"id": "x", "oid": UNKNOWN_OID}}}
    )
    assert "approved plan" in gp.execute_deletion_plan(repo, forged, apply=True, journal=journal, **quiet)["aborted"]
    assert not Path(approved["bundle"]).exists()
    assert git(repo, "rev-parse", entries[0]["ref"]) == entries[0]["tip_oid"]


def test_the_journal_refuses_a_missing_or_misnamed_log(tmp_path: Path):
    with pytest.raises(ValueError):
        gp.ExecutionJournal(tmp_path / "maintenance" / "run" / "execution-log.jsonl")
    folder = tmp_path / "maintenance" / "run"
    folder.mkdir(parents=True)
    (folder / "other.jsonl").touch()
    with pytest.raises(ValueError):
        gp.ExecutionJournal(folder / "other.jsonl")
    (folder / "execution-log.jsonl").touch()
    with pytest.raises(ValueError):
        gp.ExecutionJournal(folder / "execution-log.jsonl", lot="bad lot")


def test_the_cli_refuses_a_missing_execution_log_before_touching_anything(
    repo: Path, tmp_path: Path, cold_root: Path, capsys, monkeypatch
):
    monkeypatch.setattr(gp, "gh_pr_lookup", FakeGh())
    entries = build_safe_branches(repo, 1)
    _plan_file, _digest, log, args = run_delete(repo, cold_root, tmp_path, local_plan_items(entries), "--apply")
    log.unlink()
    assert gp.main([*args, *confirm_args(repo)]) == 2
    assert "execution log refused" in capsys.readouterr().err
    assert git(repo, "rev-parse", entries[0]["ref"]) == entries[0]["tip_oid"]
    assert not (cold_root / "backup").exists()


def prepare(repo: Path, tmp_path: Path, cold_root: Path, items: list[dict[str, Any]]) -> dict[str, Any]:
    plan_file = tmp_path / "plan.json"
    digest = write_plan(plan_file, items)
    return gp.prepare_approved_deletion(
        repo,
        plan_file,
        digest,
        cold_root / "backup",
        base="main",
        pr_lookup=FakeGh(),
        cold_storage_root=cold_root,
    )


def test_a_clean_approved_plan_prepares_a_deletion_bound_to_the_approved_identities(
    repo: Path, tmp_path: Path, cold_root: Path
):
    entries = build_safe_branches(repo, 2)
    prepared = prepare(repo, tmp_path, cold_root, local_plan_items(entries))
    assert prepared["ok"] is True and prepared["refusals"] == []
    assert {item["plan_item_id"] for item in prepared["items"]} == {"i0", "i1"}
    assert prepared["approval"]["items"][entries[0]["ref"]] == {"id": "i0", "oid": entries[0]["tip_oid"]}


def test_a_changed_plan_or_a_wrong_expected_hash_prepares_nothing(repo: Path, tmp_path: Path, cold_root: Path):
    entries = build_safe_branches(repo, 1)
    items = local_plan_items(entries)
    plan_file = tmp_path / "plan.json"
    digest = write_plan(plan_file, items)
    other = "0" * 64
    wrong = gp.prepare_approved_deletion(
        repo, plan_file, other, cold_root / "backup", base="main", pr_lookup=FakeGh(), cold_storage_root=cold_root
    )
    assert wrong["ok"] is False and wrong["errors"] == ["expected-hash-mismatch"]
    document = json.loads(plan_file.read_text(encoding="utf-8"))
    document["items"][0]["decision"] = "rejected"
    plan_file.write_text(json.dumps(document), encoding="utf-8")
    tampered = gp.prepare_approved_deletion(
        repo, plan_file, digest, cold_root / "backup", base="main", pr_lookup=FakeGh(), cold_storage_root=cold_root
    )
    assert tampered["ok"] is False and tampered["errors"] == ["plan-hash-mismatch"]
    invalid = gp.prepare_approved_deletion(
        repo, plan_file, "xyz", cold_root / "backup", base="main", pr_lookup=FakeGh(), cold_storage_root=cold_root
    )
    assert invalid["errors"] == ["expected-hash-invalid"]
    missing = gp.prepare_approved_deletion(
        repo, tmp_path / "absent.json", digest, cold_root / "backup", base="main", pr_lookup=FakeGh()
    )
    assert missing["errors"] == ["unreadable"]


@pytest.mark.parametrize("version", [1, 3, "2", True])
def test_only_version_two_plans_are_accepted(repo: Path, tmp_path: Path, cold_root: Path, version: Any):
    entries = build_safe_branches(repo, 1)
    plan_file = tmp_path / "plan.json"
    write_plan(plan_file, local_plan_items(entries))
    document = json.loads(plan_file.read_text(encoding="utf-8"))
    document["version"] = version
    document["plan_sha256"] = gp.plan_sha256(document)
    plan_file.write_text(json.dumps(document), encoding="utf-8")
    result = gp.prepare_approved_deletion(
        repo, plan_file, document["plan_sha256"], cold_root / "backup", base="main", pr_lookup=FakeGh()
    )
    assert result["ok"] is False and result["errors"] == ["version-unsupported"]


@pytest.mark.parametrize(
    "extra",
    [
        {"decision": "pending", "decided_by": None, "decided_utc": None},
        {"evidence_state": "unknown"},
    ],
    ids=["pending", "unknown-evidence"],
)
def test_one_pending_or_unknown_item_anywhere_refuses_the_whole_plan(
    repo: Path, tmp_path: Path, cold_root: Path, extra: dict[str, Any]
):
    entries = build_safe_branches(repo, 2)
    items = local_plan_items(entries)
    items.append(plan_item("other", "C:/data/cache", "0" * 40, action="delete", **extra))
    result = prepare(repo, tmp_path, cold_root, items)
    assert result["ok"] is False and result["errors"] == ["plan-has-pending"] and result["items"] == []


def test_rejected_items_and_other_actions_are_never_executed(repo: Path, tmp_path: Path, cold_root: Path):
    entries = build_safe_branches(repo, 3)
    items = local_plan_items(entries[:1])
    items.append(plan_item("rej", entries[1]["ref"], entries[1]["tip_oid"], decision="rejected"))
    items.append(plan_item("manual", entries[2]["ref"], entries[2]["tip_oid"], action="git-branch-delete"))
    result = prepare(repo, tmp_path, cold_root, items)
    assert result["ok"] is True and [item["branch"] for item in result["items"]] == [entries[0]["branch"]]


@pytest.mark.parametrize(
    "identity",
    ["A" * 40, "a" * 39, "a" * 64, "", None, "g" * 40],
)
def test_the_approved_identity_must_be_a_lowercase_forty_hex_object_id(
    repo: Path, tmp_path: Path, cold_root: Path, identity: Any
):
    entries = build_safe_branches(repo, 1)
    items = [plan_item("i0", entries[0]["ref"], "x", approved_identity=identity)]
    result = prepare(repo, tmp_path, cold_root, items)
    assert result["ok"] is False and result["errors"] == ["identity-invalid:i0"]


@pytest.mark.parametrize("path", ["main", "refs/tags/x", "refs/heads/-x", "refs/heads/a..b", "refs/remotes/origin/x"])
def test_the_item_path_must_be_a_valid_local_ref(repo: Path, tmp_path: Path, cold_root: Path, path: str):
    items = [plan_item("i0", path, "a" * 40)]
    assert prepare(repo, tmp_path, cold_root, items)["errors"] == ["item-path-invalid:i0"]


def test_an_approved_identity_that_differs_from_the_current_ref_is_refused_and_logged(
    repo: Path, tmp_path: Path, cold_root: Path, monkeypatch, capsys
):
    monkeypatch.setattr(gp, "gh_pr_lookup", FakeGh())
    entries = build_safe_branches(repo, 2)
    git(repo, "switch", "-q", entries[0]["branch"])
    commit(repo, "moved.txt")
    git(repo, "switch", "-q", "main")
    git(repo, "merge", "-q", "--no-ff", "-m", "merge again", entries[0]["branch"])
    _plan_file, _digest, log, args = run_delete(
        repo, cold_root, tmp_path, local_plan_items(entries), "--apply", *confirm_args(repo)
    )
    code, payload = run_cli(capsys, *args)
    assert code == 2 and payload["report"]["applied"] is False
    assert payload["refusals"][0]["id"] == "i0" and "approved identity" in payload["refusals"][0]["reason"]
    assert git(repo, "rev-parse", entries[1]["ref"]) == entries[1]["tip_oid"]
    assert not Path(payload["plan"]["bundle"]).exists()
    assert [(line["plan_item_id"], line["status"]) for line in log_lines(log)] == [("i0", "refused")]


def test_a_plan_item_naming_a_case_variant_of_main_is_refused(
    repo: Path, tmp_path: Path, cold_root: Path, monkeypatch, capsys
):
    monkeypatch.setattr(gp, "gh_pr_lookup", FakeGh())
    main_oid = git(repo, "rev-parse", "main")
    items = [plan_item("i0", "refs/heads/Main", main_oid)]
    _plan_file, _digest, log, args = run_delete(repo, cold_root, tmp_path, items, "--apply", *confirm_args(repo))
    code, payload = run_cli(capsys, *args)
    assert code == 2 and payload["refusals"][0]["id"] == "i0"
    assert git(repo, "rev-parse", "main") == main_oid
    assert [line["status"] for line in log_lines(log)] == ["refused"]


def test_a_pending_plan_deletes_nothing_even_through_the_cli(
    repo: Path, tmp_path: Path, cold_root: Path, monkeypatch, capsys
):
    monkeypatch.setattr(gp, "gh_pr_lookup", FakeGh())
    entries = build_safe_branches(repo, 2)
    items = [
        *local_plan_items(entries),
        plan_item("later", "refs/heads/x", "a" * 40, decision="pending", decided_by=None, decided_utc=None),
    ]
    _plan_file, _digest, log, args = run_delete(repo, cold_root, tmp_path, items, "--apply", *confirm_args(repo))
    code, payload = run_cli(capsys, *args)
    assert code == 2 and "plan-has-pending" in payload["report"]["aborted"]
    for entry in entries:
        assert git(repo, "rev-parse", entry["ref"]) == entry["tip_oid"]
    assert log.read_bytes() == b"" and not (cold_root / "backup").exists()


def remote_items(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        plan_item(f"r{index}", entry["ref"], entry["tip_oid"], action="git-push-delete")
        for index, entry in enumerate(entries)
    ]


def test_a_remote_deletion_consumes_the_plan_logs_each_push_and_stops_on_a_refusal(remote_pair, tmp_path: Path):
    origin, work = remote_pair
    cold = tmp_path / "cold"
    cold.mkdir()
    entry = classify(work, "feature/remote-one", FakeGh(), base="origin/main", remote="origin")
    plan_file = tmp_path / "plan.json"
    digest = write_plan(plan_file, remote_items([entry]))
    log = make_log(tmp_path)
    result = gp.run_approved_deletion(
        work,
        plan_path=plan_file,
        expected_sha256=digest,
        backup_dir=cold / "backup",
        base="origin/main",
        scope="remote",
        pr_lookup=FakeGh(),
        journal=gp.ExecutionJournal(log, "test-lot"),
        apply=True,
        cold_storage_root=cold,
    )
    assert result["report"]["aborted"] is None and result["report"]["final_check"]["ok"] is True
    assert "refs/heads/feature/remote-one" not in git(origin, "for-each-ref", "--format=%(refname)").splitlines()
    assert [(line["phase"], line["status"]) for line in log_lines(log)] == [("attempt", "unknown"), ("result", "ok")]
    assert log_lines(log)[1]["path"] == "refs/remotes/origin/feature/remote-one"


def test_a_remote_item_with_an_open_pr_is_logged_as_refused_and_nothing_is_pushed(remote_pair, tmp_path: Path):
    origin, work = remote_pair
    cold = tmp_path / "cold"
    cold.mkdir()
    entry = classify(work, "feature/remote-one", FakeGh(), base="origin/main", remote="origin")
    plan_file = tmp_path / "plan.json"
    digest = write_plan(plan_file, remote_items([entry]))
    log = make_log(tmp_path)
    gh = FakeGh()
    calls = {"count": 0}

    def lookup(repo, *, head=None, base=None):
        calls["count"] += 1
        if calls["count"] > 2:
            gh.prs = [
                {
                    "number": 9,
                    "state": "OPEN",
                    "headRefName": "feature/remote-one",
                    "headRefOid": entry["tip_oid"],
                    "baseRefName": "main",
                    "mergeCommit": None,
                }
            ]
        return gh(repo, head=head, base=base)

    result = gp.run_approved_deletion(
        work,
        plan_path=plan_file,
        expected_sha256=digest,
        backup_dir=cold / "backup",
        base="origin/main",
        scope="remote",
        pr_lookup=lookup,
        journal=gp.ExecutionJournal(log, "test-lot"),
        apply=True,
        cold_storage_root=cold,
    )
    assert "open PR" in result["report"]["aborted"]
    assert "refs/heads/feature/remote-one" in git(origin, "for-each-ref", "--format=%(refname)").splitlines()
    assert [(line["phase"], line["status"]) for line in log_lines(log)] == [
        ("attempt", "unknown"),
        ("result", "refused"),
    ]


TRICKY = 'caf\u00e9 \U0001f600 \x7f \t " \\ / \u2028 \x01 end'


def tricky_plan(items: list[dict[str, Any]]) -> dict[str, Any]:
    plan: dict[str, Any] = {
        "version": 2,
        "created_utc": "2026-01-01T00:00:00.0000000Z",
        "hashes": {"code_sha256": "b" * 64, "config_sha256": "c" * 64, "catalog_sha256": "d" * 64},
        "frozen_list_sha256": None,
        "items": items,
    }
    plan["plan_sha256"] = gp.plan_sha256(plan)
    return plan


def test_canonical_json_escapes_like_the_plan_helper():
    assert gp.canonical_json({"b": 1, "a": [True, None, "x\x7f\u00e9\U0001f600"]}) == (
        '{"a":[true,null,"x\\u007f\\u00e9\\ud83d\\ude00"],"b":1}'
    )
    assert gp.canonical_json('\b\f\n\r\t"\\') == '"\\b\\f\\n\\r\\t\\"\\\\"'
    assert gp.canonical_json({"\U0001f600": 1, "\uffff": 2}) == '{"\\ud83d\\ude00":1,"\\uffff":2}'
    with pytest.raises(gp.PlanRefusal):
        gp.canonical_json(1.5)


@needs_pwsh
def test_the_python_hash_equals_the_powershell_hash_and_each_side_accepts_the_other_plan(tmp_path: Path):
    oid = "a" * 40
    items = [
        plan_item("i-1", "refs/heads/feature/one", oid, rule=TRICKY, decided_by=TRICKY),
        plan_item("i-2", "refs/heads/feature/two", "b" * 40, decision="rejected"),
        plan_item("i-3", "refs/heads/feature/\u00e9", "c" * 40, action="git-branch-delete", approved_identity="c" * 40),
    ]
    python_plan = tmp_path / "python-plan.json"
    python_plan.write_text(json.dumps(tricky_plan(items), indent=2, ensure_ascii=False), encoding="utf-8")
    items_file = tmp_path / "items.json"
    items_file.write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")
    values_file = tmp_path / "values.json"
    values = [
        {"v": TRICKY, "n": 7, "b": False, "z": None, "arr": [1, [], {}, "x"], "\u00e9": {"k": []}},
        {"v": "\x00\x1f\x7f\x80 plain", "empty": "", "nested": {"B": 1, "a": 2, "_": 3}},
        {"ordering": {"\U0001f600": 1, "\uffff": 2, "a": 3, "Z": 4}},
    ]
    values_file.write_text(json.dumps(values, ensure_ascii=False), encoding="utf-8")
    out_plan = tmp_path / "powershell-plan.json"
    script = tmp_path / "equivalence.ps1"
    script.write_text(
        "param($Scripts, $ItemsPath, $OutPath, $PythonPlan, $ValuesPath)\n"
        ". (Join-Path $Scripts 'plan.ps1')\n"
        ". (Join-Path $Scripts 'execution_log.ps1')\n"
        "$items = @(Get-Content -LiteralPath $ItemsPath -Raw -Encoding UTF8 | ConvertFrom-Json -AsHashtable)\n"
        "$built = New-CleanupPlan -Path $OutPath -Items $items -CodeSha256 ('b' * 64) -ConfigSha256 ('c' * 64)"
        " -CatalogSha256 ('d' * 64) -CreatedUtc ([datetime]::Parse('2026-01-01T00:00:00Z').ToUniversalTime())"
        " -SyncRoots @() -Force\n"
        "$check = Test-CleanupPlan -Plan $PythonPlan\n"
        "$canon = @(Get-Content -LiteralPath $ValuesPath -Raw -Encoding UTF8 | ConvertFrom-Json | ForEach-Object"
        " { ConvertTo-CanonicalJson -Value $_ })\n"
        "[ordered]@{ built = $built.plan_sha256; pythonValid = $check.Valid; reason = $check.Reason; canon = $canon }"
        " | ConvertTo-Json -Compress\n",
        encoding="utf-8",
    )
    verdict = json.loads(pwsh(script, str(SCRIPTS), str(items_file), str(out_plan), str(python_plan), str(values_file)))
    assert verdict["pythonValid"] is True, verdict["reason"]
    assert verdict["canon"] == [gp.canonical_json(value) for value in values]
    loaded = gp.load_approved_plan(out_plan, verdict["built"])
    assert loaded["plan_sha256"] == verdict["built"]
    selected = gp.approved_git_items(loaded, "local", "origin")
    assert [item["id"] for item in selected] == ["i-1"]
    python_loaded = gp.load_approved_plan(python_plan, gp.plan_sha256(tricky_plan(items)))
    assert [item["id"] for item in gp.approved_git_items(python_loaded, "local", "origin")] == ["i-1"]


@needs_pwsh
def test_a_plan_written_with_a_different_timestamp_spelling_hashes_like_powershell(tmp_path: Path):
    item = plan_item("i-1", "refs/heads/feature/one", "a" * 40, decided_utc="2026-01-01T00:00:00Z")
    document = tricky_plan([item])
    document["created_utc"] = "2026-01-01T00:00:00.5Z"
    document["plan_sha256"] = "0" * 64
    source = tmp_path / "plan.json"
    source.write_text(json.dumps(document), encoding="utf-8")
    script = tmp_path / "hash.ps1"
    script.write_text(
        "param($Scripts, $Plan)\n"
        ". (Join-Path $Scripts 'plan.ps1')\n"
        "$loaded = Get-Content -LiteralPath $Plan -Raw -Encoding UTF8 | ConvertFrom-Json\n"
        "Get-PlanHash -Plan $loaded\n",
        encoding="utf-8",
    )
    powershell_hash = pwsh(script, str(SCRIPTS), str(source))
    normalized = gp._normalize_loaded(json.loads(source.read_text(encoding="utf-8")))
    assert gp.plan_sha256(normalized) == powershell_hash
    for ambiguous in ("2026-01-01T00:00:00+02:00", "2026-01-01T00:00:00", "2026-13-45T00:00:00Z"):
        with pytest.raises(gp.PlanRefusal):
            gp._normalize_loaded({"x": ambiguous})


def test_a_plan_with_duplicate_keys_floats_or_a_bom_is_handled_strictly(tmp_path: Path):
    entries = tricky_plan([plan_item("i-1", "refs/heads/x", "a" * 40)])
    text = json.dumps(entries)
    path = tmp_path / "plan.json"
    path.write_bytes(b"\xef\xbb\xbf" + text.encode("utf-8"))
    assert gp.load_approved_plan(path, entries["plan_sha256"])["plan_sha256"] == entries["plan_sha256"]
    duplicate = text.replace('"version": 2', '"version": 2, "Version": 2')
    path.write_text(duplicate, encoding="utf-8")
    with pytest.raises(gp.PlanRefusal):
        gp.load_approved_plan(path, entries["plan_sha256"])
    path.write_text(text.replace('"bytes": null', '"bytes": 1.5'), encoding="utf-8")
    with pytest.raises(gp.PlanRefusal):
        gp.load_approved_plan(path, entries["plan_sha256"])
    path.write_text("{ not json", encoding="utf-8")
    with pytest.raises(gp.PlanRefusal):
        gp.load_approved_plan(path, entries["plan_sha256"])


@needs_pwsh
def test_python_log_lines_are_byte_identical_to_the_powershell_writer_and_readable_by_it(tmp_path: Path):
    stamp = datetime(2026, 1, 2, 3, 4, 5, 678901, tzinfo=UTC)
    refs = ["refs/heads/feature/ok", "refs/heads/feature/credentials-fix", "refs/heads/feature/caf\u00e9"]
    script = tmp_path / "log.ps1"
    script.write_text(
        "param($Scripts, $Root, $Plan)\n"
        ". (Join-Path $Scripts 'plan.ps1')\n"
        ". (Join-Path $Scripts 'execution_log.ps1')\n"
        "$script:ExecutionLogClock = { $kind = [System.DateTimeKind]::Utc;"
        " [datetime]::new(2026,1,2,3,4,5,678,$kind).AddTicks(9010) }\n"
        "$python = New-ExecutionLog -Root (Join-Path $Root 'python') -RunId 'run-compat'\n"
        "$native = New-ExecutionLog -Root (Join-Path $Root 'native') -RunId 'run-compat'\n"
        "[ordered]@{ python = $python.Path; native = $native.Path } | ConvertTo-Json -Compress\n",
        encoding="utf-8",
    )
    for side in ("python", "native"):
        (tmp_path / side).mkdir()
    paths = json.loads(pwsh(script, str(SCRIPTS), str(tmp_path), "unused"))
    journal = gp.ExecutionJournal(paths["python"], "lot-compat", clock=lambda: stamp)
    for index, ref in enumerate(refs):
        item = f"i-{index}"
        attempt = journal.attempt(item, ref, "C:/cold/backup.bundle")
        journal.result(item, ref, "ok", "deleted: line\twith\x01control", "C:/cold/backup.bundle", attempt)
    journal.result("i-9", refs[0], "refused", None, None, None)
    reader = tmp_path / "read.ps1"
    reader.write_text(
        "param($Scripts, $Native, $PythonLog)\n"
        ". (Join-Path $Scripts 'plan.ps1')\n"
        ". (Join-Path $Scripts 'execution_log.ps1')\n"
        "$script:ExecutionLogClock = { $kind = [System.DateTimeKind]::Utc;"
        " [datetime]::new(2026,1,2,3,4,5,678,$kind).AddTicks(9010) }\n"
        "function New-LogObject($Path) {\n"
        "  [pscustomobject]@{ Kind = 'execution-log'; Schema = 1; RunId = 'run-compat'; Root = '';"
        " Directory = (Split-Path -Parent $Path); Path = $Path }\n"
        "}\n"
        "$nativeLog = New-LogObject $Native\n"
        "$pythonLog = New-LogObject $PythonLog\n"
        "$accent = [char]0xe9\n"
        "$refs = @('refs/heads/feature/ok', 'refs/heads/feature/credentials-fix', \"refs/heads/feature/caf$accent\")\n"
        "$common = @{ Log = $nativeLog; Lot = 'lot-compat'; Action = 'branch-delete' }\n"
        "$cold = 'C:/cold/backup.bundle'\n"
        '$reason = "deleted: line`twith$([char]1)control"\n'
        "for ($i = 0; $i -lt 3; $i++) {\n"
        '  $id = "i-$i"\n'
        "  $attempt = [guid]::NewGuid().ToString('N')\n"
        "  Add-ExecutionLogEntry @common -Path $refs[$i] -Backup $cold -Status unknown -Reason 'attempt'"
        " -PlanItemId $id -AttemptId $attempt -Phase attempt | Out-Null\n"
        "  Add-ExecutionLogEntry @common -Path $refs[$i] -Backup $cold -Status ok -Reason $reason"
        " -PlanItemId $id -AttemptId $attempt -Phase result | Out-Null\n"
        "}\n"
        "Add-ExecutionLogEntry @common -Path $refs[0] -Status refused -PlanItemId 'i-9' | Out-Null\n"
        "$content = Read-ExecutionLog -Log $pythonLog\n"
        "[ordered]@{\n"
        "  corrupt = $content.Corrupt; tail = $content.TruncatedTail; count = @($content.Entries).Count\n"
        "  stop = (Test-BatchShouldStop -Log $pythonLog -Lot 'lot-compat')\n"
        "  open = (Get-ExecutionLogSummary -Log $pythonLog).OpenAttempts\n"
        "  nativeLines = [System.IO.File]::ReadAllText($Native, (New-Object System.Text.UTF8Encoding($false)))\n"
        "} | ConvertTo-Json -Compress\n",
        encoding="utf-8",
    )
    verdict = json.loads(pwsh(reader, str(SCRIPTS), paths["native"], paths["python"]))
    assert verdict["corrupt"] == 0 and verdict["tail"] is False and verdict["count"] == 7
    assert verdict["stop"] is False and verdict["open"] == 0
    python_lines = Path(paths["python"]).read_text(encoding="utf-8").splitlines()
    native_lines = verdict["nativeLines"].splitlines()
    assert len(python_lines) == len(native_lines) == 7
    for left, right in zip(python_lines, native_lines, strict=True):
        left_record, right_record = json.loads(left), json.loads(right)
        left_record.pop("attempt_id", None)
        right_record.pop("attempt_id", None)
        assert left_record == right_record
        assert re.sub(r',"attempt_id":"[0-9a-f]{32}"', "", left) == re.sub(r',"attempt_id":"[0-9a-f]{32}"', "", right)
    redacted = json.loads(python_lines[2])
    assert redacted["path"] is None and redacted["path_redacted"] is True and redacted["path_segments"] == 4
    raw = Path(paths["python"]).read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf") and b"\r" not in raw and raw.endswith(b"\n")


@needs_pwsh
def test_the_powershell_checker_sees_a_python_failure_and_an_open_attempt(tmp_path: Path):
    script = tmp_path / "create.ps1"
    script.write_text(
        "param($Scripts, $Root)\n"
        ". (Join-Path $Scripts 'plan.ps1')\n"
        ". (Join-Path $Scripts 'execution_log.ps1')\n"
        "(New-ExecutionLog -Root $Root -RunId 'run-stop').Path\n",
        encoding="utf-8",
    )
    log_path = pwsh(script, str(SCRIPTS), str(tmp_path))
    journal = gp.ExecutionJournal(log_path, "lot-stop")
    assert journal.should_stop() is False
    attempt = journal.attempt("i-1", "refs/heads/x", None)
    assert journal.should_stop() is True
    check = tmp_path / "check.ps1"
    check.write_text(
        "param($Scripts, $Path)\n"
        ". (Join-Path $Scripts 'plan.ps1')\n"
        ". (Join-Path $Scripts 'execution_log.ps1')\n"
        "$log = [pscustomobject]@{ Kind = 'execution-log'; Schema = 1; RunId = 'run-stop'; Root = '';"
        " Directory = ''; Path = $Path }\n"
        "$summary = Get-ExecutionLogSummary -Log $log\n"
        "[ordered]@{ stop = (Test-BatchShouldStop -Log $log -Lot 'lot-stop'); open = $summary.OpenAttempts }"
        " | ConvertTo-Json -Compress\n",
        encoding="utf-8",
    )
    assert json.loads(pwsh(check, str(SCRIPTS), log_path)) == {"stop": True, "open": 1}
    journal.result("i-1", "refs/heads/x", "failed", "boom", None, attempt)
    assert json.loads(pwsh(check, str(SCRIPTS), log_path))["stop"] is True
    assert json.loads(pwsh(check, str(SCRIPTS), log_path))["open"] == 0


def test_a_truncated_tail_is_repaired_the_way_the_powershell_writer_does(tmp_path: Path):
    path = make_log(tmp_path)
    journal = gp.ExecutionJournal(path, "lot-tail", clock=lambda: datetime(2026, 1, 1, tzinfo=UTC))
    journal.result("i-1", "refs/heads/a", "ok", None, None, None)
    with path.open("ab") as handle:
        handle.write(b'{"lot":"lot-tail","sta')
    assert journal.should_stop() is True
    journal.result("i-2", "refs/heads/b", "ok", None, None, None)
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert [line["plan_item_id"] for line in lines] == ["i-1", None, "i-2"]
    assert lines[1]["action"] == "skip" and lines[1]["reason"] == "truncated-tail-discarded"
    assert path.read_bytes().endswith(b"\n")


def test_the_projects_reference_documents_the_approved_plan_flow_and_drops_the_unsafe_recipes():
    text = (ROOT / "references" / "projects.md").read_text(encoding="utf-8")
    for required in (
        "--plan",
        "--expected-plan-sha256",
        "--execution-log",
        "plan-has-pending",
        "ConvertTo-CanonicalJson",
        "git-update-ref-delete",
        "git-push-delete",
        "--confirmed-by",
        "orphan_bundle",
        "embedded-floor",
        "for-each-ref",
    ):
        assert required in text, required
    for forbidden in ("submodule deinit", "likewise a manual action", "after confirmation delete each with"):
        assert forbidden not in text, forbidden
    assert "`delete` has no `--branch` selector" in text
    assert "Mention the prune options" not in text
