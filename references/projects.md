# Scope `projects`: git repository cleanup

Read `SKILL.md` first; the R rule and the never-list there bind every step below.

This scope never discards work. It does not stash, never deletes ignored files,
never expires reflogs, never touches a linked worktree, and deletes a branch
only when one of the proof rules below applies, after a verified `git bundle`.
Removing untracked files with git, and garbage-collecting the object store, are
not run by this skill. The predicates live in `scripts/git_predicates.py`
(stdlib only, run with `"$SKILLS_PYTHON"`); every subcommand is read-only
unless it is given `--apply`, and `--apply` is passed only after the user
confirmed the exact list (R rule).

## Scopes served by this file

`projects` runs every step below. `branches` runs only the branch steps (5, 5b
and 5c) and `worktrees` only step 9, both with the same repo resolution, target
branch, live-session guards and report lines. `report` lists what each of them
would do and changes nothing.

## Repo resolution

The first source that yields a non-empty list wins:

1. `config.repos` (an explicit path list in `config/maintenance.json`).
2. `data/repos.json`, same shape:
   ```json
   {
     "repos": [
       "<absolute-path-to-repo-a>",
       "<absolute-path-to-repo-a>/submodule"
     ]
   }
   ```
3. Every directory with a `.git` **directory** directly under
   `$env:<config.repos_root_env>` (the env var named by `config.repos_root_env`,
   default `SKILLS_REPOS_ROOT`), discovered dynamically.
4. None of the above resolve: report `projects: not configured, see SETUP.md`
   and skip the scope.

**Linked worktrees are skipped.** An entry whose `.git` is a *file* (a linked
worktree or a submodule checkout) is never checked out, cleaned, pruned or
garbage collected by this scope. Report it as `<path>: worktree, skipped`.
Never run `git worktree remove` or `git worktree prune`. A folder that is not
registered as a worktree at all is handled by step 9 (orphan worktrees), and
never with git.

## Target branch

`config.target_branch` selects the branch each repo is synced to:

- `null` (default): the remote default branch, from
  `git symbolic-ref --short refs/remotes/origin/HEAD` (strip `origin/`).
- A literal name (`main`): that branch.
- A glob (`release-*`): the matching remote branch with the most recent commit,
  from `git for-each-ref --sort=-committerdate --format='%(refname:short)' 'refs/remotes/origin/<glob>'`.

If no branch resolves, report `<repo>: no target branch, skipped`.

## Per-repo steps (safe by default)

Run sequentially, one repo at a time. Record the original branch first
(`git branch --show-current`). Run the live-session guard first, before any
step that writes (see "Live-session guards"). A blocked guard turns the repo
into report-only: steps 3 and 6 and every deletion are skipped.

Order: guard, 1 and 2, then the branch steps 5, 5b and 5c classified against
`origin/<target>` (they only delete refs), and only then the sync of step 3.
Fetch writes only `refs/remotes` and `FETCH_HEAD`, which the guard does not
watch, whereas switch and pull write `HEAD`, the index and the target ref, which
it reads as a live session.

1. **Inspect.** `git --no-optional-locks status --porcelain`. When the working tree is dirty, do
   not stash and do not switch branches: run only steps 2 and 7, and report
   `<repo>: uncommitted changes, branch sync skipped`.
2. **Fetch.** `git fetch`, with no prune option and no `--force` (they delete
   or move refs and tags); stale remote-tracking refs are kept and shown in the
   report. Mention the prune options as an opt-in only when the user asks for it.
3. **Sync (after steps 5 to 5c).** Clean tree only: `git switch <target>` (create the tracking branch
   with `git switch --track origin/<target>` when missing), then
   `git pull --ff-only`. A failed fast-forward is reported, never forced.
4. **Untracked files (report only).** List them with
   `git ls-files --others --exclude-standard` (ignored files such as `.env`,
   local IDE state and agent markers never appear). Removing them with git is
   not run by this skill; a file the user wants gone goes through
   `Invoke-SafeDelete` after the R rule. Built-in excludes, never listed as
   candidates: `.idea`, `.vscode`, `.claude`, `.agents`, `.mcp`, `custom`,
   `.env*`, `*.local.*`, `pyrightconfig.json`, `pyright-envs.toml`,
   `.ai-memory.toml`; extend with `config.repos_clean_excludes`. Exclude
   patterns are bare names (`pyrightconfig.json`), not anchored
   (`/pyrightconfig.json`).
5. **Merged branches (report, then R rule).** Candidates are
   `git branch --merged <target> --format='%(refname:short)'` minus: the target,
   the original branch, every name in
   `config.protected_branches`, and every branch checked out in any worktree
   (`git worktree list --porcelain`, lines `branch refs/heads/<name>`). Show the
   list; after confirmation delete each with `git branch -d <name>` (lowercase:
   git refuses unmerged branches). Branches that are
   pushed but not merged stay; list them as `unmerged, kept`. Branches whose
   merge cannot be seen by `--merged` (squash merges) are handled by step 5b,
   and remote branches by step 5c.
6. **Return.** `git switch <original>`, only when step 3 switched.
7. **Housekeeping (report only).** Nothing in this step deletes. The skill
   does not garbage-collect the object store, does not prune LFS objects and
   never expires reflogs, clears stashes or prunes unreachable objects: reflogs
   keep stash entries and recently reset work recoverable. Report the size of
   the object store and whether the repo uses LFS.
8. **Submodule object stores (report-only).** Compare each `.git/modules/<sub>`
   size with the parent's object store. When it is more than twice as large,
   report it with the re-clone recipe below; run the recipe only after the R
   rule and only when the submodule has a clean tree and no unpushed commits
   (`git -C <sub> status --porcelain` empty and `git -C <sub> log --branches --not --remotes` empty):
   `git submodule deinit -f <sub>`, remove `.git/modules/<sub>`,
   `git submodule update --init <sub>`.

## Step 5b: squash-merge section

A squash merge leaves no ancestry, and `git cherry` compares commit by commit,
so neither `git branch --merged` nor `git cherry` alone can prove one. Classify
each local branch against the target with
`"$SKILLS_PYTHON" scripts/git_predicates.py classify --repo <repo> --base <target>`.
The rules run in this order, and a branch is `safe` only when one holds:

1. The tip is an ancestor of the base (`git branch -d` is enough).
2. A pull request for the branch is `MERGED`, the tip equals or is an ancestor
   of its `headRefOid`, and the PR was integrated into a preserved base
   (`main`, `master`, `dev` or the target), directly or through a chain of
   merged PRs that reaches one of them.
3. A merged PR exists but the tip is ahead of `headRefOid`: only the range
   `headRefOid..tip` counts, and it must already be in the base.
4. The tip diverged from the PR head (amended, rebased) and its patch is
   equivalent to commits already in the base (`git cherry`, or a squashed
   probe commit built with `git commit-tree`), and the content is also in a
   merged PR. Equivalence without a merged PR stays pending.

Everything else is `pending`: no ancestry in either direction, `headRefOid`
unavailable or missing locally, more than one merge-base, an inconclusive
probe, or a PR lookup that failed. The probe runs in a throwaway shared clone,
so the repository gets no new objects.

A branch is never a candidate (`never: true`) when it is the base, matches
`main`, `master`, `dev`, `develop`, `dev-*`, `release/*`, `release-*`, `epic/*`
or `config.protected_branches`, is checked out in any worktree, is the head or
the base of an open PR, or is a dependabot branch with an open PR.

Order of every deletion, enforced by `delete`: live-session guard, `git bundle
create` for all refs, `git bundle verify`, `git bundle list-heads` (every ref
and SHA must be listed), a manifest next to the bundle (ref, SHA, `headRefOid`,
size and sha256 of the bundle), and only then the deletion. The backup folder
is `config.cold_storage_root` (never inside the repository), and the bundle must
exist before any branch goes. Without `--apply` the command is a dry run: it
prints the plan and changes nothing, not even the bundle.

The exception, in the exact words that `SKILL.md`, `SETUP.md` and `README.md`
repeat:

git branch -D is allowed only in the squash-merge section of projects.md, after a verified git bundle, rules 1 to 3 and the R rule.

Rule 4 follows the same locks. The helper removes the ref with
`git update-ref -d refs/heads/<name> <oid>`, which is atomic and bound to the
approved OID: if the ref moved since the list was approved, nothing is deleted.
Use it instead of typing `git branch -D`. `-D` has no other use in this skill;
a branch the user explicitly orders deleted outside rules 1 to 4 is a manual
action of the user, not an automated path of this skill.

## Step 5c: remote branches

Same classification, with `--remote origin` (the base is the remote base, for
example `origin/main`). Before the batch, the main agent lists open PRs with
pagination (a lookup that returns the page limit is treated as unavailable),
and the author and last-commit date of each branch; branches by other authors
are shown separately. Never delete `main`, `master`, `dev`, `release/*`,
`epic/*`, a branch that is the head or the base of an open PR (deleting a base
closes the dependent PR), or a dependabot branch with an open PR. Fetch first,
and bundle from `refs/remotes/<remote>/<branch>`.

The deletion is a visible action: run it only after the user confirms the final
list and count. Each branch is removed with
`git push <remote> --delete refs/heads/<branch> --force-with-lease=refs/heads/<branch>:<oid>`,
in small batches, with the PR lookup renewed before every branch. A changed
OID, a new PR for the same branch or an open PR stops the batch and sends the
branch back to inventory, bundle and confirmation. At the end,
`git ls-remote --heads <remote>` must equal the approved list minus the
deleted refs.

## Step 9: orphan worktrees

An orphan is a folder under `.claude/worktrees/*` (or a path in
`config.worktree_roots`) that is absent from `git worktree list` and has no
valid `.git`: no `.git`, or a `.git` file whose `gitdir` target does not exist.
Folders starting with a dot are skipped, and a linked worktree is never
touched. List them with `scripts/git_predicates.py orphans --repo <repo>`; the
output has size, `node_modules` size, the count of files outside
`node_modules`, and the secret-shaped names (`.env*`, `*.pem`, `*.key`,
`*.p12`, `credentials*`), counted but never opened.

For each orphan the user selected: run `Get-PathLocker` on it, archive
everything that is not `node_modules` and not secret-shaped with
`scripts/git_predicates.py archive --repo <repo> --name <folder> --dest <folder under config.cold_storage_root>`
(hidden files, listing and sha256 verified), then the R rule, then remove it
as a directory with `Invoke-SafeDelete`. Never use `git worktree remove`, and
never try to register, repair or force the folder.

Secret-shaped files are never copied, so they must not disappear with the
folder. When `secret_shaped` is empty, remove the whole folder. When it is not,
remove every other item one by one with `Invoke-SafeDelete`, leave the
secret-shaped files and the folders that contain them, report the folder as
"partially removed, secrets kept", and ask the user where those files should go
(a location with its own access control) before anything else happens to them.

## Step 10: stashes and unpublished commits (report only)

`scripts/git_predicates.py unpublished --repo <repo>` lists stashes and the
commits returned by `git log --branches --not --remotes`, with a count per
branch. It touches nothing. Branches with unpublished commits are never
deleted by the proof rules above.

## Step 11: build artifacts

Candidates per repo: `.turbo`, `dist`, `build`, `cdk.out` and linter caches
such as `.mypy_cache` and `.ruff_cache`. A candidate must be ignored by git
(`git check-ignore -q <path>` succeeds), must not be held by a process
(`Get-PathLocker`) and must be older than 30 days when the repo is live (the
live-session guard blocks, or its newest commit is newer than that age); 7 days
only when the user says so for that repo. Never `.next` in a live repo.
"Ignored" does not prove that it can be rebuilt: note the rebuild command and
the lockfile, and back the folder up first when neither exists. Removal goes
through `Invoke-SafeDelete` after the R rule.

## Live-session guards

`scripts/git_predicates.py guard --repo <repo>` blocks when a process has its
working directory (or, on Windows, its command line) inside the repository or
any of its worktrees, when files that signal activity (index, `HEAD`, local
branch refs, locks) were written within `--window-seconds` (default 900), or
when the process list cannot be read, because a failed check counts as doubt.
The agent running the skill passes its own PID with `--ignore-pid`. Once the
user confirms that every other session on the repository is closed, pass
`--confirmed-closed`; the recent-write check still applies.

While the guard blocks, the scope does not switch, pull, delete branches or
touch the repo beyond reading; deletion batches wait for a coordinated close of
the sessions on that repository, one window per repository.

## Report lines

Per repo: target branch, `synced | skipped (<reason>)`, untracked files
listed (count), merged branches deleted, squash-merged branches deleted (rule
and bundle path), remote branches deleted, pending branches with their reason,
unmerged branches kept, orphan worktrees archived and removed, stashes and
unpublished commits (counts), build artifacts removed, guard verdict,
worktrees skipped.
