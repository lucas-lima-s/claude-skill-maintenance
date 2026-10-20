"""Branch, remote, orphan-worktree and live-session predicates for the projects scope."""

from __future__ import annotations

import argparse
import contextlib
import fnmatch
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import zipfile
from collections.abc import Callable, Iterable, Iterator, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

OID_PATTERN = re.compile(r"^[0-9a-f]{40}(?:[0-9a-f]{24})?$")
BRANCH_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/@+-]*$")
NEVER_NAME_PATTERNS = ("main", "master", "dev", "develop", "dev-*", "release/*", "release-*", "epic/*")
DEFAULT_PRESERVED = ("main", "master", "dev")
SECRET_SHAPE_PATTERNS = (".env", ".env.*", "*.pem", "*.key", "*.p12", "credentials*")
NODE_MODULES = "node_modules"
MAX_CHAIN_DEPTH = 6
PR_LIST_LIMIT = 200
REPARSE_ATTRIBUTE = 0x400
PROBE_IDENTITY = {
    "GIT_AUTHOR_NAME": "maintenance-probe",
    "GIT_AUTHOR_EMAIL": "probe@invalid.example",
    "GIT_COMMITTER_NAME": "maintenance-probe",
    "GIT_COMMITTER_EMAIL": "probe@invalid.example",
}

GitRunner = Callable[..., "subprocess.CompletedProcess[str]"]
PrLookup = Callable[..., "list[dict[str, Any]] | None"]


def run_git(repo: str | Path, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    merged = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C"}
    if env:
        merged.update(env)
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=merged,
        stdin=subprocess.DEVNULL,
        check=False,
    )


def run_gh(repo: str | Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["gh", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdin=subprocess.DEVNULL,
        check=False,
    )


def gh_pr_lookup(repo: str | Path, *, head: str | None = None, base: str | None = None) -> list[dict[str, Any]] | None:
    fields = "number,state,headRefName,headRefOid,baseRefName,mergeCommit"
    if head is not None:
        args = ["pr", "list", "--head", head, "--state", "all"]
    elif base is not None:
        args = ["pr", "list", "--base", base, "--state", "open"]
    else:
        return None
    proc = run_gh(repo, *args, "--limit", str(PR_LIST_LIMIT), "--json", fields)
    if proc.returncode != 0:
        return None
    try:
        data = json.loads(proc.stdout or "[]")
    except json.JSONDecodeError:
        return None
    if not isinstance(data, list) or len(data) >= PR_LIST_LIMIT:
        return None
    return [item for item in data if isinstance(item, dict)]


def _ok(proc: subprocess.CompletedProcess[str]) -> str | None:
    return proc.stdout.strip() if proc.returncode == 0 else None


def _valid_name(name: str) -> bool:
    return bool(BRANCH_PATTERN.match(name)) and ".." not in name and not name.endswith((".lock", "/", "."))


def _short_name(ref: str, remote: str | None = None) -> str:
    name = ref
    for prefix in ("refs/heads/", "refs/remotes/"):
        if name.startswith(prefix):
            name = name[len(prefix) :]
    for remote_name in (remote, "origin"):
        if remote_name and name.startswith(f"{remote_name}/"):
            return name[len(remote_name) + 1 :]
    return name


def _resolve(git: GitRunner, repo: str | Path, rev: str) -> str | None:
    if rev.startswith("-"):
        return None
    value = _ok(git(repo, "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}"))
    return value if value and OID_PATTERN.match(value) else None


def _is_ancestor(git: GitRunner, repo: str | Path, ancestor: str, descendant: str) -> bool | None:
    proc = git(repo, "merge-base", "--is-ancestor", ancestor, descendant)
    if proc.returncode == 0:
        return True
    if proc.returncode == 1:
        return False
    return None


def linked_worktrees(repo: str | Path, git: GitRunner = run_git) -> list[dict[str, str]] | None:
    proc = git(repo, "worktree", "list", "--porcelain")
    if proc.returncode != 0:
        return None
    entries: list[dict[str, str]] = []
    current: dict[str, str] = {}
    for line in [*proc.stdout.splitlines(), ""]:
        if not line.strip():
            if current:
                entries.append(current)
                current = {}
            continue
        key, _, value = line.partition(" ")
        current[key] = value
    return entries


def branches_in_use(repo: str | Path, git: GitRunner = run_git) -> set[str] | None:
    entries = linked_worktrees(repo, git)
    if entries is None:
        return None
    return {entry["branch"] for entry in entries if entry.get("branch")}


def _blank(branch: str, ref: str) -> dict[str, Any]:
    return {
        "branch": branch,
        "ref": ref,
        "rule": None,
        "delete_flag": None,
        "status": "pending",
        "reason": "",
        "tip_oid": None,
        "head_ref_oid": None,
        "never": False,
        "pr_numbers": [],
        "author": None,
        "committed_at": None,
    }


def _pending(result: dict[str, Any], reason: str, never: bool = False) -> dict[str, Any]:
    result.update(rule=None, delete_flag=None, status="pending", reason=reason, never=never)
    return result


def _safe(result: dict[str, Any], rule: int, reason: str) -> dict[str, Any]:
    result.update(rule=rule, delete_flag="-d" if rule == 1 else "-D", status="safe", reason=reason, never=False)
    return result


def _never_name_reason(branch: str, base_short: str, protected: Iterable[str]) -> str | None:
    if branch == base_short:
        return "never: it is the base branch"
    for pattern in (*NEVER_NAME_PATTERNS, *protected):
        if fnmatch.fnmatchcase(branch, pattern):
            return f"never: protected name ({pattern})"
    return None


def _on_rmtree_error(func: Callable[..., Any], path: str, _exc: object) -> None:
    with contextlib.suppress(OSError):
        os.chmod(path, stat.S_IWRITE)
        func(path)


@contextlib.contextmanager
def isolated_clone(repo: str | Path, git: GitRunner = run_git) -> Iterator[Path | None]:
    tmp = Path(tempfile.mkdtemp(prefix="maintenance-probe-"))
    try:
        proc = git(tmp, "clone", "--bare", "--shared", "--quiet", str(repo), "probe.git")
        yield tmp / "probe.git" if proc.returncode == 0 else None
    finally:
        if sys.version_info >= (3, 12):
            shutil.rmtree(tmp, onexc=_on_rmtree_error)
        else:
            shutil.rmtree(tmp, onerror=_on_rmtree_error)


def _cherry_marks(proc: subprocess.CompletedProcess[str]) -> list[tuple[str, str]] | None:
    if proc.returncode != 0:
        return None
    marks = []
    for line in proc.stdout.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0] in "+-":
            marks.append((parts[0], parts[1]))
    return marks


def patch_in_base(repo: str | Path, base_oid: str, tip: str, parent: str, git: GitRunner = run_git) -> bool | None:
    marks = _cherry_marks(git(repo, "cherry", base_oid, tip, parent))
    if marks is None:
        return None
    if marks and all(sign == "-" for sign, _ in marks):
        return True
    with isolated_clone(repo, git) as clone:
        if clone is None:
            return None
        tree = _ok(git(clone, "rev-parse", "--verify", "--quiet", f"{tip}^{{tree}}"))
        if not tree:
            return None
        squashed = _ok(git(clone, "commit-tree", tree, "-p", parent, "-m", "maintenance probe", env=PROBE_IDENTITY))
        if not squashed or not OID_PATTERN.match(squashed):
            return None
        probe = _cherry_marks(git(clone, "cherry", base_oid, squashed, parent))
    if not probe or len(probe) != 1:
        return None
    return probe[0][0] == "-"


def squash_equivalent(repo: str | Path, base_oid: str, tip: str, git: GitRunner = run_git) -> bool | None:
    bases = _ok(git(repo, "merge-base", "--all", base_oid, tip))
    if bases is None:
        return None
    candidates = bases.split()
    if len(candidates) != 1 or not OID_PATTERN.match(candidates[0]):
        return None
    return patch_in_base(repo, base_oid, tip, candidates[0], git)


def _state(pr: dict[str, Any]) -> str:
    return str(pr.get("state", "")).upper()


def _merge_commit_oid(pr: dict[str, Any]) -> str | None:
    value = pr.get("mergeCommit")
    if isinstance(value, dict):
        value = value.get("oid")
    return value if isinstance(value, str) and OID_PATTERN.match(value) else None


def _resolve_oid(git: GitRunner, repo: str | Path, value: Any) -> str | None:
    if not isinstance(value, str) or not OID_PATTERN.match(value):
        return None
    return _resolve(git, repo, value)


def _integrated(
    pr: dict[str, Any],
    repo: str | Path,
    pr_lookup: PrLookup,
    preserved: set[str],
    base_short: str,
    base_oid: str,
    git: GitRunner,
    depth: int = 0,
    seen: set[Any] | None = None,
) -> bool:
    seen = seen if seen is not None else set()
    seen.add(pr.get("number"))
    merge_commit = _resolve_oid(git, repo, _merge_commit_oid(pr))
    if merge_commit and _is_ancestor(git, repo, merge_commit, base_oid) is True:
        return True
    target = _short_name(str(pr.get("baseRefName", "")))
    if target in preserved:
        return not (_merge_commit_oid(pr) and target == base_short)
    if depth >= MAX_CHAIN_DEPTH or merge_commit is None:
        return False
    for parent in pr_lookup(repo, head=target) or []:
        if _state(parent) != "MERGED" or parent.get("number") in seen:
            continue
        parent_head = _resolve_oid(git, repo, parent.get("headRefOid"))
        if parent_head is None or _is_ancestor(git, repo, merge_commit, parent_head) is not True:
            continue
        if _integrated(parent, repo, pr_lookup, preserved, base_short, base_oid, git, depth + 1, seen):
            return True
    return False


def _last_commit(git: GitRunner, repo: str | Path, oid: str) -> dict[str, str | None]:
    proc = git(repo, "log", "-1", "--format=%an%x09%cI", oid)
    if proc.returncode != 0 or "\t" not in proc.stdout:
        return {"author": None, "committed_at": None}
    author, _, committed = proc.stdout.strip().partition("\t")
    return {"author": author, "committed_at": committed}


def _evaluate_pr(
    result: dict[str, Any],
    pr: dict[str, Any],
    repo: str | Path,
    base_oid: str,
    tip: str,
    git: GitRunner,
) -> tuple[bool, str]:
    raw_oid = pr.get("headRefOid")
    if not isinstance(raw_oid, str) or not OID_PATTERN.match(raw_oid):
        return False, "headRefOid unavailable"
    result["head_ref_oid"] = raw_oid
    head_oid = _resolve(git, repo, raw_oid)
    if head_oid is None:
        return False, "headRefOid not available locally"
    if tip == head_oid or _is_ancestor(git, repo, tip, head_oid) is True:
        _safe(result, 2, f"merged PR #{pr.get('number')} contains the tip")
        return True, result["reason"]
    if _is_ancestor(git, repo, head_oid, tip) is True:
        outside = _ok(git(repo, "rev-list", "--count", tip, "--not", head_oid, base_oid))
        if outside == "0" or patch_in_base(repo, base_oid, tip, head_oid, git) is True:
            _safe(result, 3, f"commits after merged PR #{pr.get('number')} are in the base")
            return True, result["reason"]
        return False, "commits after the PR head are not in the base"
    equivalent = squash_equivalent(repo, base_oid, tip, git)
    if equivalent is True:
        _safe(result, 4, f"patch-equivalent in the base and content in merged PR #{pr.get('number')}")
        return True, result["reason"]
    if equivalent is False:
        return False, "tip diverges from the PR head and its patch is not in the base"
    return False, "tip diverges from the PR head and the comparison is inconclusive"


def classify_branch(
    repo: str | Path,
    branch: str,
    base: str,
    pr_lookup: PrLookup,
    *,
    remote: str | None = None,
    protected: Sequence[str] = (),
    preserved: Sequence[str] = DEFAULT_PRESERVED,
    git: GitRunner = run_git,
) -> dict[str, Any]:
    ref = f"refs/remotes/{remote}/{branch}" if remote else f"refs/heads/{branch}"
    result = _blank(branch, ref)
    if not _valid_name(branch):
        return _pending(result, "unsupported branch name")
    tip = _resolve(git, repo, ref)
    if tip is None:
        return _pending(result, "branch ref not found")
    result["tip_oid"] = tip
    result.update(_last_commit(git, repo, tip))
    base_oid = _resolve(git, repo, base)
    if base_oid is None:
        return _pending(result, "base ref not resolvable")
    base_short = _short_name(base, remote)
    never = _never_name_reason(branch, base_short, protected)
    if never:
        return _pending(result, never, never=True)
    if remote is None:
        used = branches_in_use(repo, git)
        if used is None:
            return _pending(result, "worktree list unavailable")
        if ref in used:
            return _pending(result, "never: checked out in a worktree", never=True)

    heads = pr_lookup(repo, head=branch)
    opened_as_base = pr_lookup(repo, base=branch)
    if heads is None or opened_as_base is None:
        return _pending(result, "PR lookup unavailable")
    if any(pr.get("headRefName") not in (None, branch) for pr in heads):
        return _pending(result, "PR data contradicts the branch name")
    result["pr_numbers"] = sorted(pr["number"] for pr in heads if "number" in pr)
    open_heads = [pr for pr in heads if _state(pr) == "OPEN"]
    if open_heads:
        label = "dependabot branch with an open PR" if branch.startswith("dependabot/") else "head of an open PR"
        return _pending(result, f"never: {label} (#{open_heads[0].get('number')})", never=True)
    open_bases = [pr for pr in opened_as_base if _state(pr) == "OPEN"]
    if open_bases:
        return _pending(result, f"never: base of an open PR (#{open_bases[0].get('number')})", never=True)

    ancestor = _is_ancestor(git, repo, tip, base_oid)
    if ancestor is True:
        return _safe(result, 1, "tip is an ancestor of the base")
    if ancestor is None:
        return _pending(result, "ancestry check failed")

    merged = [pr for pr in heads if _state(pr) == "MERGED"]
    if not merged:
        equivalent = squash_equivalent(repo, base_oid, tip, git)
        if equivalent is True:
            return _pending(result, "patch-equivalent in the base but no merged PR proves the content")
        return _pending(result, "no merged PR and the tip is not an ancestor of the base")
    preserved_set = set(preserved) | {base_short}
    integrated = [pr for pr in merged if _integrated(pr, repo, pr_lookup, preserved_set, base_short, base_oid, git)]
    if not integrated:
        return _pending(result, "merged PR is not integrated into a preserved base")
    reasons = []
    for pr in integrated:
        ok, reason = _evaluate_pr(result, pr, repo, base_oid, tip, git)
        if ok:
            return result
        reasons.append(reason)
    return _pending(result, "; ".join(dict.fromkeys(reasons)))


def _utc_stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")


def _inside(parent: Path, child: Path) -> bool:
    parent_s = os.path.normcase(os.path.realpath(parent))
    child_s = os.path.normcase(os.path.realpath(child))
    return child_s == parent_s or child_s.startswith(parent_s + os.sep)


def plan_branch_deletion(
    repo: str | Path,
    classifications: Sequence[dict[str, Any]],
    backup_dir: str | Path,
    *,
    scope: str = "local",
    remote: str = "origin",
    keep: Sequence[str] = (),
    stamp: str | None = None,
    git: GitRunner = run_git,
) -> dict[str, Any]:
    errors: list[str] = []
    repo_path = Path(repo)
    backup = Path(backup_dir)
    if scope not in ("local", "remote"):
        errors.append(f"unknown scope {scope}")
    if _inside(repo_path, backup):
        errors.append("backup directory is inside the repository")
    keep_names = {_short_name(name, remote) for name in keep}
    in_use = branches_in_use(repo, git) if scope == "local" else set()
    if in_use is None:
        errors.append("worktree list unavailable")
        in_use = set()
    seen: dict[str, str] = {}
    items: list[dict[str, Any]] = []
    for entry in classifications:
        branch = str(entry.get("branch"))
        oid = entry.get("tip_oid")
        if entry.get("status") != "safe" or entry.get("never") or entry.get("rule") not in (1, 2, 3, 4):
            errors.append(f"{branch}: not classified safe")
            continue
        if entry.get("delete_flag") not in ("-d", "-D") or not isinstance(oid, str) or not OID_PATTERN.match(oid):
            errors.append(f"{branch}: incomplete classification")
            continue
        ref = entry["ref"]
        if seen.get(ref, oid) != oid:
            errors.append(f"{branch}: the list gives two different OIDs")
            continue
        seen[ref] = oid
        if branch in keep_names:
            errors.append(f"{branch}: present in both the delete list and the keep list")
            continue
        if f"refs/heads/{branch}" in in_use:
            errors.append(f"{branch}: checked out in a worktree")
            continue
        current = _resolve(git, repo, ref)
        if current != oid:
            errors.append(f"{branch}: the list OID differs from the current ref")
            continue
        if entry["rule"] != 1 and not entry.get("head_ref_oid"):
            errors.append(f"{branch}: rule {entry['rule']} requires a headRefOid")
            continue
        if not any(item["ref"] == ref for item in items):
            items.append(
                {
                    "branch": branch,
                    "ref": ref,
                    "oid": oid,
                    "head_ref_oid": entry.get("head_ref_oid"),
                    "rule": entry["rule"],
                    "delete_flag": entry["delete_flag"],
                    "pr_numbers": list(entry.get("pr_numbers", [])),
                }
            )
    bundle = backup / f"{stamp or _utc_stamp()}-{scope}.bundle"
    manifest = Path(f"{bundle}.manifest.json")
    refs = [item["ref"] for item in items]
    repo_arg = str(repo_path)
    steps: list[dict[str, Any]] = []
    if scope == "remote":
        steps.append({"step": "fetch", "argv": ["git", "-C", repo_arg, "fetch", remote]})
    steps.extend(
        [
            {"step": "bundle", "argv": ["git", "-C", repo_arg, "bundle", "create", str(bundle), *refs]},
            {"step": "verify", "argv": ["git", "-C", repo_arg, "bundle", "verify", str(bundle)]},
            {"step": "list-heads", "argv": ["git", "-C", repo_arg, "bundle", "list-heads", str(bundle)]},
            {"step": "manifest", "path": str(manifest)},
        ]
    )
    steps.extend(
        {"step": "delete", "ref": item["ref"], "oid": item["oid"], "flag": item["delete_flag"]} for item in items
    )
    return {
        "ok": not errors and bool(items),
        "errors": errors if errors or items else ["nothing to delete"],
        "scope": scope,
        "remote": remote,
        "items": items,
        "bundle": str(bundle),
        "manifest": str(manifest),
        "steps": steps,
    }


def delete_local_branch(repo: str | Path, ref: str, oid: str, *, git: GitRunner = run_git) -> dict[str, Any]:
    full = ref if ref.startswith("refs/heads/") else f"refs/heads/{ref}"
    outcome: dict[str, Any] = {"ok": False, "ref": full, "oid": oid, "reason": ""}
    if not OID_PATTERN.match(oid) or not _valid_name(full[len("refs/heads/") :]):
        outcome["reason"] = "invalid ref or OID"
        return outcome
    used = branches_in_use(repo, git)
    if used is None or full in used:
        outcome["reason"] = "worktree list unavailable" if used is None else "checked out in a worktree"
        return outcome
    current = _ok(git(repo, "rev-parse", "--verify", "--quiet", full))
    if current != oid:
        outcome["reason"] = "ref OID changed since approval"
        return outcome
    proc = git(repo, "update-ref", "-d", full, oid)
    if proc.returncode != 0:
        outcome["reason"] = proc.stderr.strip() or "update-ref failed"
        return outcome
    if _ok(git(repo, "rev-parse", "--verify", "--quiet", full)):
        outcome["reason"] = "ref still present after deletion"
        return outcome
    outcome.update(ok=True, reason="deleted")
    return outcome


def _remote_heads(git: GitRunner, repo: str | Path, remote: str) -> dict[str, str] | None:
    proc = git(repo, "ls-remote", "--heads", remote)
    if proc.returncode != 0:
        return None
    heads = {}
    for line in proc.stdout.splitlines():
        oid, _, ref = line.partition("\t")
        if OID_PATTERN.match(oid) and ref:
            heads[ref] = oid
    return heads


def delete_remote_branch(
    repo: str | Path,
    remote: str,
    branch: str,
    oid: str,
    *,
    pr_lookup: PrLookup,
    known_pr_numbers: Iterable[Any] = (),
    protected: Sequence[str] = (),
    git: GitRunner = run_git,
) -> dict[str, Any]:
    full = f"refs/heads/{branch}"
    outcome: dict[str, Any] = {"ok": False, "ref": full, "oid": oid, "reason": "", "halt": False}
    if not OID_PATTERN.match(oid) or not _valid_name(branch):
        outcome["reason"] = "invalid branch or OID"
        return outcome
    never = _never_name_reason(branch, "", protected)
    if never:
        outcome["reason"] = never
        return outcome
    heads = pr_lookup(repo, head=branch)
    bases = pr_lookup(repo, base=branch)
    if heads is None or bases is None:
        outcome.update(reason="PR lookup unavailable", halt=True)
        return outcome
    known = set(known_pr_numbers)
    if any(_state(pr) == "OPEN" for pr in [*heads, *bases]):
        outcome.update(reason="an open PR uses the branch as head or base", halt=True)
        return outcome
    if any(pr.get("number") not in known for pr in heads):
        outcome.update(reason="a new PR uses the same branch", halt=True)
        return outcome
    before = _remote_heads(git, repo, remote)
    if before is None:
        outcome.update(reason="ls-remote failed", halt=True)
        return outcome
    if before.get(full) != oid:
        outcome.update(reason="remote OID changed since approval", halt=True)
        return outcome
    proc = git(repo, "push", f"--force-with-lease={full}:{oid}", remote, "--delete", full)
    if proc.returncode != 0:
        outcome.update(reason=proc.stderr.strip() or "push failed", halt=True)
        return outcome
    after = _remote_heads(git, repo, remote)
    if after is None or full in after:
        outcome.update(reason="branch still present on the remote after deletion", halt=True)
        return outcome
    outcome.update(ok=True, reason="deleted")
    return outcome


def delete_remote_branches(
    repo: str | Path,
    remote: str,
    items: Sequence[dict[str, Any]],
    *,
    pr_lookup: PrLookup,
    batch_size: int = 5,
    protected: Sequence[str] = (),
    git: GitRunner = run_git,
) -> dict[str, Any]:
    initial = _remote_heads(git, repo, remote)
    summary: dict[str, Any] = {"deleted": [], "results": [], "halted": None, "final_check": None}
    if initial is None:
        summary["halted"] = "ls-remote failed"
        return summary
    size = max(1, batch_size)
    for start in range(0, len(items), size):
        for item in items[start : start + size]:
            outcome = delete_remote_branch(
                repo,
                remote,
                item["branch"],
                item.get("oid") or item["tip_oid"],
                pr_lookup=pr_lookup,
                known_pr_numbers=item.get("pr_numbers", ()),
                protected=protected,
                git=git,
            )
            summary["results"].append(outcome)
            if outcome["ok"]:
                summary["deleted"].append(outcome["ref"])
            elif outcome["halt"]:
                summary["halted"] = f"{item['branch']}: {outcome['reason']}"
                break
        if summary["halted"]:
            break
    final = _remote_heads(git, repo, remote)
    expected = {ref: oid for ref, oid in initial.items() if ref not in summary["deleted"]}
    summary["final_check"] = {"ok": final == expected}
    return summary


def _read_heads(output: str) -> set[tuple[str, str]]:
    heads = set()
    for line in output.splitlines():
        oid, _, ref = line.strip().partition(" ")
        if OID_PATTERN.match(oid) and ref:
            heads.add((oid, ref))
    return heads


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def execute_deletion_plan(
    repo: str | Path,
    plan: dict[str, Any],
    *,
    apply: bool = False,
    pr_lookup: PrLookup | None = None,
    guard: Callable[[str | Path], dict[str, Any]] | None = None,
    batch_size: int = 5,
    protected: Sequence[str] = (),
    git: GitRunner = run_git,
) -> dict[str, Any]:
    report: dict[str, Any] = {
        "applied": False,
        "dry_run": not apply,
        "aborted": None,
        "events": [],
        "deleted": [],
        "bundle": plan.get("bundle"),
        "manifest": plan.get("manifest"),
    }
    events = report["events"]
    if not plan.get("ok"):
        report["aborted"] = "plan has errors: " + "; ".join(plan.get("errors", []))
        return report
    if not apply:
        report["would"] = [step["step"] for step in plan["steps"]]
        return report

    def abort(reason: str) -> dict[str, Any]:
        report["aborted"] = reason
        return report

    scope = plan["scope"]
    remote = plan["remote"]
    items = plan["items"]
    if scope == "local":
        verdict = (guard or live_session_guard)(repo)
        events.append({"event": "guard", "blocked": verdict["blocked"]})
        if verdict["blocked"]:
            return abort("live session guard: " + "; ".join(verdict["reasons"]))
    elif pr_lookup is None:
        return abort("remote deletion needs a PR lookup")
    if scope == "remote":
        fetched = git(repo, "fetch", remote)
        events.append({"event": "fetch", "ok": fetched.returncode == 0})
        if fetched.returncode != 0:
            return abort("fetch failed")
        for item in items:
            if _resolve(git, repo, item["ref"]) != item["oid"]:
                return abort(f"{item['branch']}: remote-tracking OID changed after fetch")
    bundle = Path(plan["bundle"])
    if bundle.exists():
        return abort("bundle file already exists")
    bundle.parent.mkdir(parents=True, exist_ok=True)
    refs = [item["ref"] for item in items]
    created = git(repo, "bundle", "create", str(bundle), *refs)
    events.append({"event": "bundle", "ok": created.returncode == 0})
    if created.returncode != 0 or not bundle.is_file():
        return abort("bundle creation failed")
    verified = git(repo, "bundle", "verify", str(bundle))
    events.append({"event": "verify", "ok": verified.returncode == 0})
    if verified.returncode != 0:
        return abort("bundle verification failed")
    listed = git(repo, "bundle", "list-heads", str(bundle))
    heads = _read_heads(listed.stdout)
    complete = listed.returncode == 0 and all((item["oid"], item["ref"]) in heads for item in items)
    events.append({"event": "list-heads", "ok": complete})
    if not complete:
        return abort("bundle heads do not match the approved list")
    size = bundle.stat().st_size
    digest = _sha256(bundle)
    manifest = {
        "created": datetime.now(UTC).isoformat(),
        "scope": scope,
        "bundle": {"path": str(bundle), "bytes": size, "sha256": digest},
        "entries": [
            {
                "ref": item["ref"],
                "sha": item["oid"],
                "head_ref_oid": item["head_ref_oid"],
                "rule": item["rule"],
                "bundle_bytes": size,
                "bundle_sha256": digest,
            }
            for item in items
        ],
    }
    manifest_path = Path(plan["manifest"])
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    written = json.loads(manifest_path.read_text(encoding="utf-8"))
    events.append({"event": "manifest", "ok": written == manifest})
    if written != manifest:
        return abort("manifest could not be verified")
    report["applied"] = True
    if scope == "local":
        for item in items:
            outcome = delete_local_branch(repo, item["ref"], item["oid"], git=git)
            events.append({"event": "delete", "ref": item["ref"], "ok": outcome["ok"]})
            if not outcome["ok"]:
                return abort(f"{item['branch']}: {outcome['reason']}")
            report["deleted"].append(item["ref"])
        return report
    if pr_lookup is None:
        return abort("remote deletion needs a PR lookup")
    summary = delete_remote_branches(
        repo, remote, items, pr_lookup=pr_lookup, batch_size=batch_size, protected=protected, git=git
    )
    for outcome in summary["results"]:
        events.append({"event": "delete", "ref": outcome["ref"], "ok": outcome["ok"]})
    report["deleted"] = summary["deleted"]
    report["final_check"] = summary["final_check"]
    if summary["halted"]:
        return abort(summary["halted"])
    if not summary["final_check"]["ok"]:
        return abort("final ls-remote does not match the approved list")
    return report


def _is_reparse(path: Path) -> bool:
    try:
        info = os.lstat(path)
    except OSError:
        return True
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & REPARSE_ATTRIBUTE)


def is_secret_shaped(name: str) -> bool:
    lowered = name.lower()
    return any(fnmatch.fnmatchcase(lowered, pattern) for pattern in SECRET_SHAPE_PATTERNS)


def _tree_size(root: Path) -> int:
    total = 0
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        for entry in entries:
            path = Path(entry.path)
            if _is_reparse(path):
                continue
            try:
                if entry.is_dir(follow_symlinks=False):
                    stack.append(path)
                else:
                    total += entry.stat(follow_symlinks=False).st_size
            except OSError:
                continue
    return total


def scan_tree(root: Path) -> dict[str, Any]:
    members: list[tuple[str, Path]] = []
    secrets: list[str] = []
    skipped: list[str] = []
    total = 0
    node_modules_bytes = 0
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            entries = sorted(os.scandir(current), key=lambda item: item.name)
        except OSError:
            continue
        for entry in entries:
            path = Path(entry.path)
            relative = path.relative_to(root).as_posix()
            if _is_reparse(path):
                skipped.append(relative)
                continue
            try:
                is_dir = entry.is_dir(follow_symlinks=False)
            except OSError:
                continue
            if is_dir and entry.name == NODE_MODULES:
                size = _tree_size(path)
                node_modules_bytes += size
                total += size
            elif is_dir:
                stack.append(path)
            else:
                try:
                    total += entry.stat(follow_symlinks=False).st_size
                except OSError:
                    continue
                if is_secret_shaped(entry.name):
                    secrets.append(relative)
                else:
                    members.append((relative, path))
    return {
        "members": sorted(members),
        "secret_shaped": sorted(secrets),
        "skipped_links": sorted(skipped),
        "bytes_total": total,
        "bytes_node_modules": node_modules_bytes,
    }


def _inspect_git_pointer(directory: Path) -> tuple[str, str | None]:
    pointer = directory / ".git"
    if pointer.is_dir() and not _is_reparse(pointer):
        return ("standalone-repo", None) if (pointer / "HEAD").is_file() else ("orphan", None)
    if pointer.is_file():
        try:
            text = pointer.read_text(encoding="utf-8", errors="replace")[:4096]
        except OSError:
            return "orphan", None
        match = re.match(r"gitdir:\s*(.+)", text.strip())
        if not match:
            return "orphan", None
        raw = match.group(1).strip()
        target = Path(raw) if os.path.isabs(raw) else directory / raw
        if target.is_dir() and (target / "HEAD").is_file():
            return "valid-gitdir", raw
        return "orphan", raw
    return "orphan", None


def find_orphan_worktrees(
    repo: str | Path, worktree_roots: Sequence[str | Path] = (), *, git: GitRunner = run_git
) -> list[dict[str, Any]]:
    entries = linked_worktrees(repo, git)
    if entries is None:
        return []
    registered = {os.path.normcase(os.path.realpath(entry["worktree"])) for entry in entries if "worktree" in entry}
    roots = [Path(repo) / ".claude" / "worktrees", *(Path(root) for root in worktree_roots)]
    found: list[dict[str, Any]] = []
    for root in roots:
        if not root.is_dir() or _is_reparse(root):
            continue
        for child in sorted(root.iterdir(), key=lambda item: item.name):
            if child.name.startswith(".") or not child.is_dir():
                continue
            record: dict[str, Any] = {
                "path": str(child),
                "name": child.name,
                "kind": "orphan",
                "orphan": False,
                "gitdir_target": None,
                "gitdir_dangling": False,
                "bytes_total": 0,
                "bytes_node_modules": 0,
                "files_outside_node_modules": 0,
                "secret_shaped": [],
                "skipped_links": [],
                "removal": None,
            }
            if _is_reparse(child):
                record["kind"] = "reparse-point"
            elif os.path.normcase(os.path.realpath(child)) in registered:
                record["kind"] = "linked"
            else:
                kind, target = _inspect_git_pointer(child)
                record["kind"] = kind
                record["gitdir_target"] = target
                if kind == "orphan":
                    scanned = scan_tree(child)
                    record.update(
                        orphan=True,
                        gitdir_dangling=target is not None,
                        bytes_total=scanned["bytes_total"],
                        bytes_node_modules=scanned["bytes_node_modules"],
                        files_outside_node_modules=len(scanned["members"]),
                        secret_shaped=scanned["secret_shaped"],
                        skipped_links=scanned["skipped_links"],
                        removal="remove-as-directory-with-helper-after-zip-and-r-rule",
                    )
            found.append(record)
    return found


def archive_orphan_worktree(orphan: dict[str, Any], dest_dir: str | Path, *, apply: bool = False) -> dict[str, Any]:
    if orphan.get("kind") != "orphan" or not orphan.get("orphan"):
        raise ValueError("only a worktree classified as an orphan can be archived")
    source = Path(orphan["path"])
    destination = Path(dest_dir)
    if _inside(source, destination):
        raise ValueError("the archive destination is inside the orphan directory")
    scanned = scan_tree(source)
    members = scanned["members"]
    archive = destination / f"{source.name}.zip"
    manifest = destination / f"{source.name}.zip.manifest.json"
    plan = {
        "applied": False,
        "archive": str(archive),
        "manifest": str(manifest),
        "files": [relative for relative, _ in members],
        "excluded_secret_shaped": scanned["secret_shaped"],
        "excluded_node_modules_bytes": scanned["bytes_node_modules"],
        "skipped_links": scanned["skipped_links"],
        "verified": False,
    }
    if not apply:
        return plan
    if archive.exists():
        raise FileExistsError(str(archive))
    destination.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as bundle:
        for relative, path in members:
            bundle.write(path, relative)
    with zipfile.ZipFile(archive) as check:
        verified = check.testzip() is None and sorted(check.namelist()) == sorted(plan["files"])
    digest = _sha256(archive)
    record = {**plan, "applied": True, "verified": verified, "bytes": archive.stat().st_size, "sha256": digest}
    manifest.write_text(json.dumps(record, indent=2), encoding="utf-8")
    return record


def default_process_scanner() -> tuple[str, list[dict[str, Any]]]:
    proc_root = Path("/proc")
    if proc_root.is_dir() and (proc_root / "self").exists():
        found = []
        for entry in proc_root.iterdir():
            if not entry.name.isdigit():
                continue
            try:
                cwd = os.readlink(entry / "cwd")
                name = (entry / "comm").read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                continue
            found.append({"pid": int(entry.name), "name": name, "cwd": cwd, "cmdline": None})
        return "ok", found
    shell = shutil.which("pwsh") or shutil.which("powershell")
    if os.name != "nt" or not shell:
        return "unavailable", []
    script = "Get-CimInstance Win32_Process | Select-Object ProcessId,Name,CommandLine | ConvertTo-Json -Compress"
    try:
        proc = subprocess.run(
            [shell, "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdin=subprocess.DEVNULL,
            timeout=60,
            check=False,
        )
        data = json.loads(proc.stdout or "[]")
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
        return "unavailable", []
    if isinstance(data, dict):
        data = [data]
    return "partial", [
        {"pid": item.get("ProcessId"), "name": item.get("Name"), "cwd": None, "cmdline": item.get("CommandLine")}
        for item in data
        if isinstance(item, dict)
    ]


def _normalized(path: str) -> str:
    return os.path.normcase(os.path.normpath(path))


def _git_dir(repo: str | Path, git: GitRunner) -> Path | None:
    value = _ok(git(repo, "rev-parse", "--absolute-git-dir"))
    return Path(value) if value else None


def _recent_git_activity(git_dir: Path, now: float, window: float) -> list[str]:
    names = ["index", "HEAD", "ORIG_HEAD", "logs/HEAD", "index.lock", "HEAD.lock"]
    candidates = [git_dir / name for name in names]
    worktrees = git_dir / "worktrees"
    if worktrees.is_dir():
        for child in worktrees.iterdir():
            candidates.extend([child / "index", child / "HEAD"])
    refs = git_dir / "refs" / "heads"
    if refs.is_dir():
        for current, _, files in os.walk(refs):
            candidates.extend(Path(current) / name for name in files)
    recent = []
    for path in candidates:
        try:
            age = now - path.stat().st_mtime
        except OSError:
            continue
        if path.name.endswith(".lock") or age <= window:
            recent.append(str(path))
    return sorted(recent)


def live_session_guard(
    repo: str | Path,
    *,
    process_scanner: Callable[[], tuple[str, list[dict[str, Any]]]] | None = None,
    now: float | None = None,
    window_seconds: float = 900,
    sessions_confirmed_closed: bool = False,
    ignore_pids: Iterable[int] = (),
    git: GitRunner = run_git,
) -> dict[str, Any]:
    reasons: list[str] = []
    roots = {_normalized(str(Path(repo).resolve()))}
    for entry in linked_worktrees(repo, git) or []:
        if entry.get("worktree"):
            roots.add(_normalized(str(Path(entry["worktree"]).resolve())))
    status, processes = (process_scanner or default_process_scanner)()
    skip = {os.getpid(), *ignore_pids}
    matches = []
    for proc in processes:
        if proc.get("pid") in skip:
            continue
        cwd = _normalized(proc["cwd"]) if proc.get("cwd") else None
        cmdline = _normalized(proc["cmdline"]) if proc.get("cmdline") else ""
        for root in roots:
            if (cwd and (cwd == root or cwd.startswith(root + os.sep))) or (cmdline and root in cmdline):
                matches.append({"pid": proc.get("pid"), "name": proc.get("name")})
                break
    if matches:
        reasons.append(f"{len(matches)} process(es) with a working directory or command line in the repository")
    if status != "ok" and not sessions_confirmed_closed:
        reasons.append(f"process scan is {status}: the user must confirm that no session uses the repository")
    git_dir = _git_dir(repo, git)
    current = time.time() if now is None else now
    recent = _recent_git_activity(git_dir, current, window_seconds) if git_dir else []
    if recent:
        reasons.append(f"{len(recent)} repository file(s) written within {int(window_seconds)} seconds or locked")
    blocked = bool(reasons)
    return {
        "blocked": blocked,
        "reasons": reasons,
        "process_scan": "confirmed-closed" if status != "ok" and sessions_confirmed_closed else status,
        "processes": matches,
        "recent_writes": recent,
        "denied_operations": ["branch deletion", "switch", "pull", "gc"] if blocked else [],
    }


def report_unpublished(repo: str | Path, git: GitRunner = run_git) -> dict[str, Any]:
    stashes = []
    listed = git(repo, "stash", "list", "--format=%gd%x09%H%x09%gs")
    for line in listed.stdout.splitlines() if listed.returncode == 0 else []:
        selector, _, rest = line.partition("\t")
        oid, _, subject = rest.partition("\t")
        stashes.append({"selector": selector, "oid": oid, "subject": subject})
    commits = []
    log = git(repo, "log", "--branches", "--not", "--remotes", "--format=%H%x09%s")
    for line in log.stdout.splitlines() if log.returncode == 0 else []:
        oid, _, subject = line.partition("\t")
        commits.append({"oid": oid, "subject": subject})
    per_branch = {}
    heads = git(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads")
    for name in heads.stdout.split() if heads.returncode == 0 else []:
        count = _ok(git(repo, "rev-list", "--count", f"refs/heads/{name}", "--not", "--remotes"))
        if count and count != "0":
            per_branch[name] = int(count)
    return {"stashes": stashes, "unpublished_commits": commits, "unpublished_by_branch": per_branch}


def _local_branch_names(repo: str | Path, remote: str | None) -> list[str]:
    prefix = f"refs/remotes/{remote}/" if remote else "refs/heads/"
    proc = run_git(repo, "for-each-ref", "--format=%(refname)", prefix)
    names = [line[len(prefix) :] for line in proc.stdout.splitlines() if line.startswith(prefix)]
    return sorted(name for name in names if name != "HEAD")


def _emit(payload: Any) -> None:
    sys.stdout.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only predicates and guarded deletions for the projects scope.")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("classify", "delete"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--repo", required=True)
        cmd.add_argument("--base", required=True)
        cmd.add_argument("--remote")
        cmd.add_argument("--branch", action="append", default=[])
        cmd.add_argument("--protected", action="append", default=[])
    delete = sub.choices["delete"]
    delete.add_argument("--backup-dir", required=True)
    delete.add_argument("--apply", action="store_true")
    delete.add_argument("--batch-size", type=int, default=5)
    for name in ("delete", "guard"):
        cmd = sub.choices.get(name) or sub.add_parser(name)
        cmd.add_argument("--confirmed-closed", action="store_true")
        cmd.add_argument("--window-seconds", type=float, default=900)
        cmd.add_argument("--ignore-pid", type=int, action="append", default=[])
    sub.choices["guard"].add_argument("--repo", required=True)
    orphans = sub.add_parser("orphans")
    orphans.add_argument("--repo", required=True)
    orphans.add_argument("--root", action="append", default=[])
    sub.add_parser("unpublished").add_argument("--repo", required=True)
    archive = sub.add_parser("archive")
    archive.add_argument("--repo", required=True)
    archive.add_argument("--root", action="append", default=[])
    archive.add_argument("--name", required=True)
    archive.add_argument("--dest", required=True)
    archive.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)

    if args.command in ("classify", "delete"):
        names = args.branch or _local_branch_names(args.repo, args.remote)
        entries = [
            classify_branch(args.repo, name, args.base, gh_pr_lookup, remote=args.remote, protected=args.protected)
            for name in names
        ]
        if args.command == "classify":
            _emit(entries)
            return 0
        safe = [entry for entry in entries if entry["status"] == "safe"]
        plan = plan_branch_deletion(
            args.repo, safe, args.backup_dir, scope="remote" if args.remote else "local", remote=args.remote or "origin"
        )

        def local_guard(repo: str | Path) -> dict[str, Any]:
            return live_session_guard(
                repo,
                sessions_confirmed_closed=args.confirmed_closed,
                window_seconds=args.window_seconds,
                ignore_pids=args.ignore_pid,
            )

        guard_fn = None if args.remote else local_guard

        report = execute_deletion_plan(
            args.repo,
            plan,
            apply=args.apply,
            pr_lookup=gh_pr_lookup,
            guard=guard_fn,
            batch_size=args.batch_size,
            protected=args.protected,
        )
        pending = [entry for entry in entries if entry["status"] != "safe"]
        _emit({"plan": plan, "report": report, "pending": pending})
        return 0 if plan["ok"] and not report["aborted"] else 2
    if args.command == "guard":
        verdict = live_session_guard(
            args.repo,
            sessions_confirmed_closed=args.confirmed_closed,
            window_seconds=args.window_seconds,
            ignore_pids=args.ignore_pid,
        )
        _emit(verdict)
        return 2 if verdict["blocked"] else 0
    if args.command == "orphans":
        _emit(find_orphan_worktrees(args.repo, args.root))
        return 0
    if args.command == "unpublished":
        _emit(report_unpublished(args.repo))
        return 0
    found = [item for item in find_orphan_worktrees(args.repo, args.root) if item["name"] == args.name]
    if len(found) != 1:
        sys.stderr.write("exactly one orphan worktree must match --name\n")
        return 2
    _emit(archive_orphan_worktree(found[0], args.dest, apply=args.apply))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
