from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from test_projects_git import (
    FakeGh,
    Recorder,
    commit,
    delete_args,
    git,
    gp,
    make_log,
    new_repo,
    plan_item,
    quiet_probes,
    run_cli,
    write_plan,
)

OWNER = "owner-order"
OWNER_NO_LOOKUP = "owner-order, no-pr-lookup"
OPEN_GUARD = {"blocked": False, "reasons": []}
UNRELATED_OID = "0123456789abcdef0123456789abcdef01234567"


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


def unavailable() -> FakeGh:
    gh = FakeGh()
    gh.unavailable = True
    return gh


def exclusive_branch(repo: Path, name: str, commits: int = 2) -> str:
    git(repo, "switch", "-q", "-c", name, "main")
    tip = ""
    for index in range(commits):
        tip = commit(repo, f"{name.replace('/', '-')}-{index}.txt", text=f"{name} {index}")
    git(repo, "switch", "-q", "main")
    commit(repo, f"main-after-{name.replace('/', '-')}.txt")
    proc = subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor", tip, "main"], check=False)
    assert proc.returncode == 1
    return tip


def owner_items(names_and_oids: list[tuple[str, str]], rule: str = OWNER, prefix: str = "refs/heads/"):
    return [
        plan_item(f"o{index}", f"{prefix}{name}", oid, rule=rule) for index, (name, oid) in enumerate(names_and_oids)
    ]


def log_lines(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def run_local(
    repo: Path,
    tmp_path: Path,
    cold_root: Path,
    items: list[dict[str, Any]],
    pr_lookup: Any = None,
    git_runner: Any = gp.run_git,
) -> tuple[dict[str, Any], Path]:
    plan_file = tmp_path / "plan.json"
    digest = write_plan(plan_file, items)
    log = make_log(tmp_path)
    result = gp.run_approved_deletion(
        repo,
        plan_path=plan_file,
        expected_sha256=digest,
        backup_dir=cold_root / "backup",
        base="main",
        pr_lookup=pr_lookup if pr_lookup is not None else FakeGh(),
        journal=gp.ExecutionJournal(log, "test-lot"),
        apply=True,
        cold_storage_root=cold_root,
        guard=lambda _repo: OPEN_GUARD,
        git=git_runner,
    )
    return result, log


def test_an_owner_ordered_branch_with_exclusive_commits_is_deleted_after_a_verified_bundle(
    repo: Path, tmp_path: Path, cold_root: Path
):
    tips = {name: exclusive_branch(repo, name) for name in ("colleague/wip", "archive/old-idea")}
    recorder = Recorder()
    result, log = run_local(repo, tmp_path, cold_root, owner_items(list(tips.items())), git_runner=recorder)
    report = result["report"]
    assert result["refusals"] == [] and report["aborted"] is None
    assert sorted(report["deleted"]) == sorted(f"refs/heads/{name}" for name in tips)
    assert recorder.index("bundle", "create") < recorder.index("bundle", "verify") < recorder.index("update-ref", "-d")
    assert recorder.index("branch") == -1
    for name, tip in tips.items():
        assert ("update-ref", "-d", f"refs/heads/{name}", tip) in recorder.calls
        assert git(repo, "branch", "--list", name) == ""
    manifest = json.loads(Path(report["manifest"]).read_text(encoding="utf-8"))
    assert {entry["rule"] for entry in manifest["entries"]} == {5}
    assert all(entry["owner_order"] is True and entry["no_pr_lookup"] is False for entry in manifest["entries"])
    assert all("no merged PR" in entry["evidence"] for entry in manifest["entries"])
    assert all(entry["head_ref_oid"] is None for entry in manifest["entries"])
    plan_items = result["plan"]["items"]
    assert {item["delete_flag"] for item in plan_items} == {"-D"}
    assert {item["method"] for item in plan_items} == {"update-ref"}
    listed = git(repo, "bundle", "list-heads", report["bundle"])
    restored = tmp_path / "restored"
    restored.mkdir()
    git(restored, "init", "-q")
    for name, tip in tips.items():
        assert f"{tip} refs/heads/{name}" in listed
        git(restored, "fetch", "-q", report["bundle"], f"refs/heads/{name}:refs/heads/{name}")
        assert git(restored, "rev-parse", f"refs/heads/{name}") == tip
        assert git(restored, "show", f"{tip}:{name.replace('/', '-')}-1.txt") == f"{name} 1"
    phases = [(line["plan_item_id"], line.get("phase"), line["status"]) for line in log_lines(log)]
    assert phases == [
        ("o0", "attempt", "unknown"),
        ("o0", "result", "ok"),
        ("o1", "attempt", "unknown"),
        ("o1", "result", "ok"),
    ]


def test_the_same_branch_without_the_token_is_refused_as_before(repo: Path, tmp_path: Path, cold_root: Path):
    tip = exclusive_branch(repo, "colleague/wip")
    items = [plan_item("o0", "refs/heads/colleague/wip", tip, rule="manual note")]
    result, log = run_local(repo, tmp_path, cold_root, items)
    assert result["report"]["applied"] is False
    assert "no merged PR" in result["refusals"][0]["reason"]
    assert git(repo, "rev-parse", "refs/heads/colleague/wip") == tip
    assert not (cold_root / "backup").exists()
    assert [line["status"] for line in log_lines(log)] == ["refused"]


@pytest.mark.parametrize("case", ["release", "base", "checked-out", "case-variant", "open-head", "open-base"])
def test_the_never_list_wins_over_an_owner_order(repo: Path, tmp_path: Path, cold_root: Path, case: str):
    gh = FakeGh()
    if case == "release":
        ref, oid = "refs/heads/release/x", exclusive_branch(repo, "release/x")
    elif case == "base":
        ref, oid = "refs/heads/main", git(repo, "rev-parse", "main")
    elif case == "checked-out":
        oid = exclusive_branch(repo, "feature/busy")
        git(repo, "worktree", "add", "-q", str(tmp_path / "busy-tree"), "feature/busy")
        ref = "refs/heads/feature/busy"
    elif case == "case-variant":
        oid = exclusive_branch(repo, "feature/case")
        ref = "refs/heads/Feature/Case"
    else:
        oid = exclusive_branch(repo, "feature/open")
        ref = "refs/heads/feature/open"
        if case == "open-head":
            gh.add(7, "feature/open", "main", "OPEN", oid)
        else:
            gh.add(8, "feature/child", "feature/open", "OPEN", UNRELATED_OID)
    items = [plan_item("o0", ref, oid, rule=OWNER_NO_LOOKUP)]
    result, log = run_local(repo, tmp_path, cold_root, items, pr_lookup=gh)
    assert result["report"]["applied"] is False
    assert result["refusals"][0]["reason"].startswith("never")
    assert not (cold_root / "backup").exists()
    assert [line["status"] for line in log_lines(log)] == ["refused"]
    if case != "case-variant":
        assert git(repo, "rev-parse", ref) == oid


def test_a_moved_branch_is_refused_even_with_an_owner_order(repo: Path, tmp_path: Path, cold_root: Path):
    tip = exclusive_branch(repo, "colleague/wip")
    git(repo, "switch", "-q", "colleague/wip")
    moved = commit(repo, "moved.txt")
    git(repo, "switch", "-q", "main")
    items = owner_items([("colleague/wip", tip)], rule=OWNER_NO_LOOKUP)
    result, _log = run_local(repo, tmp_path, cold_root, items)
    assert "approved identity" in result["refusals"][0]["reason"]
    assert git(repo, "rev-parse", "refs/heads/colleague/wip") == moved


@pytest.mark.parametrize("name", ["release/x", "colleague/wip"])
def test_an_owner_order_is_refused_when_the_guards_did_not_run(repo: Path, tmp_path: Path, cold_root: Path, name: str):
    tip = exclusive_branch(repo, name)
    plan_file = tmp_path / "plan.json"
    digest = write_plan(plan_file, owner_items([(name, tip)], rule=OWNER_NO_LOOKUP))
    prepared = gp.prepare_approved_deletion(
        repo,
        plan_file,
        digest,
        cold_root / "backup",
        base="missing-base",
        pr_lookup=unavailable(),
        cold_storage_root=cold_root,
    )
    assert prepared["ok"] is False and prepared["items"] == []
    assert prepared["refusals"][0]["reason"] == "base ref not resolvable"


def test_a_missing_ref_is_refused_even_with_an_owner_order(repo: Path, tmp_path: Path, cold_root: Path):
    items = owner_items([("colleague/gone", UNRELATED_OID)], rule=OWNER_NO_LOOKUP)
    result, _log = run_local(repo, tmp_path, cold_root, items)
    assert result["refusals"][0]["reason"] == "branch ref not found"


def test_an_unavailable_pr_lookup_needs_the_no_pr_lookup_token(repo: Path, tmp_path: Path, cold_root: Path):
    tip = exclusive_branch(repo, "colleague/wip")
    refused, _log = run_local(repo, tmp_path, cold_root, owner_items([("colleague/wip", tip)]), unavailable())
    assert refused["refusals"][0]["reason"] == "PR lookup unavailable"
    assert git(repo, "rev-parse", "refs/heads/colleague/wip") == tip
    second = tmp_path / "second"
    second.mkdir()
    cold = second / "cold"
    cold.mkdir()
    allowed, log = run_local(
        repo, second, cold, owner_items([("colleague/wip", tip)], rule=OWNER_NO_LOOKUP), unavailable()
    )
    assert allowed["refusals"] == [] and allowed["report"]["aborted"] is None
    assert allowed["report"]["deleted"] == ["refs/heads/colleague/wip"]
    manifest = json.loads(Path(allowed["report"]["manifest"]).read_text(encoding="utf-8"))
    assert manifest["entries"][0]["no_pr_lookup"] is True
    assert manifest["entries"][0]["evidence"].endswith("PR lookup unavailable")
    assert [line["status"] for line in log_lines(log)] == ["unknown", "ok"]


def test_a_waived_lookup_still_stops_on_an_open_pr_when_the_lookup_answers(repo: Path, tmp_path: Path, cold_root: Path):
    tip = exclusive_branch(repo, "colleague/wip")
    calls = {"count": 0}
    gh = FakeGh()

    def flaky(repo_arg, *, head=None, base=None):
        calls["count"] += 1
        if calls["count"] <= 2:
            return None
        gh.prs = [
            {
                "number": 3,
                "state": "OPEN",
                "headRefName": "colleague/wip",
                "headRefOid": tip,
                "baseRefName": "main",
                "mergeCommit": None,
            }
        ]
        return gh(repo_arg, head=head, base=base)

    result, _log = run_local(
        repo, tmp_path, cold_root, owner_items([("colleague/wip", tip)], rule=OWNER_NO_LOOKUP), flaky
    )
    assert "open PR" in result["report"]["aborted"]
    assert git(repo, "rev-parse", "refs/heads/colleague/wip") == tip


def test_a_safe_branch_with_the_token_keeps_its_rule(repo: Path, tmp_path: Path, cold_root: Path):
    git(repo, "switch", "-q", "-c", "feature/done", "main")
    tip = commit(repo, "done.txt")
    git(repo, "switch", "-q", "main")
    git(repo, "merge", "-q", "--no-ff", "-m", "merge done", "feature/done")
    result, _log = run_local(repo, tmp_path, cold_root, owner_items([("feature/done", tip)], rule=OWNER_NO_LOOKUP))
    assert result["report"]["aborted"] is None
    item = result["plan"]["items"][0]
    assert item["rule"] == 1 and item["owner_order"] is False and item["no_pr_lookup"] is False
    assert result["plan"]["approval"]["items"]["refs/heads/feature/done"] == {"id": "o0", "oid": tip}


def test_the_token_changes_the_plan_hash_and_a_tampered_token_is_refused(repo: Path, tmp_path: Path, cold_root: Path):
    tip = exclusive_branch(repo, "colleague/wip")
    plain = tmp_path / "plain.json"
    owner = tmp_path / "owner.json"
    plain_digest = write_plan(plain, [plan_item("o0", "refs/heads/colleague/wip", tip)])
    owner_digest = write_plan(owner, owner_items([("colleague/wip", tip)]))
    assert plain_digest != owner_digest
    document = json.loads(plain.read_text(encoding="utf-8"))
    document["items"][0]["rule"] = OWNER_NO_LOOKUP
    plain.write_text(json.dumps(document), encoding="utf-8")
    tampered = gp.prepare_approved_deletion(
        repo, plain, plain_digest, cold_root / "backup", base="main", pr_lookup=FakeGh(), cold_storage_root=cold_root
    )
    assert tampered["ok"] is False and tampered["errors"] == ["plan-hash-mismatch"]
    assert git(repo, "rev-parse", "refs/heads/colleague/wip") == tip


@pytest.mark.parametrize(
    ("rule", "expected"),
    [
        ("owner-order", (True, False)),
        ("owner-order;no-pr-lookup", (True, True)),
        ("  owner-order,\tno-pr-lookup;", (True, True)),
        ("owner-order artifact-of:x links-unlinked", (True, False)),
        ("no-pr-lookup", (False, False)),
        ("Owner-Order no-pr-lookup", (False, False)),
        ("owner-orders", (False, False)),
        (None, (False, False)),
    ],
)
def test_tokens_are_exact_and_case_sensitive(rule: Any, expected: tuple[bool, bool]):
    plan = {"items": [plan_item("o0", "refs/heads/x", "a" * 40, rule=rule)]}
    selected = gp.approved_git_items(plan, "local", "origin")
    assert (selected[0]["owner_order"], selected[0]["no_pr_lookup"]) == expected


def test_the_token_on_another_action_is_ignored(repo: Path, tmp_path: Path, cold_root: Path):
    tip = exclusive_branch(repo, "colleague/wip")
    other = exclusive_branch(repo, "colleague/manual")
    items = [
        *owner_items([("colleague/wip", tip)]),
        plan_item("m0", "refs/heads/colleague/manual", other, action="git-branch-delete", rule=OWNER_NO_LOOKUP),
        plan_item("f0", "C:/data/cache", "0" * 40, action="delete", rule=OWNER_NO_LOOKUP),
    ]
    result, _log = run_local(repo, tmp_path, cold_root, items)
    assert result["refusals"] == [] and result["report"]["deleted"] == ["refs/heads/colleague/wip"]
    assert git(repo, "rev-parse", "refs/heads/colleague/manual") == other


def test_the_batch_stops_at_the_first_failed_owner_ordered_item(repo: Path, tmp_path: Path, cold_root: Path):
    tips = [(name, exclusive_branch(repo, name)) for name in ("old/one", "old/two", "old/three")]
    calls = {"count": 0}

    def fail_second(repo_arg, *args, **kwargs):
        if args[:2] == ("update-ref", "-d"):
            calls["count"] += 1
            if calls["count"] == 2:
                return subprocess.CompletedProcess(args, 1, "", "forced failure")
        return gp.run_git(repo_arg, *args, **kwargs)

    result, log = run_local(repo, tmp_path, cold_root, owner_items(tips), git_runner=fail_second)
    assert result["report"]["aborted"] and result["report"]["deleted"] == ["refs/heads/old/one"]
    for name, tip in tips[1:]:
        assert git(repo, "rev-parse", f"refs/heads/{name}") == tip
    statuses = [(line["plan_item_id"], line.get("phase"), line["status"]) for line in log_lines(log)]
    assert statuses == [
        ("o0", "attempt", "unknown"),
        ("o0", "result", "ok"),
        ("o1", "attempt", "unknown"),
        ("o1", "result", "failed"),
    ]


def test_rule_5_cannot_be_planned_or_executed_without_the_signed_owner_order(
    repo: Path, cold_root: Path, tmp_path: Path
):
    tip = exclusive_branch(repo, "colleague/wip")
    classified = gp.classify_branch(repo, "colleague/wip", "main", FakeGh())
    forged = dict(classified, rule=5, delete_flag="-D", status="owner-order", owner_order=True, no_pr_lookup=False)
    plain_approval = {"plan_sha256": "a" * 64, "items": {forged["ref"]: {"id": "o0", "oid": tip}}}
    for approval in (None, plain_approval):
        plan = gp.plan_branch_deletion(
            repo, [forged], cold_root / "backup", cold_storage_root=cold_root, approval=approval
        )
        assert plan["ok"] is False and "owner order" in plan["errors"][0]
    approval = {"plan_sha256": "a" * 64, "items": {forged["ref"]: {"id": "o0", "oid": tip, "owner_order": True}}}
    plan = gp.plan_branch_deletion(repo, [forged], cold_root / "backup", cold_storage_root=cold_root, approval=approval)
    assert plan["ok"] is True
    stripped = dict(plan, approval=plain_approval)
    journal = gp.ExecutionJournal(make_log(tmp_path), "test-lot")
    report = gp.execute_deletion_plan(repo, stripped, apply=True, guard=lambda _repo: OPEN_GUARD, journal=journal)
    assert "approved plan" in report["aborted"]
    waived = dict(plan, items=[dict(plan["items"][0], no_pr_lookup=True)])
    report = gp.execute_deletion_plan(repo, waived, apply=True, guard=lambda _repo: OPEN_GUARD, journal=journal)
    assert "approved plan" in report["aborted"]
    assert git(repo, "rev-parse", "refs/heads/colleague/wip") == tip
    assert not (cold_root / "backup").exists()


def test_the_cli_deletes_an_owner_ordered_branch_without_a_pr_lookup(
    repo: Path, tmp_path: Path, cold_root: Path, monkeypatch, capsys
):
    monkeypatch.setattr(gp, "gh_pr_lookup", unavailable())
    tip = exclusive_branch(repo, "colleague/wip")
    plan_file = tmp_path / "plan.json"
    digest = write_plan(plan_file, owner_items([("colleague/wip", tip)], rule=OWNER_NO_LOOKUP))
    log = make_log(tmp_path)
    confirm = ["--confirmed-closed", str(repo), "--confirmed-by", "the repository owner", "--window-seconds", "0"]
    args = delete_args(repo, cold_root, plan_file, digest, log, "--apply", *confirm)
    code, payload = run_cli(capsys, *args)
    assert code == 0 and payload["report"]["deleted"] == ["refs/heads/colleague/wip"]
    wrong = delete_args(repo, cold_root, plan_file, "0" * 64, log, "--apply", *confirm)
    code, payload = run_cli(capsys, *wrong)
    assert code == 2 and "expected-hash-mismatch" in payload["report"]["aborted"]


@pytest.fixture
def remote_pair(tmp_path: Path):
    origin = tmp_path / "origin.git"
    origin.mkdir()
    git(origin, "init", "-q", "--bare", "-b", "main")
    work = new_repo(tmp_path / "work")
    git(work, "remote", "add", "origin", str(origin))
    git(work, "push", "-q", "origin", "main")
    tip = exclusive_branch(work, "archive/bitbucket-only")
    git(work, "push", "-q", "origin", "main", "archive/bitbucket-only")
    git(work, "fetch", "-q", "origin")
    return origin, work, tip


def remote_heads(origin: Path) -> dict[str, str]:
    lines = git(origin, "for-each-ref", "--format=%(refname) %(objectname)", "refs/heads").splitlines()
    return dict(line.split(" ") for line in lines)


def run_remote(work: Path, tmp_path: Path, items: list[dict[str, Any]], pr_lookup: Any, git_runner: Any = gp.run_git):
    cold = tmp_path / "cold-remote"
    cold.mkdir(exist_ok=True)
    plan_file = tmp_path / "remote-plan.json"
    digest = write_plan(plan_file, items)
    log = make_log(tmp_path, "run-remote")
    result = gp.run_approved_deletion(
        work,
        plan_path=plan_file,
        expected_sha256=digest,
        backup_dir=cold / "backup",
        base="origin/main",
        scope="remote",
        pr_lookup=pr_lookup,
        journal=gp.ExecutionJournal(log, "test-lot"),
        apply=True,
        cold_storage_root=cold,
        git=git_runner,
    )
    return result, log


def remote_item(tip: str, rule: str) -> list[dict[str, Any]]:
    return [plan_item("r0", "refs/remotes/origin/archive/bitbucket-only", tip, action="git-push-delete", rule=rule)]


def test_a_remote_owner_order_without_a_pr_lookup_deletes_with_a_lease(remote_pair, tmp_path: Path):
    origin, work, tip = remote_pair
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    refused, _log = run_remote(work, tmp_path / "a", remote_item(tip, OWNER), unavailable())
    assert refused["refusals"][0]["reason"] == "PR lookup unavailable"
    assert remote_heads(origin)["refs/heads/archive/bitbucket-only"] == tip
    recorder = Recorder()
    result, log = run_remote(work, tmp_path / "b", remote_item(tip, OWNER_NO_LOOKUP), unavailable(), recorder)
    report = result["report"]
    assert report["aborted"] is None and report["final_check"]["ok"] is True
    assert "refs/heads/archive/bitbucket-only" not in remote_heads(origin)
    push = next(call for call in recorder.calls if call[0] == "push")
    assert f"--force-with-lease=refs/heads/archive/bitbucket-only:{tip}" in push
    assert f"{tip} refs/remotes/origin/archive/bitbucket-only" in git(work, "bundle", "list-heads", report["bundle"])
    manifest = json.loads(Path(report["manifest"]).read_text(encoding="utf-8"))
    assert manifest["entries"][0]["rule"] == 5 and manifest["entries"][0]["owner_order"] is True
    assert [(line.get("phase"), line["status"]) for line in log_lines(log)] == [
        ("attempt", "unknown"),
        ("result", "ok"),
    ]


def test_a_moved_remote_is_refused_even_with_an_owner_order(remote_pair, tmp_path: Path):
    origin, work, tip = remote_pair
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(origin), str(other)], capture_output=True, check=True)
    git(other, "switch", "-q", "archive/bitbucket-only")
    moved = commit(other, "moved.txt")
    git(other, "push", "-q", "origin", "archive/bitbucket-only")
    result, _log = run_remote(work, tmp_path, remote_item(tip, OWNER_NO_LOOKUP), unavailable())
    assert "changed after fetch" in result["report"]["aborted"]
    assert remote_heads(origin)["refs/heads/archive/bitbucket-only"] == moved


def test_the_lease_still_rejects_a_racing_push_for_a_waived_lookup(remote_pair, tmp_path: Path):
    origin, work, tip = remote_pair
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(origin), str(other)], capture_output=True, check=True)
    git(other, "switch", "-q", "archive/bitbucket-only")
    state: dict[str, str] = {}

    def race(args: tuple[str, ...]) -> None:
        if args and args[0] == "push" and "moved" not in state:
            state["moved"] = commit(other, "raced.txt")
            git(other, "push", "-q", "origin", "archive/bitbucket-only")

    outcome = gp.delete_remote_branch(
        work,
        "origin",
        "archive/bitbucket-only",
        tip,
        pr_lookup=unavailable(),
        git=Recorder(before=race),
        pr_lookup_waived=True,
    )
    assert outcome["ok"] is False
    assert remote_heads(origin)["refs/heads/archive/bitbucket-only"] == state["moved"]
    refused = gp.delete_remote_branch(work, "origin", "archive/bitbucket-only", tip, pr_lookup=unavailable())
    assert refused["ok"] is False and refused["reason"] == "PR lookup unavailable"


def raw(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=False)


def test_a_shallow_repository_refuses_every_owner_order(tmp_path: Path, cold_root: Path):
    upstream = new_repo(tmp_path / "upstream")
    for index in range(3):
        commit(upstream, f"hist-{index}.txt")
    shallow = tmp_path / "shallow"
    subprocess.run(["git", "clone", "-q", "--depth", "1", f"file://{upstream.as_posix()}", str(shallow)], check=True)
    assert git(shallow, "rev-parse", "--is-shallow-repository") == "true"
    git(shallow, "switch", "-q", "-c", "colleague/wip")
    tip = commit(shallow, "exclusive.txt", text="only here")
    git(shallow, "switch", "-q", "main")
    result, _log = run_local(shallow, tmp_path, cold_root, owner_items([("colleague/wip", tip)]))
    assert "shallow-repository" in result["plan"]["errors"]
    assert result["report"]["applied"] is False and result["report"]["deleted"] == []
    assert git(shallow, "rev-parse", "refs/heads/colleague/wip") == tip
    assert not (cold_root / "backup").exists()


def test_a_failed_restore_test_aborts_before_any_delete_and_keeps_the_bundle(
    repo: Path, tmp_path: Path, cold_root: Path
):
    tip = exclusive_branch(repo, "colleague/wip")
    recorder = Recorder(fail_prefix=("fetch", "-q", "--no-tags"))
    result, log = run_local(repo, tmp_path, cold_root, owner_items([("colleague/wip", tip)]), git_runner=recorder)
    report = result["report"]
    assert report["aborted"].startswith("bundle restore test failed")
    assert recorder.index("update-ref", "-d") == -1
    assert git(repo, "rev-parse", "refs/heads/colleague/wip") == tip
    assert Path(report["bundle"]).is_file() and report["orphan_bundle"] == report["bundle"]
    assert not list(cold_root.glob("restore-test-*"))
    assert log_lines(log) == []


def test_the_restore_test_runs_for_every_rule_and_cleans_up(repo: Path, tmp_path: Path, cold_root: Path):
    tip = exclusive_branch(repo, "colleague/wip")
    recorder = Recorder()
    result, _log = run_local(repo, tmp_path, cold_root, owner_items([("colleague/wip", tip)]), git_runner=recorder)
    events = [event["event"] for event in result["report"]["events"]]
    assert events.index("list-heads") < events.index("restore-test") < events.index("manifest")
    assert recorder.index("fetch", "-q", "--no-tags") < recorder.index("update-ref", "-d")
    assert not list(cold_root.glob("restore-test-*"))


@pytest.mark.parametrize("mode", ["rebase", "bisect"])
def test_a_branch_under_rebase_or_bisect_in_a_linked_worktree_is_in_use(
    repo: Path, tmp_path: Path, cold_root: Path, mode: str
):
    tip = exclusive_branch(repo, "colleague/wip")
    commit(repo, "colleague-wip-0.txt", text="conflict on main")
    tree = tmp_path / "busy-tree"
    if mode == "rebase":
        git(repo, "worktree", "add", "-q", str(tree), "colleague/wip")
        assert raw(tree, "rebase", "main").returncode != 0
    else:
        git(repo, "worktree", "add", "-q", "--detach", str(tree), "main")
        git(tree, "switch", "-q", "colleague/wip")
        raw(tree, "bisect", "start", "colleague/wip", "main")
    used = gp.branches_in_use(repo)
    assert used is not None and "refs/heads/colleague/wip" in used
    result, _log = run_local(repo, tmp_path, cold_root, owner_items([("colleague/wip", tip)]))
    assert result["refusals"][0]["reason"] == "never: checked out in a worktree"
    assert git(repo, "rev-parse", "refs/heads/colleague/wip") == tip
    assert gp.delete_local_branch(repo, "colleague/wip", tip)["reason"] == "checked out in a worktree"


def test_a_branch_under_rebase_in_the_main_worktree_is_in_use(repo: Path):
    exclusive_branch(repo, "colleague/wip")
    commit(repo, "colleague-wip-0.txt", text="conflict on main")
    git(repo, "switch", "-q", "colleague/wip")
    assert raw(repo, "rebase", "main").returncode != 0
    used = gp.branches_in_use(repo)
    assert used is not None and "refs/heads/colleague/wip" in used


def test_an_unreadable_state_file_fails_closed(repo: Path, tmp_path: Path):
    git(repo, "worktree", "add", "-q", "--detach", str(tmp_path / "tree"), "main")
    git_dir = Path(git(tmp_path / "tree", "rev-parse", "--absolute-git-dir"))
    (git_dir / "rebase-merge" / "head-name").mkdir(parents=True)
    assert gp.branches_in_use(repo) is None


def test_the_remote_default_branch_is_refused_even_with_an_owner_order(tmp_path: Path):
    origin = tmp_path / "origin.git"
    origin.mkdir()
    git(origin, "init", "-q", "--bare", "-b", "trunk")
    work = new_repo(tmp_path / "work")
    git(work, "remote", "add", "origin", str(origin))
    git(work, "push", "-q", "origin", "main")
    tip = exclusive_branch(work, "trunk")
    git(work, "push", "-q", "origin", "main", "trunk")
    git(work, "fetch", "-q", "origin")
    git(work, "remote", "set-head", "origin", "trunk")
    (tmp_path / "a").mkdir()
    items = [plan_item("r0", "refs/remotes/origin/trunk", tip, action="git-push-delete", rule=OWNER)]
    result, _log = run_remote(work, tmp_path / "a", items, FakeGh())
    assert result["refusals"][0]["reason"] == "never: default branch of the remote (trunk)"
    assert remote_heads(origin)["refs/heads/trunk"] == tip


@pytest.mark.parametrize(
    "rule", ["no owner-order: keep it", "not an owner-order, keep", "owner-order? ask", "NOT owner-order"]
)
def test_an_owner_order_with_any_unknown_word_is_refused(repo: Path, tmp_path: Path, cold_root: Path, rule: str):
    tip = exclusive_branch(repo, "colleague/wip")
    plan_file = tmp_path / "plan.json"
    digest = write_plan(plan_file, [plan_item("o0", "refs/heads/colleague/wip", tip, rule=rule)])
    prepared = gp.prepare_approved_deletion(
        repo, plan_file, digest, cold_root / "backup", base="main", pr_lookup=FakeGh(), cold_storage_root=cold_root
    )
    if "owner-order" in gp.rule_tokens(rule):
        assert prepared["errors"] == ["rule-token-unknown:o0"]
    else:
        assert prepared["ok"] is False and "no merged PR" in prepared["refusals"][0]["reason"]
    assert git(repo, "rev-parse", "refs/heads/colleague/wip") == tip


@pytest.mark.parametrize("half", ["head", "base"])
def test_half_a_pr_answer_is_unavailable_but_its_open_pr_still_refuses(
    repo: Path, tmp_path: Path, cold_root: Path, half: str
):
    tip = exclusive_branch(repo, "colleague/wip")
    head_open = {"number": 9, "state": "OPEN", "headRefName": "colleague/wip", "baseRefName": "main"}
    base_open = {"number": 9, "state": "OPEN", "headRefName": "child", "baseRefName": "colleague/wip"}

    def lookup(_repo, *, head=None, base=None):
        if half == "head":
            return [head_open] if head is not None else None
        return None if head is not None else [base_open]

    result, _log = run_local(repo, tmp_path, cold_root, owner_items([("colleague/wip", tip)], OWNER_NO_LOOKUP), lookup)
    assert result["refusals"][0]["reason"].startswith(f"never: {half} of an open PR")
    assert git(repo, "rev-parse", "refs/heads/colleague/wip") == tip

    def silent_half(_repo, *, head=None, base=None):
        return [] if (head is not None) == (half == "head") else None

    second = tmp_path / "second"
    second.mkdir()
    (second / "cold").mkdir()
    refused, _log = run_local(repo, second, second / "cold", owner_items([("colleague/wip", tip)]), silent_half)
    assert refused["refusals"][0]["reason"] == "PR lookup unavailable"


def test_contradicting_pr_data_refuses_an_owner_order(repo: Path, tmp_path: Path, cold_root: Path):
    tip = exclusive_branch(repo, "colleague/wip")

    def lookup(_repo, *, head=None, base=None):
        if head is not None:
            return [{"number": 1, "state": "MERGED", "headRefName": "other", "headRefOid": tip, "baseRefName": "main"}]
        return []

    result, _log = run_local(repo, tmp_path, cold_root, owner_items([("colleague/wip", tip)], OWNER_NO_LOOKUP), lookup)
    assert result["refusals"][0]["reason"] == "PR data contradicts the branch name"


def test_the_waiver_is_ignored_when_the_lookup_answers_and_a_later_failure_aborts(
    repo: Path, tmp_path: Path, cold_root: Path
):
    tip = exclusive_branch(repo, "colleague/wip")
    calls = {"count": 0}
    gh = FakeGh()

    def lookup(repo_arg, *, head=None, base=None):
        calls["count"] += 1
        return gh(repo_arg, head=head, base=base) if calls["count"] <= 2 else None

    result, log = run_local(repo, tmp_path, cold_root, owner_items([("colleague/wip", tip)], OWNER_NO_LOOKUP), lookup)
    item = result["plan"]["items"][0]
    assert item["rule"] == 5 and item["no_pr_lookup"] is False
    assert "no_pr_lookup" not in result["plan"]["approval"]["items"]["refs/heads/colleague/wip"]
    assert result["report"]["aborted"].endswith("PR lookup unavailable")
    assert git(repo, "rev-parse", "refs/heads/colleague/wip") == tip
    assert [(line.get("phase"), line["status"]) for line in log_lines(log)] == [(None, "refused")]


def test_a_remote_branch_deleted_by_someone_else_stops_and_stays_restorable(tmp_path: Path):
    origin = tmp_path / "origin.git"
    origin.mkdir()
    git(origin, "init", "-q", "--bare", "-b", "main")
    work = new_repo(tmp_path / "work")
    git(work, "remote", "add", "origin", str(origin))
    git(work, "push", "-q", "origin", "main")
    tip = exclusive_branch(work, "archive/x")
    git(work, "push", "-q", "origin", "archive/x")
    git(work, "fetch", "-q", "origin")
    git(origin, "update-ref", "-d", "refs/heads/archive/x")
    (tmp_path / "a").mkdir()
    items = [plan_item("r0", "refs/remotes/origin/archive/x", tip, action="git-push-delete", rule=OWNER_NO_LOOKUP)]
    result, log = run_remote(work, tmp_path / "a", items, unavailable())
    assert result["report"]["aborted"] and result["report"]["deleted"] == []
    assert [(line.get("phase"), line["status"]) for line in log_lines(log)] == [
        ("attempt", "unknown"),
        ("result", "refused"),
    ]
    restored = tmp_path / "restored"
    restored.mkdir()
    git(restored, "init", "-q")
    git(restored, "fetch", "-q", result["report"]["bundle"], "refs/remotes/origin/archive/x:refs/heads/archive/x")
    assert git(restored, "rev-parse", "refs/heads/archive/x") == tip


def test_the_cli_enforces_the_configured_protected_branches(
    repo: Path, tmp_path: Path, cold_root: Path, monkeypatch, capsys
):
    monkeypatch.setattr(gp, "gh_pr_lookup", unavailable())
    config = tmp_path / "maintenance.json"
    config.write_text(json.dumps({"protected_branches": ["staging"]}), encoding="utf-8")
    monkeypatch.setattr(gp, "CONFIG_PATH", config)
    tip = exclusive_branch(repo, "staging")
    plan_file = tmp_path / "plan.json"
    digest = write_plan(plan_file, owner_items([("staging", tip)], rule=OWNER_NO_LOOKUP))
    log = make_log(tmp_path)
    confirm = ["--confirmed-closed", str(repo), "--confirmed-by", "the repository owner", "--window-seconds", "0"]
    code, payload = run_cli(capsys, *delete_args(repo, cold_root, plan_file, digest, log, "--apply", *confirm))
    assert code == 2 and payload["refusals"][0]["reason"] == "never: protected name (staging)"
    assert git(repo, "rev-parse", "refs/heads/staging") == tip
    config.write_text("{not json", encoding="utf-8")
    assert gp.main(delete_args(repo, cold_root, plan_file, digest, log)) == 2
    assert "maintenance config unreadable" in capsys.readouterr().err
    assert gp.load_protected_branches(tmp_path / "absent.json") == []
