from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("git_predicates", ROOT / "scripts" / "git_predicates.py")
assert SPEC is not None and SPEC.loader is not None
gp = importlib.util.module_from_spec(SPEC)
sys.modules["git_predicates"] = gp
SPEC.loader.exec_module(gp)

KEY_PHRASE = (
    "git branch -D is allowed only in the squash-merge section of projects.md, "
    "after a verified git bundle, rules 1 to 3 and the R rule"
)
UNKNOWN_OID = "0123456789abcdef0123456789abcdef01234567"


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


def git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"git {args}: {proc.stderr}"
    return proc.stdout.strip()


def commit(repo: Path, name: str, text: str = "content", message: str | None = None) -> str:
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    git(repo, "add", "--", name)
    git(repo, "commit", "-q", "-m", message or f"add {name}")
    return git(repo, "rev-parse", "HEAD")


def new_repo(path: Path) -> Path:
    path.mkdir(parents=True)
    git(path, "init", "-q", "-b", "main")
    commit(path, "base.txt")
    return path


def squash_into_main(repo: Path, branch: str, message: str = "squash") -> None:
    git(repo, "switch", "-q", "main")
    git(repo, "merge", "-q", "--squash", branch)
    git(repo, "commit", "-q", "-m", message)


class FakeGh:
    def __init__(self) -> None:
        self.prs: list[dict[str, Any]] = []
        self.calls: list[tuple[str, str | None]] = []
        self.unavailable = False

    def add(
        self,
        number: int,
        head: str,
        base: str,
        state: str,
        head_oid: str | None = None,
        merge_commit: str | None = None,
    ) -> None:
        self.prs.append(
            {
                "number": number,
                "state": state,
                "headRefName": head,
                "headRefOid": head_oid,
                "baseRefName": base,
                "mergeCommit": {"oid": merge_commit} if merge_commit else None,
            }
        )

    def __call__(self, repo, *, head=None, base=None):
        if self.unavailable:
            return None
        if head is not None:
            self.calls.append(("head", head))
            return [pr for pr in self.prs if pr["headRefName"] == head]
        self.calls.append(("base", base))
        return [pr for pr in self.prs if pr["baseRefName"] == base and pr["state"] == "OPEN"]


class Recorder:
    def __init__(self, fail_prefix: tuple[str, ...] | None = None, before=None) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.fail_prefix = fail_prefix
        self.before = before

    def __call__(self, repo, *args, **kwargs):
        self.calls.append(args)
        if self.before:
            self.before(args)
        if self.fail_prefix and args[: len(self.fail_prefix)] == self.fail_prefix:
            return subprocess.CompletedProcess(args, 1, "", "forced failure")
        return gp.run_git(repo, *args, **kwargs)

    def index(self, *prefix: str) -> int:
        for position, call in enumerate(self.calls):
            if call[: len(prefix)] == prefix:
                return position
        return -1


def tree_snapshot(root: Path) -> list[tuple[str, int, int]]:
    return sorted(
        (str(path.relative_to(root)), path.stat().st_size, path.stat().st_mtime_ns)
        for path in root.rglob("*")
        if path.is_file()
    )


def ref_snapshot(repo: Path) -> str:
    return git(repo, "for-each-ref", "--format=%(refname) %(objectname)")


def classify(repo: Path, branch: str, gh: FakeGh, base: str = "main", **kwargs):
    return gp.classify_branch(repo, branch, base, gh, **kwargs)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return new_repo(tmp_path / "repo")


def test_rule1_tip_ancestor_of_base_is_safe_with_lowercase_flag(repo: Path):
    git(repo, "switch", "-q", "-c", "feature/ancestor")
    commit(repo, "ancestor.txt")
    git(repo, "switch", "-q", "main")
    git(repo, "merge", "-q", "--ff-only", "feature/ancestor")
    result = classify(repo, "feature/ancestor", FakeGh())
    assert (result["rule"], result["delete_flag"], result["status"]) == (1, "-d", "safe")
    assert result["tip_oid"] == git(repo, "rev-parse", "feature/ancestor")


def test_rule2_squash_merged_pr_with_tip_equal_to_head(repo: Path):
    git(repo, "switch", "-q", "-c", "feature/squashed")
    commit(repo, "one.txt")
    tip = commit(repo, "two.txt")
    squash_into_main(repo, "feature/squashed")
    gh = FakeGh()
    gh.add(10, "feature/squashed", "main", "MERGED", tip)
    result = classify(repo, "feature/squashed", gh)
    assert (result["rule"], result["delete_flag"], result["status"]) == (2, "-D", "safe")
    assert result["head_ref_oid"] == tip


def test_cherry_alone_does_not_prove_a_squash_without_a_merged_pr(repo: Path):
    git(repo, "switch", "-q", "-c", "feature/squashed")
    commit(repo, "one.txt")
    commit(repo, "two.txt")
    squash_into_main(repo, "feature/squashed")
    result = classify(repo, "feature/squashed", FakeGh())
    assert result["status"] == "pending"
    assert result["rule"] is None and result["delete_flag"] is None
    assert "no merged PR" in result["reason"]


def test_rule2_tip_is_ancestor_of_the_pr_head(repo: Path):
    git(repo, "switch", "-q", "-c", "feature/newer-copy")
    older = commit(repo, "older.txt")
    newer = commit(repo, "newer.txt")
    git(repo, "branch", "feature/older", older)
    squash_into_main(repo, "feature/newer-copy")
    gh = FakeGh()
    gh.add(11, "feature/older", "main", "MERGED", newer)
    result = classify(repo, "feature/older", gh)
    assert result["tip_oid"] == older
    assert (result["rule"], result["status"]) == (2, "safe")


def test_rule3_commits_after_the_pr_head_present_in_the_base(repo: Path):
    git(repo, "switch", "-q", "-c", "feature/ahead")
    head = commit(repo, "ahead1.txt")
    squash_into_main(repo, "feature/ahead", "first squash")
    git(repo, "switch", "-q", "feature/ahead")
    extra = commit(repo, "ahead2.txt")
    git(repo, "switch", "-q", "main")
    git(repo, "cherry-pick", extra)
    gh = FakeGh()
    gh.add(12, "feature/ahead", "main", "MERGED", head)
    result = classify(repo, "feature/ahead", gh)
    assert (result["rule"], result["delete_flag"], result["status"]) == (3, "-D", "safe")


def test_rule3_tip_ahead_with_range_outside_the_base_is_pending(repo: Path):
    git(repo, "switch", "-q", "-c", "feature/ahead")
    head = commit(repo, "ahead1.txt")
    squash_into_main(repo, "feature/ahead", "first squash")
    git(repo, "switch", "-q", "feature/ahead")
    commit(repo, "ahead2.txt")
    git(repo, "switch", "-q", "main")
    gh = FakeGh()
    gh.add(13, "feature/ahead", "main", "MERGED", head)
    result = classify(repo, "feature/ahead", gh)
    assert result["status"] == "pending"
    assert "not in the base" in result["reason"]


def test_rule4_amended_branch_needs_patch_equivalence_and_a_merged_pr(repo: Path):
    git(repo, "switch", "-q", "-c", "feature/amended")
    commit(repo, "am1.txt")
    old_tip = commit(repo, "am2.txt")
    squash_into_main(repo, "feature/amended")
    git(repo, "switch", "-q", "feature/amended")
    git(repo, "commit", "-q", "--amend", "-m", "reworded")
    git(repo, "switch", "-q", "main")
    gh = FakeGh()
    gh.add(14, "feature/amended", "main", "MERGED", old_tip)
    result = classify(repo, "feature/amended", gh)
    assert (result["rule"], result["delete_flag"], result["status"]) == (4, "-D", "safe")
    without_pr = classify(repo, "feature/amended", FakeGh())
    assert without_pr["status"] == "pending"
    assert "no merged PR" in without_pr["reason"]


def test_rule4_content_not_in_base_stays_pending(repo: Path):
    git(repo, "switch", "-q", "-c", "feature/rewritten")
    commit(repo, "rw1.txt")
    old_tip = commit(repo, "rw2.txt")
    squash_into_main(repo, "feature/rewritten")
    git(repo, "switch", "-q", "feature/rewritten")
    (repo / "unrelated.txt").write_text("new content", encoding="utf-8")
    git(repo, "add", "unrelated.txt")
    git(repo, "commit", "-q", "--amend", "-m", "rewritten with new content")
    git(repo, "switch", "-q", "main")
    gh = FakeGh()
    gh.add(15, "feature/rewritten", "main", "MERGED", old_tip)
    result = classify(repo, "feature/rewritten", gh)
    assert result["status"] == "pending"
    assert "not in the base" in result["reason"]


def test_commit_tree_probe_never_writes_objects_into_the_original_repo(repo: Path):
    git(repo, "switch", "-q", "-c", "feature/amended")
    commit(repo, "am1.txt")
    old_tip = commit(repo, "am2.txt")
    squash_into_main(repo, "feature/amended")
    git(repo, "switch", "-q", "feature/amended")
    git(repo, "commit", "-q", "--amend", "-m", "reworded")
    git(repo, "switch", "-q", "main")
    gh = FakeGh()
    gh.add(16, "feature/amended", "main", "MERGED", old_tip)
    before = git(repo, "count-objects", "-v")
    objects_before = sorted(path.name for path in (repo / ".git" / "objects").rglob("*") if path.is_file())
    assert classify(repo, "feature/amended", gh)["rule"] == 4
    assert git(repo, "count-objects", "-v") == before
    assert sorted(path.name for path in (repo / ".git" / "objects").rglob("*") if path.is_file()) == objects_before


def test_diverged_tip_with_multiple_merge_bases_is_pending(repo: Path):
    git(repo, "switch", "-q", "-c", "feature/cross")
    commit(repo, "cross-f1.txt")
    git(repo, "switch", "-q", "main")
    main_one = commit(repo, "cross-m1.txt")
    git(repo, "merge", "-q", "--no-ff", "-m", "merge feature", "feature/cross")
    git(repo, "switch", "-q", "feature/cross")
    git(repo, "merge", "-q", "--no-ff", "-m", "merge main", main_one)
    git(repo, "switch", "-q", "main")
    git(repo, "switch", "-q", "-c", "side", "HEAD~2")
    side_oid = commit(repo, "side.txt")
    git(repo, "switch", "-q", "main")
    assert len(git(repo, "merge-base", "--all", "main", "feature/cross").split()) == 2
    gh = FakeGh()
    gh.add(17, "feature/cross", "main", "MERGED", side_oid)
    result = classify(repo, "feature/cross", gh)
    assert result["status"] == "pending"
    assert "inconclusive" in result["reason"]


def test_head_ref_oid_unavailable_or_unknown_locally_is_pending(repo: Path):
    git(repo, "switch", "-q", "-c", "feature/missing-oid")
    commit(repo, "missing.txt")
    git(repo, "switch", "-q", "main")
    for oid, expected in ((None, "headRefOid unavailable"), (UNKNOWN_OID, "not available locally")):
        gh = FakeGh()
        gh.add(18, "feature/missing-oid", "main", "MERGED", oid)
        result = classify(repo, "feature/missing-oid", gh)
        assert result["status"] == "pending"
        assert expected in result["reason"]


def test_pr_lookup_unavailable_or_contradicting_is_pending(repo: Path):
    git(repo, "branch", "feature/lookup")
    down = FakeGh()
    down.unavailable = True
    assert classify(repo, "feature/lookup", down)["status"] == "pending"
    wrong = FakeGh()
    wrong.add(19, "another-branch", "main", "MERGED", UNKNOWN_OID)
    wrong.prs[0]["headRefName"] = "another-branch"
    wrong_lookup = lambda repo, *, head=None, base=None: wrong.prs if head else []  # noqa: E731
    result = gp.classify_branch(repo, "feature/lookup", "main", wrong_lookup)
    assert result["status"] == "pending"
    assert "contradicts" in result["reason"]


def test_branch_checked_out_in_a_linked_worktree_is_never_deleted(repo: Path, tmp_path: Path):
    git(repo, "worktree", "add", "-q", "-b", "feature/in-use", str(tmp_path / "linked-wt"))
    result = classify(repo, "feature/in-use", FakeGh())
    assert result["status"] == "pending" and result["never"] is True
    assert "worktree" in result["reason"]
    tip = git(repo, "rev-parse", "feature/in-use")
    outcome = gp.delete_local_branch(repo, "feature/in-use", tip)
    assert outcome["ok"] is False
    assert git(repo, "rev-parse", "feature/in-use") == tip


def test_open_pr_as_head_or_base_and_dependabot_are_never(repo: Path):
    for name in ("feature/open-head", "feature/open-base", "dependabot/npm/lib-1.2.3", "dependabot/npm/closed-1.0"):
        git(repo, "branch", name)
    gh = FakeGh()
    gh.add(20, "feature/open-head", "main", "OPEN", UNKNOWN_OID)
    gh.add(21, "feature/stacked", "feature/open-base", "OPEN", UNKNOWN_OID)
    gh.add(22, "dependabot/npm/lib-1.2.3", "main", "OPEN", UNKNOWN_OID)
    gh.add(23, "dependabot/npm/closed-1.0", "main", "CLOSED", UNKNOWN_OID)
    head = classify(repo, "feature/open-head", gh)
    base = classify(repo, "feature/open-base", gh)
    bot = classify(repo, "dependabot/npm/lib-1.2.3", gh)
    closed_bot = classify(repo, "dependabot/npm/closed-1.0", gh)
    assert head["never"] and "open PR" in head["reason"]
    assert base["never"] and "base of an open PR" in base["reason"]
    assert bot["never"] and "dependabot" in bot["reason"]
    assert closed_bot["status"] == "safe" and closed_bot["rule"] == 1


@pytest.mark.parametrize(
    "name",
    ["main", "master", "dev", "release/1.0", "epic/example-line", "release-2.0", "dev-26.1"],
)
def test_protected_names_are_never(repo: Path, name: str):
    if name != "main":
        git(repo, "branch", name)
    result = classify(repo, name, FakeGh())
    assert result["status"] == "pending" and result["never"] is True


def test_configured_protected_names_are_never(repo: Path):
    git(repo, "branch", "feature/keep-me")
    result = classify(repo, "feature/keep-me", FakeGh(), protected=["feature/keep-*"])
    assert result["never"] is True


def build_stack(repo: Path, merge_child_before_parent: bool) -> dict[str, str]:
    git(repo, "switch", "-q", "-c", "feature/stack-a", "main")
    parent_first = commit(repo, "stack-a.txt")
    git(repo, "switch", "-q", "-c", "feature/stack-b", "feature/stack-a")
    child_tip = commit(repo, "stack-b.txt")
    git(repo, "switch", "-q", "feature/stack-a")
    if merge_child_before_parent:
        git(repo, "merge", "-q", "--no-ff", "-m", "merge child into parent", "feature/stack-b")
        child_merge = git(repo, "rev-parse", "HEAD")
        parent_head = commit(repo, "stack-a-more.txt")
    else:
        parent_head = parent_first
        git(repo, "merge", "-q", "--no-ff", "-m", "merge child into parent", "feature/stack-b")
        child_merge = git(repo, "rev-parse", "HEAD")
    git(repo, "switch", "-q", "main")
    return {"child_tip": child_tip, "child_merge": child_merge, "parent_head": parent_head}


def stack_gh(oids: dict[str, str]) -> FakeGh:
    gh = FakeGh()
    gh.add(30, "feature/stack-b", "feature/stack-a", "MERGED", oids["child_tip"], oids["child_merge"])
    gh.add(31, "feature/stack-a", "dev", "MERGED", oids["parent_head"], UNKNOWN_OID)
    return gh


def test_chain_merged_into_the_parent_before_the_parent_merged_is_integrated(repo: Path):
    oids = build_stack(repo, merge_child_before_parent=True)
    result = classify(repo, "feature/stack-b", stack_gh(oids))
    assert (result["rule"], result["status"]) == (2, "safe")


def test_chain_merged_into_the_parent_after_the_parent_merged_is_pending(repo: Path):
    oids = build_stack(repo, merge_child_before_parent=False)
    result = classify(repo, "feature/stack-b", stack_gh(oids))
    assert result["status"] == "pending"
    assert "not integrated" in result["reason"]


def test_chain_without_a_resolvable_merge_commit_is_pending(repo: Path):
    oids = build_stack(repo, merge_child_before_parent=True)
    gh = stack_gh(oids)
    gh.prs[0]["mergeCommit"] = None
    result = classify(repo, "feature/stack-b", gh)
    assert result["status"] == "pending"


def test_merge_commit_inside_the_base_proves_integration_for_a_non_preserved_base(repo: Path):
    git(repo, "switch", "-q", "-c", "feature/via-line")
    tip = commit(repo, "via-line.txt")
    squash_into_main(repo, "feature/via-line")
    squash_commit = git(repo, "rev-parse", "HEAD")
    gh = FakeGh()
    gh.add(34, "feature/via-line", "feature/integration-line", "MERGED", tip, squash_commit)
    result = classify(repo, "feature/via-line", gh)
    assert (result["rule"], result["status"]) == (2, "safe")


def test_merged_pr_into_a_non_preserved_base_is_pending(repo: Path):
    git(repo, "switch", "-q", "-c", "feature/stack-b")
    tip = commit(repo, "stack-b.txt")
    git(repo, "switch", "-q", "main")
    gh = FakeGh()
    gh.add(32, "feature/stack-b", "feature/integration-line", "MERGED", tip)
    result = classify(repo, "feature/stack-b", gh)
    assert result["status"] == "pending"
    assert "not integrated" in result["reason"]


def test_merge_commit_missing_from_the_base_blocks_integration(repo: Path):
    git(repo, "switch", "-q", "-c", "feature/late")
    tip = commit(repo, "late.txt")
    git(repo, "switch", "-q", "main")
    gh = FakeGh()
    gh.add(33, "feature/late", "main", "MERGED", tip, merge_commit=tip)
    result = classify(repo, "feature/late", gh)
    assert result["status"] == "pending"
    assert "not integrated" in result["reason"]


def build_safe_branches(repo: Path, count: int = 2) -> list[dict[str, Any]]:
    entries = []
    for index in range(count):
        name = f"feature/done-{index}"
        git(repo, "switch", "-q", "-c", name, "main")
        commit(repo, f"done-{index}.txt")
        git(repo, "switch", "-q", "main")
        git(repo, "merge", "-q", "--no-ff", "-m", f"merge {name}", name)
        entries.append(classify(repo, name, FakeGh()))
    assert all(entry["status"] == "safe" for entry in entries)
    return entries


def test_plan_lists_bundle_verify_list_heads_manifest_then_delete(repo: Path, tmp_path: Path):
    entries = build_safe_branches(repo)
    plan = gp.plan_branch_deletion(repo, entries, tmp_path / "backup", stamp="20260101T000000Z")
    assert plan["ok"] is True
    steps = [step["step"] for step in plan["steps"]]
    assert steps == ["bundle", "verify", "list-heads", "manifest", "delete", "delete"]
    assert plan["steps"][0]["argv"][3:6] == [
        "bundle",
        "create",
        str(tmp_path / "backup" / "20260101T000000Z-local.bundle"),
    ]


def test_plan_refuses_contradictory_lists(repo: Path, tmp_path: Path):
    entries = build_safe_branches(repo, 3)
    stale = dict(entries[0], tip_oid=UNKNOWN_OID)
    duplicate = dict(entries[1], tip_oid=UNKNOWN_OID)
    plan = gp.plan_branch_deletion(
        repo,
        [stale, entries[1], duplicate, entries[2]],
        tmp_path / "backup",
        keep=[entries[2]["branch"]],
    )
    assert plan["ok"] is False
    joined = " | ".join(plan["errors"])
    assert "differs from the current ref" in joined
    assert "two different OIDs" in joined
    assert "keep list" in joined


def test_plan_refuses_pending_never_and_backup_inside_the_repo(repo: Path):
    git(repo, "branch", "feature/pending")
    pending = dict(classify(repo, "feature/pending", FakeGh()), status="pending")
    plan = gp.plan_branch_deletion(repo, [pending], repo / "backups")
    assert plan["ok"] is False
    assert any("not classified safe" in error for error in plan["errors"])
    assert any("inside the repository" in error for error in plan["errors"])


def test_apply_runs_bundle_verify_list_heads_manifest_before_any_deletion(repo: Path, tmp_path: Path):
    entries = build_safe_branches(repo)
    backup = tmp_path / "backup"
    plan = gp.plan_branch_deletion(repo, entries, backup, stamp="20260101T000000Z")
    recorder = Recorder()
    report = gp.execute_deletion_plan(
        repo, plan, apply=True, guard=lambda _repo: {"blocked": False, "reasons": []}, git=recorder
    )
    assert report["aborted"] is None
    assert [event["event"] for event in report["events"]] == [
        "guard",
        "bundle",
        "verify",
        "list-heads",
        "manifest",
        "delete",
        "delete",
    ]
    create = recorder.index("bundle", "create")
    verify = recorder.index("bundle", "verify")
    heads = recorder.index("bundle", "list-heads")
    first_delete = recorder.index("update-ref", "-d")
    assert 0 <= create < verify < heads < first_delete
    assert recorder.index("branch") == -1
    for entry in entries:
        assert git(repo, "branch", "--list", entry["branch"]) == ""
    manifest = json.loads(Path(plan["manifest"]).read_text(encoding="utf-8"))
    bundle = Path(plan["bundle"])
    assert manifest["bundle"]["sha256"] == hashlib.sha256(bundle.read_bytes()).hexdigest()
    assert manifest["bundle"]["bytes"] == bundle.stat().st_size
    assert {entry["ref"] for entry in manifest["entries"]} == {entry["ref"] for entry in entries}
    listed = git(repo, "bundle", "list-heads", str(bundle))
    for entry in entries:
        assert f"{entry['tip_oid']} {entry['ref']}" in listed


def test_failed_bundle_verification_deletes_nothing(repo: Path, tmp_path: Path):
    entries = build_safe_branches(repo)
    plan = gp.plan_branch_deletion(repo, entries, tmp_path / "backup")
    recorder = Recorder(fail_prefix=("bundle", "verify"))
    report = gp.execute_deletion_plan(
        repo, plan, apply=True, guard=lambda _repo: {"blocked": False, "reasons": []}, git=recorder
    )
    assert report["aborted"] == "bundle verification failed"
    assert recorder.index("update-ref", "-d") == -1
    for entry in entries:
        assert git(repo, "rev-parse", entry["ref"]) == entry["tip_oid"]


def test_blocked_live_session_guard_stops_before_the_bundle(repo: Path, tmp_path: Path):
    entries = build_safe_branches(repo)
    plan = gp.plan_branch_deletion(repo, entries, tmp_path / "backup")
    report = gp.execute_deletion_plan(
        repo, plan, apply=True, guard=lambda _repo: {"blocked": True, "reasons": ["a session is open"]}
    )
    assert report["aborted"].startswith("live session guard")
    assert not (tmp_path / "backup").exists()
    for entry in entries:
        assert git(repo, "rev-parse", entry["ref"]) == entry["tip_oid"]


def test_dry_run_changes_nothing(repo: Path, tmp_path: Path):
    entries = build_safe_branches(repo)
    refs_before = ref_snapshot(repo)
    files_before = tree_snapshot(tmp_path)
    plan = gp.plan_branch_deletion(repo, entries, tmp_path / "backup")
    report = gp.execute_deletion_plan(repo, plan, apply=False)
    assert report["dry_run"] is True and report["applied"] is False and report["deleted"] == []
    assert report["would"][0] == "bundle"
    assert ref_snapshot(repo) == refs_before
    assert tree_snapshot(tmp_path) == files_before
    assert not (tmp_path / "backup").exists()


def test_local_delete_uses_update_ref_bound_to_the_oid(repo: Path):
    entry = build_safe_branches(repo, 1)[0]
    recorder = Recorder()
    outcome = gp.delete_local_branch(repo, entry["branch"], entry["tip_oid"], git=recorder)
    assert outcome["ok"] is True
    assert ("update-ref", "-d", entry["ref"], entry["tip_oid"]) in recorder.calls
    assert recorder.index("branch") == -1


def test_local_delete_refuses_a_changed_oid_before_touching_the_ref(repo: Path):
    entry = build_safe_branches(repo, 1)[0]
    git(repo, "switch", "-q", entry["branch"])
    commit(repo, "moved.txt")
    git(repo, "switch", "-q", "main")
    outcome = gp.delete_local_branch(repo, entry["branch"], entry["tip_oid"])
    assert outcome["ok"] is False and "changed" in outcome["reason"]
    assert git(repo, "branch", "--list", entry["branch"]) != ""


def test_local_delete_is_atomic_when_the_ref_moves_after_the_check(repo: Path):
    entry = build_safe_branches(repo, 1)[0]
    git(repo, "switch", "-q", entry["branch"])
    new_tip = commit(repo, "raced.txt")
    git(repo, "switch", "-q", "main")
    git(repo, "update-ref", entry["ref"], entry["tip_oid"])

    def move(args: tuple[str, ...]) -> None:
        if args[:2] == ("update-ref", "-d"):
            git(repo, "update-ref", entry["ref"], new_tip)

    outcome = gp.delete_local_branch(repo, entry["branch"], entry["tip_oid"], git=Recorder(before=move))
    assert outcome["ok"] is False
    assert git(repo, "rev-parse", entry["ref"]) == new_tip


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


def advance_remote(tmp_path: Path, origin: Path, branch: str) -> str:
    other = tmp_path / "other"
    if not other.exists():
        subprocess.run(["git", "clone", "-q", str(origin), str(other)], capture_output=True, check=True)
    git(other, "switch", "-q", branch)
    oid = commit(other, f"moved-{len(list(other.iterdir()))}.txt")
    git(other, "push", "-q", "origin", branch)
    return oid


def remote_entry(work: Path, gh: FakeGh | None = None, branch: str = "feature/remote-one") -> dict[str, Any]:
    entry = classify(work, branch, gh or FakeGh(), base="origin/main", remote="origin")
    assert entry["status"] == "safe", entry
    return entry


def remote_head_names(origin: Path) -> set[str]:
    return {
        line.split("\t")[1]
        for line in git(origin, "for-each-ref", "--format=%(objectname)\t%(refname)", "refs/heads").splitlines()
    }


def test_remote_deletion_is_bundled_then_removed_with_a_lease(remote_pair, tmp_path: Path):
    origin, work = remote_pair
    entry = remote_entry(work)
    plan = gp.plan_branch_deletion(work, [entry], tmp_path / "backup", scope="remote")
    assert [step["step"] for step in plan["steps"]][:2] == ["fetch", "bundle"]
    recorder = Recorder()
    report = gp.execute_deletion_plan(work, plan, apply=True, pr_lookup=FakeGh(), git=recorder)
    assert report["aborted"] is None
    assert report["final_check"]["ok"] is True
    assert remote_head_names(origin) == {"refs/heads/main"}
    push = next(call for call in recorder.calls if call[0] == "push")
    assert f"--force-with-lease=refs/heads/feature/remote-one:{entry['tip_oid']}" in push
    assert "--delete" in push
    listed = git(work, "bundle", "list-heads", plan["bundle"])
    assert f"{entry['tip_oid']} refs/remotes/origin/feature/remote-one" in listed


def test_remote_oid_change_aborts_the_deletion(remote_pair, tmp_path: Path):
    origin, work = remote_pair
    entry = remote_entry(work)
    advance_remote(tmp_path, origin, "feature/remote-one")
    outcome = gp.delete_remote_branch(
        work, "origin", entry["branch"], entry["tip_oid"], pr_lookup=FakeGh(), known_pr_numbers=[]
    )
    assert outcome["ok"] is False and outcome["halt"] is True
    assert "remote OID changed" in outcome["reason"]
    assert "refs/heads/feature/remote-one" in remote_head_names(origin)


def test_remote_oid_change_after_fetch_aborts_before_the_bundle(remote_pair, tmp_path: Path):
    origin, work = remote_pair
    entry = remote_entry(work)
    plan = gp.plan_branch_deletion(work, [entry], tmp_path / "backup", scope="remote")
    advance_remote(tmp_path, origin, "feature/remote-one")
    report = gp.execute_deletion_plan(work, plan, apply=True, pr_lookup=FakeGh())
    assert "changed after fetch" in report["aborted"]
    assert not Path(plan["bundle"]).exists()
    assert "refs/heads/feature/remote-one" in remote_head_names(origin)


def test_lease_rejects_a_push_that_races_the_remote(remote_pair, tmp_path: Path):
    origin, work = remote_pair
    entry = remote_entry(work)

    def race(args: tuple[str, ...]) -> None:
        if args and args[0] == "push":
            race_state.setdefault("done", advance_remote(tmp_path, origin, "feature/remote-one"))

    race_state: dict[str, str] = {}
    outcome = gp.delete_remote_branch(
        work,
        "origin",
        entry["branch"],
        entry["tip_oid"],
        pr_lookup=FakeGh(),
        known_pr_numbers=[],
        git=Recorder(before=race),
    )
    assert outcome["ok"] is False
    assert "refs/heads/feature/remote-one" in remote_head_names(origin)


def test_remote_deletion_stops_on_an_open_or_new_pr(remote_pair):
    origin, work = remote_pair
    entry = remote_entry(work)
    opened = FakeGh()
    opened.add(40, "feature/remote-one", "main", "OPEN", entry["tip_oid"])
    first = gp.delete_remote_branch(work, "origin", entry["branch"], entry["tip_oid"], pr_lookup=opened)
    assert first["ok"] is False and "open PR" in first["reason"]
    fresh = FakeGh()
    fresh.add(41, "feature/remote-one", "main", "CLOSED", entry["tip_oid"])
    second = gp.delete_remote_branch(
        work, "origin", entry["branch"], entry["tip_oid"], pr_lookup=fresh, known_pr_numbers=[]
    )
    assert second["ok"] is False and "new PR" in second["reason"]
    assert "refs/heads/feature/remote-one" in remote_head_names(origin)


def test_remote_batches_halt_on_the_first_changed_oid(remote_pair, tmp_path: Path):
    origin, work = remote_pair
    for name in ("feature/remote-two", "feature/remote-three"):
        git(work, "switch", "-q", "-c", name, "main")
        commit(work, f"{name.split('/')[1]}.txt")
        git(work, "switch", "-q", "main")
        git(work, "merge", "-q", "--no-ff", "-m", f"merge {name}", name)
        git(work, "push", "-q", "origin", "main", name)
    entries = [
        remote_entry(work, branch=name) for name in ("feature/remote-one", "feature/remote-two", "feature/remote-three")
    ]
    advance_remote(tmp_path, origin, "feature/remote-two")
    summary = gp.delete_remote_branches(work, "origin", entries, pr_lookup=FakeGh(), batch_size=1)
    assert summary["deleted"] == ["refs/heads/feature/remote-one"]
    assert "feature/remote-two" in summary["halted"]
    assert remote_head_names(origin) == {
        "refs/heads/main",
        "refs/heads/feature/remote-two",
        "refs/heads/feature/remote-three",
    }
    assert summary["final_check"]["ok"] is True


def test_remote_never_deletes_protected_names(remote_pair):
    origin, work = remote_pair
    tip = git(work, "rev-parse", "main")
    outcome = gp.delete_remote_branch(work, "origin", "main", tip, pr_lookup=FakeGh())
    assert outcome["ok"] is False and "protected" in outcome["reason"]
    assert "refs/heads/main" in remote_head_names(origin)


def make_dangling_orphan(root: Path, name: str) -> Path:
    orphan = root / name
    (orphan / "node_modules" / "pkg").mkdir(parents=True)
    (orphan / "node_modules" / "pkg" / "index.js").write_text("x" * 1000, encoding="utf-8")
    (orphan / "src").mkdir()
    (orphan / "src" / "app.py").write_text("print('hi')", encoding="utf-8")
    (orphan / ".hidden-config").write_text("hidden", encoding="utf-8")
    (orphan / ".env").write_text("TOKEN=placeholder", encoding="utf-8")
    (orphan / "server.pem").write_text("placeholder", encoding="utf-8")
    (orphan / ".git").write_text("gitdir: /nonexistent/metadata/worktrees/gone\n", encoding="utf-8")
    return orphan


def test_orphan_detection_separates_linked_orphan_and_ignored_folders(repo: Path, tmp_path: Path):
    worktrees = repo / ".claude" / "worktrees"
    worktrees.mkdir(parents=True)
    git(repo, "worktree", "add", "-q", "-b", "feature/linked", str(worktrees / "linked-one"))
    dangling = make_dangling_orphan(worktrees, "orphan-dangling")
    untracked = worktrees / "orphan-untracked"
    untracked.mkdir()
    (untracked / "notes.txt").write_text("unsaved work", encoding="utf-8")
    (worktrees / ".trash").mkdir()
    extra_root = tmp_path / "extra-root"
    extra_root.mkdir()
    extra = make_dangling_orphan(extra_root, "extra-orphan")
    before = tree_snapshot(tmp_path)
    found = {item["name"]: item for item in gp.find_orphan_worktrees(repo, [extra_root])}
    assert tree_snapshot(tmp_path) == before
    assert set(found) == {"linked-one", "orphan-dangling", "orphan-untracked", "extra-orphan"}
    assert found["linked-one"]["kind"] == "linked" and found["linked-one"]["orphan"] is False
    assert found["linked-one"]["removal"] is None
    record = found["orphan-dangling"]
    assert record["orphan"] is True and record["gitdir_dangling"] is True
    assert record["path"] == str(dangling)
    assert record["bytes_node_modules"] == 1000
    assert record["files_outside_node_modules"] == 3
    assert sorted(record["secret_shaped"]) == [".env", "server.pem"]
    untracked_record = found["orphan-untracked"]
    assert untracked_record["orphan"] is True and untracked_record["gitdir_dangling"] is False
    assert untracked_record["files_outside_node_modules"] == 1
    assert found["extra-orphan"]["path"] == str(extra)


def test_folder_with_a_valid_git_pointer_is_not_an_orphan(repo: Path):
    worktrees = repo / ".claude" / "worktrees"
    standalone = worktrees / "standalone"
    standalone.mkdir(parents=True)
    git(standalone, "init", "-q", "-b", "main")
    found = {item["name"]: item for item in gp.find_orphan_worktrees(repo)}
    assert found["standalone"]["kind"] == "standalone-repo" and found["standalone"]["orphan"] is False


def test_orphan_archive_excludes_node_modules_and_secrets_and_verifies(repo: Path, tmp_path: Path):
    worktrees = repo / ".claude" / "worktrees"
    worktrees.mkdir(parents=True)
    make_dangling_orphan(worktrees, "orphan-dangling")
    orphan = next(item for item in gp.find_orphan_worktrees(repo) if item["name"] == "orphan-dangling")
    destination = tmp_path / "zips"
    preview = gp.archive_orphan_worktree(orphan, destination)
    assert preview["applied"] is False and not destination.exists()
    assert sorted(preview["files"]) == [".git", ".hidden-config", "src/app.py"]
    record = gp.archive_orphan_worktree(orphan, destination, apply=True)
    assert record["applied"] is True and record["verified"] is True
    with zipfile.ZipFile(record["archive"]) as bundle:
        names = bundle.namelist()
    assert ".hidden-config" in names and "src/app.py" in names
    assert all("node_modules" not in name and not name.endswith((".env", ".pem")) for name in names)
    assert record["sha256"] == hashlib.sha256(Path(record["archive"]).read_bytes()).hexdigest()
    assert json.loads(Path(record["manifest"]).read_text(encoding="utf-8"))["sha256"] == record["sha256"]
    assert (worktrees / "orphan-dangling" / "node_modules").is_dir()


def test_archive_refuses_a_linked_worktree(repo: Path):
    worktrees = repo / ".claude" / "worktrees"
    worktrees.mkdir(parents=True)
    git(repo, "worktree", "add", "-q", "-b", "feature/linked", str(worktrees / "linked-one"))
    linked = next(item for item in gp.find_orphan_worktrees(repo) if item["name"] == "linked-one")
    with pytest.raises(ValueError):
        gp.archive_orphan_worktree(linked, repo.parent / "zips", apply=True)


def scanner(status: str, processes: list[dict[str, Any]]):
    return lambda: (status, processes)


def test_guard_blocks_a_process_working_inside_the_repo(repo: Path):
    inside = {"pid": 99991, "name": "editor", "cwd": str(repo / "src"), "cmdline": None}
    verdict = gp.live_session_guard(repo, process_scanner=scanner("ok", [inside]), now=10**12)
    assert verdict["blocked"] is True
    assert verdict["processes"] == [{"pid": 99991, "name": "editor"}]
    assert "switch" in verdict["denied_operations"] and "gc" in verdict["denied_operations"]


def test_guard_ignores_unrelated_and_listed_processes(repo: Path, tmp_path: Path):
    elsewhere = {"pid": 99992, "name": "editor", "cwd": str(tmp_path / "elsewhere"), "cmdline": None}
    own = {"pid": 99993, "name": "agent", "cwd": str(repo), "cmdline": None}
    verdict = gp.live_session_guard(
        repo, process_scanner=scanner("ok", [elsewhere, own]), now=10**12, ignore_pids=[99993]
    )
    assert verdict["blocked"] is False and verdict["denied_operations"] == []


def test_guard_blocks_on_a_recent_write_and_clears_when_old(repo: Path):
    import time

    fresh = gp.live_session_guard(repo, process_scanner=scanner("ok", []), now=time.time())
    assert fresh["blocked"] is True and fresh["recent_writes"]
    old = gp.live_session_guard(repo, process_scanner=scanner("ok", []), now=time.time() + 10_000)
    assert old["blocked"] is False


def test_guard_fails_closed_when_processes_cannot_be_listed(repo: Path):
    unknown = gp.live_session_guard(repo, process_scanner=scanner("unavailable", []), now=10**12)
    assert unknown["blocked"] is True and "process scan" in unknown["reasons"][0]
    confirmed = gp.live_session_guard(
        repo, process_scanner=scanner("partial", []), now=10**12, sessions_confirmed_closed=True
    )
    assert confirmed["blocked"] is False and confirmed["process_scan"] == "confirmed-closed"


def test_guard_blocks_on_a_command_line_that_mentions_the_repo(repo: Path):
    proc = {"pid": 99994, "name": "node", "cwd": None, "cmdline": f"node server.js {repo}"}
    verdict = gp.live_session_guard(repo, process_scanner=scanner("partial", [proc]), now=10**12)
    assert verdict["blocked"] is True and verdict["processes"]


def test_unpublished_report_is_read_only(repo: Path, tmp_path: Path):
    origin = tmp_path / "origin.git"
    origin.mkdir()
    git(origin, "init", "-q", "--bare", "-b", "main")
    git(repo, "remote", "add", "origin", str(origin))
    git(repo, "push", "-q", "-u", "origin", "main")
    git(repo, "switch", "-q", "-c", "feature/local-only")
    commit(repo, "local-only.txt", message="local only commit")
    (repo / "base.txt").write_text("changed", encoding="utf-8")
    git(repo, "stash", "push", "-q", "-m", "parked change")
    before = ref_snapshot(repo)
    report = gp.report_unpublished(repo)
    assert ref_snapshot(repo) == before
    assert [item["subject"] for item in report["unpublished_commits"]] == ["local only commit"]
    assert report["unpublished_by_branch"] == {"feature/local-only": 1}
    assert len(report["stashes"]) == 1 and "parked change" in report["stashes"][0]["subject"]


def test_gh_pr_lookup_builds_read_only_commands_and_handles_failures(monkeypatch, tmp_path: Path):
    calls: list[tuple[str, ...]] = []

    def fake(repo, *args):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, json.dumps([{"number": 1, "state": "MERGED"}]), "")

    monkeypatch.setattr(gp, "run_gh", fake)
    assert gp.gh_pr_lookup(tmp_path, head="feature/x") == [{"number": 1, "state": "MERGED"}]
    assert gp.gh_pr_lookup(tmp_path, base="feature/y") == [{"number": 1, "state": "MERGED"}]
    assert calls[0][:5] == ("pr", "list", "--head", "feature/x", "--state")
    assert calls[1][:5] == ("pr", "list", "--base", "feature/y", "--state")
    assert all(call[1] == "list" for call in calls)
    monkeypatch.setattr(gp, "run_gh", lambda repo, *args: subprocess.CompletedProcess(args, 1, "", "no auth"))
    assert gp.gh_pr_lookup(tmp_path, head="feature/x") is None
    full = json.dumps([{"number": index} for index in range(gp.PR_LIST_LIMIT)])
    monkeypatch.setattr(gp, "run_gh", lambda repo, *args: subprocess.CompletedProcess(args, 0, full, ""))
    assert gp.gh_pr_lookup(tmp_path, head="feature/x") is None
    assert gp.gh_pr_lookup(tmp_path) is None


PROJECTS_MD = ROOT / "references" / "projects.md"


def projects_sections() -> dict[str, str]:
    text = PROJECTS_MD.read_text(encoding="utf-8")
    parts = re.split(r"^## ", text, flags=re.MULTILINE)
    return {part.splitlines()[0]: part for part in parts[1:]}


def test_projects_reference_documents_every_new_step():
    sections = projects_sections()
    titles = " | ".join(sections)
    for marker in ("Step 5b", "Step 5c", "Step 9", "Step 10", "Step 11", "Live-session guards"):
        assert marker in titles, marker


def test_squash_section_carries_the_exception_and_its_three_locks():
    sections = projects_sections()
    squash = next(body for title, body in sections.items() if title.startswith("Step 5b"))
    assert KEY_PHRASE in squash
    for required in ("git cherry", "git bundle", "R rule", "update-ref -d"):
        assert required in squash, required
    assert squash.index("git bundle") < squash.index("update-ref -d")


def test_dash_d_appears_only_in_the_squash_section_of_projects_md():
    text = PROJECTS_MD.read_text(encoding="utf-8")
    squash = next(body for title, body in projects_sections().items() if title.startswith("Step 5b"))
    assert text.count("git branch -D") == squash.count("git branch -D") >= 1
    for name in ("agents", "checks", "claude", "machine", "organize", "update-tools"):
        other = ROOT / "references" / f"{name}.md"
        if other.exists():
            assert "git branch -D" not in other.read_text(encoding="utf-8"), name


def test_projects_reference_has_no_git_clean_or_gc_commands():
    text = PROJECTS_MD.read_text(encoding="utf-8")
    assert "git clean" not in text
    assert "git gc" not in text
    assert "not run by this skill" in text


def run_cli(capsys, *argv: str) -> tuple[int, Any]:
    code = gp.main(list(argv))
    out = capsys.readouterr().out
    return code, json.loads(out) if out.strip() else None


def test_cli_classify_and_dry_run_delete_change_nothing(repo: Path, tmp_path: Path, monkeypatch, capsys):
    entries = build_safe_branches(repo)
    git(repo, "branch", "feature/unmerged", "main")
    git(repo, "switch", "-q", "feature/unmerged")
    commit(repo, "unmerged.txt")
    git(repo, "switch", "-q", "main")
    monkeypatch.setattr(gp, "gh_pr_lookup", FakeGh())
    code, listed = run_cli(capsys, "classify", "--repo", str(repo), "--base", "main")
    assert code == 0
    by_name = {item["branch"]: item for item in listed}
    assert by_name["main"]["never"] is True
    assert by_name["feature/unmerged"]["status"] == "pending"
    assert all(by_name[entry["branch"]]["rule"] == 1 for entry in entries)
    refs_before = ref_snapshot(repo)
    files_before = tree_snapshot(tmp_path)
    code, payload = run_cli(
        capsys, "delete", "--repo", str(repo), "--base", "main", "--backup-dir", str(tmp_path / "backup")
    )
    assert code == 0
    assert payload["report"]["dry_run"] is True
    assert {item["branch"] for item in payload["pending"]} >= {"main", "feature/unmerged"}
    assert ref_snapshot(repo) == refs_before
    assert tree_snapshot(tmp_path) == files_before


def test_cli_apply_is_blocked_by_a_fresh_repository_then_runs_when_quiet(
    repo: Path, tmp_path: Path, monkeypatch, capsys
):
    entries = build_safe_branches(repo)
    monkeypatch.setattr(gp, "gh_pr_lookup", FakeGh())
    base_args = ["delete", "--repo", str(repo), "--base", "main", "--backup-dir", str(tmp_path / "backup")]
    branches = [arg for entry in entries for arg in ("--branch", entry["branch"])]
    blocked_code, blocked = run_cli(capsys, *base_args, *branches, "--apply", "--confirmed-closed")
    assert blocked_code == 2 and blocked["report"]["aborted"].startswith("live session guard")
    assert not (tmp_path / "backup").exists()
    code, payload = run_cli(capsys, *base_args, *branches, "--apply", "--confirmed-closed", "--window-seconds", "0")
    assert code == 0 and payload["report"]["aborted"] is None
    assert sorted(payload["report"]["deleted"]) == sorted(entry["ref"] for entry in entries)
    assert Path(payload["plan"]["bundle"]).is_file()


def test_cli_orphans_unpublished_and_guard(repo: Path, capsys):
    worktrees = repo / ".claude" / "worktrees"
    make_dangling_orphan(worktrees, "orphan-dangling")
    code, found = run_cli(capsys, "orphans", "--repo", str(repo))
    assert code == 0 and [item["name"] for item in found] == ["orphan-dangling"]
    code, report = run_cli(capsys, "unpublished", "--repo", str(repo))
    assert code == 0 and report["stashes"] == []
    code, verdict = run_cli(capsys, "guard", "--repo", str(repo), "--confirmed-closed", "--window-seconds", "0")
    assert code == 0 and verdict["blocked"] is False


def backdate_git_files(repo: Path, seconds: float = 10_000) -> None:
    import os
    import time

    stamp = time.time() - seconds
    for path in (repo / ".git").rglob("*"):
        if path.is_file():
            os.utime(path, (stamp, stamp))


def test_default_guard_window_allows_the_documented_sequence(tmp_path: Path, monkeypatch, capsys):
    origin = tmp_path / "origin.git"
    origin.mkdir()
    git(origin, "init", "-q", "--bare", "-b", "main")
    work = new_repo(tmp_path / "work")
    git(work, "remote", "add", "origin", str(origin))
    entries = build_safe_branches(work)
    git(work, "push", "-q", "origin", "main")
    backdate_git_files(work)
    monkeypatch.setattr(gp, "gh_pr_lookup", FakeGh())
    assert git(work, "--no-optional-locks", "status", "--porcelain") == ""
    git(work, "fetch", "-q", "--all")
    branches = [arg for entry in entries for arg in ("--branch", entry["branch"])]
    code, payload = run_cli(
        capsys,
        "delete",
        "--repo",
        str(work),
        "--base",
        "origin/main",
        "--backup-dir",
        str(tmp_path / "backup"),
        *branches,
        "--apply",
        "--confirmed-closed",
    )
    assert code == 0 and payload["report"]["aborted"] is None
    assert sorted(payload["report"]["deleted"]) == sorted(entry["ref"] for entry in entries)
