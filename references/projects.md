# Scope `projects`: git repository cleanup

Read `SKILL.md` first; the R rule and the never-list there bind every step below.

This scope never discards work. It does not stash, never deletes ignored files,
never expires reflogs, never touches a linked worktree, and deletes a branch
only when one of the proof rules below applies, after a verified `git bundle`
and only as an item of an approved plan (see "Deleting branches from an
approved plan"). Removing untracked files with git, and garbage-collecting the
object store, are not run by this skill. The predicates live in
`scripts/git_predicates.py` (stdlib only, run with `"$SKILLS_PYTHON"`); every
subcommand is read-only unless it is given `--apply` (apart from the
simulation side effects listed in the next section), and `--apply` is passed
only after the user confirmed the exact list (R rule).

## Simulation side effects and the cold storage gate

A simulation (`classify`, `delete` or `archive` without `--apply`, and the
`report` scope) is not strictly write-free. These writes are accepted, and
nothing else is written:

- `git fetch` writes remote-tracking refs, objects and `FETCH_HEAD` inside the
  repository's `.git` (never a branch, a tag or the working tree).
- The analysis probe of step 5b runs in a throwaway bare clone
  (`git clone --bare --shared`), created outside every target repository and
  linked worktree and outside every cloud sync root, and removed afterwards.
  It adds no object to the target. The default location is the system temporary
  folder; `--scratch-clone-root <dir>` pins another one. The command refuses a
  folder that is missing, inside the target repository or one of its
  worktrees, or under a sync root, before it classifies anything. Inside the
  library the same refusal turns the probe into `pending`.
- The report file the skill writes for the run.

A dry run never creates a bundle, a manifest, a backup folder, an execution log
line or a ref change.

Before any bundle or archive, and already in the dry run, the code verifies
`config.cold_storage_root`, passed as `--cold-storage-root` (required by
`delete` and `archive`; `--backup-dir` and `--dest` must sit inside it, and the
root itself is never created):

1. It exists and is a directory.
2. It is outside every git tree: no `.git` entry (or bare repository layout) in
   it or in any parent, and not inside the target repository.
3. It is not under a cloud sync root. `--sync-root` is repeatable and takes the
   values of `config.cloud_sync_roots`; the check always adds `OneDrive`,
   `OneDriveConsumer` and `OneDriveCommercial` from the environment and, on
   Windows, every `UserFolder` under
   `HKCU\Software\Microsoft\OneDrive\Accounts`. Other sync products must be
   listed in `config.cloud_sync_roots`.
4. On Windows, the access control list (read as SDDL with `Get-Acl`, matched by
   SID or alias, so it does not depend on the display language) has no allow
   entry for a broad principal: Everyone (`WD`, `S-1-1-0`), Users (`BU`),
   Authenticated Users (`AU`), Interactive (`IU`, `S-1-5-4`), Anonymous (`AN`),
   Batch (`BG`), Network (`NU`), Guests (`LG`) and the domain Users and Guests
   groups (`S-1-5-21-*-513`, `S-1-5-21-*-514`). Any right counts, whether it is
   written as a generic alias (`FR`, `FA`, `GR`, `GA`) or as specific bits
   (`CC`, `DC`, `LC`, `SW`, `LO`, `RC` and combinations such as `CCSWLORC`);
   only a bare SYNCHRONIZE right is ignored. An unknown right token on a broad
   principal is inconclusive. A folder under a drive root usually inherits an
   entry for Users and is refused until the inheritance is broken. On other
   platforms the mode must have no group write and no access for others
   (`0o700` or `0o750`). Prepare the root once, before the first plan: create
   it with inheritance disabled and only your account, SYSTEM and
   Administrators allowed. Otherwise every git plan of the run fails with
   `cold-storage-unverified`, also on a dry run.

Every path the command receives (`--cold-storage-root`, `--backup-dir`,
`--dest`) is resolved to an absolute path first, before any check, and git is
always given absolute paths. A relative path that lands inside the repository,
in one of its worktrees or under a git tree is refused like an absolute one.

Any check that cannot be concluded counts as a refusal: the plan stops with
`cold-storage-unverified` and its reason. The result is recorded in the plan
and in every manifest (`cold_storage`), and `delete --apply` verifies the root
again right before the bundle, so a replayed plan cannot skip the gate.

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
Never change worktree registration with git (`SKILL.md` names the excluded
commands). A folder that is not registered as a worktree at all is handled by
step 9 (orphan worktrees), and never with git.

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
   report. Pruning is never offered or run by this skill.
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
   list and take it through step 5b: the deletion itself is an item of an
   approved plan, executed by `git_predicates.py delete` after a verified
   bundle. A typed `git branch -d <name>` (lowercase, which git refuses for an
   unmerged branch) is a manual action of the user, never an automated step of
   this skill, because it has no bundle, no approved identity and no log.
   Branches that are pushed but not merged stay; list them as `unmerged, kept`.
   Branches whose merge cannot be seen by `--merged` (squash merges) are
   handled by step 5b, and remote branches by step 5c.
6. **Return.** `git switch <original>`, only when step 3 switched.
7. **Housekeeping (report only).** Nothing in this step deletes. The skill
   does not garbage-collect the object store, does not prune LFS objects and
   never expires reflogs, clears stashes or prunes unreachable objects: reflogs
   keep stash entries and recently reset work recoverable. Report the size of
   the object store and whether the repo uses LFS.
8. **Submodule object stores (report-only).** Compare each `.git/modules/<sub>`
   size with the parent's object store. When it is more than twice as large,
   report the sizes and whether the submodule has a clean tree and no
   unpushed commits (`git -C <sub> status --porcelain` empty and
   `git -C <sub> log --branches --not --remotes` empty). This skill neither
   deinitialises a submodule nor removes anything under `.git/modules`: the
   re-clone is a manual action of the user.

## Step 5b: squash-merge section

A squash merge leaves no ancestry, and `git cherry` compares commit by commit,
so neither `git branch --merged` nor `git cherry` alone can prove one. Classify
each local branch against the target with
`"$SKILLS_PYTHON" scripts/git_predicates.py classify --repo <repo> --base <target>`
(optionally `--scratch-clone-root <dir>` and `--sync-root <dir>`, see above).
The rules run in this order, and a branch is `safe` only when one holds:

1. The tip is an ancestor of the base (a typed `git branch -d` would accept it).
2. A pull request for the branch is `MERGED`, the tip equals or is an ancestor
   of its `headRefOid`, and the integration is proved inside the repository,
   not by the PR metadata alone. The PR must report a merge commit (a merged PR
   with none is `pending`), and either that commit, when it is known locally, or
   the PR's `headRefOid` must be an ancestor of an existing preserved ref
   (`refs/heads/<p>` or `refs/remotes/<remote>/<p>` for `main`, `master`,
   `dev` or the target), directly or through a chain of merged PRs, each one
   reporting its merge commit, that ends at such a ref. A merged PR into a
   base that does not exist here supplies no such ref, so unless its commits
   are reachable from another preserved ref the branch stays `pending`, and
   so it does when the merge commit is only reachable from an unpreserved
   branch.
3. A merged PR exists but the tip is ahead of `headRefOid`: only the range
   `headRefOid..tip` counts, and it must already be in the base.
4. The tip diverged from the PR head (amended, rebased) and its patch is
   equivalent to commits already in the base (`git cherry`, or a squashed
   probe commit built with `git commit-tree`), and a merged PR integrated into
   a preserved base proves the content. Equivalence without such a merged PR
   stays `pending`, and a branch under this rule is removed only by the helper,
   never by a typed branch command.

Everything else is `pending`: no ancestry in either direction, `headRefOid`
unavailable or missing locally, more than one merge-base, an inconclusive
probe, or a PR lookup that failed. The probe runs in a throwaway shared clone,
so the repository gets no new objects.

A branch is never a candidate (`never: true`) when it is the base, matches
`main`, `master`, `dev`, `develop`, `dev-*`, `release/*`, `release-*`, `epic/*`
or `config.protected_branches`, is checked out in any worktree, is the head or
the base of an open PR, or is a dependabot branch with an open PR. Names and
patterns are compared without regard to letter case, and the command resolves
the name against the real ref listing (`git for-each-ref`): a name that
differs only in case from an existing ref or from a protected name is refused
(`Main` can never reach `main`, even on a case-insensitive file system), and so
is a name that starts with `-`, contains `..`, spaces, control characters, `:`,
`@{` or a refspec form, or ends in `.lock`.

### Deleting branches from an approved plan

`delete` never decides what to delete. It consumes a plan the owner approved
and executes only the items of that plan: there is no "delete every safe
branch" mode, and `delete` has no `--branch` selector (`classify` keeps
`--branch` for listing only).

1. Classify and show the list (`classify`, read-only). The owner decides branch
   by branch.
2. Build the plan with `New-CleanupPlan` (`scripts/plan.ps1`, schema in
   `SETUP.md`, section 11), one item per approved branch. `action` is
   `git-update-ref-delete` for a local branch, with `path` set to the full ref
   `refs/heads/<name>`, or `git-push-delete` for a remote branch, with `path`
   set to the remote-tracking ref `refs/remotes/<remote>/<name>`.
   `approved_identity` is the lowercase 40-character OID that `classify`
   printed as `tip_oid`, `decision` is `approved` with `decided_by` and
   `decided_utc`, and `evidence_state` is `ok`.
3. The plan's `plan_sha256` is the hash token. Show it to the owner and pass it
   back as `--expected-plan-sha256`. It is the SHA-256 of the canonical JSON
   that `ConvertTo-CanonicalJson` produces; `git_predicates.py` recomputes it
   with the same rule and a test proves that both give the same value.
4. Create the log with `New-ExecutionLog` (`scripts/execution_log.ps1`) and
   pass its `execution-log.jsonl` as `--execution-log`. It is required, also on
   a dry run, and the folder name is the run id. `--lot <name>` names the batch
   (default `git-branches`).
5. Run `"$SKILLS_PYTHON" scripts/git_predicates.py delete --repo <repo> --base
   <base> --plan <plan.json> --expected-plan-sha256 <hash> --execution-log
   <log> --backup-dir <dir> --cold-storage-root <root>` as a dry run, then the
   same command with `--apply`. For a local branch, `--apply` also needs
   `--confirmed-closed <repo> --confirmed-by <name>` when the process list
   cannot be read (see "Live-session guards").

The command refuses, before any bundle:

- a file that is not a version 2 plan, a recomputed hash that differs from the
  declared `plan_sha256` or from `--expected-plan-sha256`, and a plan with
  duplicate keys, floating-point numbers or ambiguous timestamps;
- a plan in which any item, of any action, is `pending` or has
  `evidence_state` `unknown` (`plan-has-pending`): nothing runs, even for the
  items that are approved;
- an `approved` item whose identity is not 40 lowercase hexadecimal characters,
  or whose `path` is not a valid ref of the scope. `rejected` items and items
  of another action are skipped, and `git-branch-delete` items (a typed
  `git branch -d`) are manual by definition and never executed;
- an item that no longer classifies as `safe` (never-list, worktree, open PR,
  rule) or whose ref is not at the approved OID. The item is written to the log
  as `refused`, and nothing is bundled or deleted. The only relaxation is an
  owner order (rule 5, below), which waives the merge proof and nothing else.

Order of every deletion, enforced by `delete`: plan check, live-session guard,
`git bundle create` for all refs, `git bundle verify`, `git bundle list-heads`
(every ref and SHA must be listed), a restore test that fetches every bundled
ref into a throwaway bare repository under the cold storage root and requires
every OID to match (the bundle stays in place if it fails, and nothing is
deleted), a manifest next to the bundle (ref, SHA,
`headRefOid`, plan item id, size and sha256 of the bundle, the plan hash and
the guard confirmation), and only then the deletion, item by item. For each
item the log receives an `attempt` line before the ref is touched and a
`result` line (`ok` or `failed`; `refused` when a precondition fails before the
change) afterwards, in the schema of `references/execution-log.md`. The batch
stops at the first item that is not `ok`, and a run whose log already holds a
failure or an open attempt does not start. A bundle left behind by a failed run
is reported as `orphan_bundle`. The backup folder is inside
`config.cold_storage_root` (never inside the repository, and only after the
gate above), and the bundle must exist before any branch goes. Without
`--apply` the command is a dry run: it prints the plan and changes nothing, not
even the bundle or the log. If a ref moved between the approved list and the
run, its item is refused and written to the log as `refused`, and the whole run
aborts with a plan error before any bundle is created, so nothing at all is
bundled or deleted. Rebuild the plan from a fresh `classify` after the owner
re-approves. The run log passed to `delete` should be a run of its own
(`New-ExecutionLog` with a separate `-RunId`): the branch deletion stops on any
failure or open attempt anywhere in its log, whatever the lot.

The exception, in the exact words that `SKILL.md`, `SETUP.md` and `README.md`
repeat:

git branch -D is allowed only in the squash-merge section of projects.md, after a verified git bundle, rules 1 to 3 and the R rule.

The destructive command that really runs, for rules 1 to 4 alike, is the
helper's `git update-ref -d refs/heads/<name> <oid>` on the local ref, which is
atomic and bound to the approved OID: if the ref moved since the list was
approved, nothing is deleted. Rule 4 follows the same locks and needs the
merged PR on top; without it the branch stays `pending`. The skill and the
helper never type `git branch -D`: it can only be a manual action of the user,
on the approved paths above (a branch under rules 1 to 3 after the verified
bundle). The classifier prints a `delete_flag` (`-d` or `-D`) only to say which
typed command would be equivalent; it is information, never an instruction,
and the step of the plan is `update-ref`.

A branch without an `approved` item in a verified plan is never deleted, and
the OID in the item is the one the bundle lists.

### Rule 5: owner order

Rules 1 to 4 prove that a branch is merged. Some branches the owner wants gone
can never pass them: a colleague's branch with commits that are not in the
base, archived work, or any branch of a repository without a PR lookup (a
Bitbucket remote, or `gh` failing). Rule 5 lets the owner order such a
deletion consciously, inside the signed plan, and changes nothing else.

- **Tokens.** The plan item's `rule` text is a token list separated by
  whitespace, commas or semicolons, compared exactly and with letter case.
  `owner-order` marks the item as an owner order. `no-pr-lookup` is honoured
  only next to `owner-order`. On an item that carries `owner-order`, every
  other token must be `no-pr-lookup` or a token another rule already defines
  (`links-unlinked`, `irrecoverable-accepted`, `secrets-accepted[:<hash>]`,
  `devtree-accepted[:<hash>]`, `artifact-of:<id>`); any other word refuses
  the whole plan with `rule-token-unknown:<id>`, so a note such as
  `not an owner-order` can never grant one. Only `git-update-ref-delete` and
  `git-push-delete` items read the tokens; on any other action they are
  ignored, and `git-branch-delete` stays a manual action. The tokens are part
  of the plan, so they change `plan_sha256`: adding one after approval is a
  hash mismatch.
- **Classification still runs.** An owner-ordered item is classified like any
  other, and its result is kept as evidence (`evidence` in the manifest). If it
  classifies `safe`, it keeps its rule 1 to 4 and the token has no effect. If
  it does not, the item becomes rule 5 (`delete_flag` `-D`, `owner_order:
  true`) only when the classifier's guards ran and passed and it stopped at the
  merge evidence; the waived part is the merge proof alone.
- **What it never overrides.** The never-list (protected names such as `main`,
  `master`, `dev`, `develop`, `dev-*`, `release/*`, `release-*`, `epic/*` and
  `config.protected_branches`, which `delete` reads from
  `config/maintenance.json` and merges with `--protected`; the base branch;
  the remote's default branch, read from `refs/remotes/<remote>/HEAD` when it
  is set; a name that differs only in case from a ref or a protected name; a
  branch checked out in any worktree, or the target of a rebase or bisect in
  progress in the main worktree or any linked one; the head or base of an open
  PR the lookup reports; a dependabot branch with an open PR), a ref that is
  missing, a ref whose OID differs from `approved_identity`, a ref listing,
  worktree, base or ancestry check that failed or could not run (an unreadable
  worktree state file counts as failed), PR data that contradicts the branch
  name, and a shallow repository (`shallow-repository`: its bundle cannot be
  restored).
- **PR lookup.** The lookup asks twice, for the branch as head and as base. If
  either answer is missing, the lookup counts as unavailable, but an open PR
  in the half that answered still refuses the item. An unavailable lookup
  refuses the item with `PR lookup unavailable` unless its `rule` also carries
  `no-pr-lookup`. That token is honoured only when the lookup really is
  unavailable while the plan is prepared: if the lookup answers, the waiver is
  dropped (`no_pr_lookup: false`), the normal PR guard applies, and a lookup
  that fails later at run time aborts the item. With the waiver in force, no
  PR check runs for that item: an open PR that the forge cannot report is not
  seen, which is exactly what the owner accepted. If the lookup happens to
  answer at run time, an open or new PR still stops the item.
- **Same execution.** The cold storage gate, `git bundle create` for every ref
  of the batch, `git bundle verify`, `git bundle list-heads`, the restore test,
  the manifest re-read, the live-session guard for local branches, the
  OID-pinned `git update-ref -d`, the lease-pinned push for remote branches,
  the `attempt` and `result` lines in the execution log, the stop at the first
  failure and the batch size all apply unchanged. Rule 5 needs no
  `headRefOid`. Each manifest entry records `rule`, `owner_order`,
  `no_pr_lookup` and the classification `evidence`. Rule 5 is accepted only
  from a plan item that carries the token: the planner and the executor refuse
  a rule 5 entry whose approval lacks the owner order.

A branch with commits outside the base is only recoverable from the bundle
after a rule 5 deletion. The bundle lists each ref under its full name:
restore a local branch with `git fetch <bundle> refs/heads/<name>:refs/heads/<name>`,
and a remote branch with
`git fetch <bundle> refs/remotes/<remote>/<name>:refs/heads/<name>`, then push
that branch back to the remote. A shallow repository is refused before any
bundle, because a bundle made from it lacks the history it would need.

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
list and count. The destructive commands are exactly two: a local branch goes
with `git update-ref -d refs/heads/<name> <oid>` (step 5b, bound to the
approved OID), and a remote branch with the push below, bound to the same OID
by the lease. The manual-only exception of step 5b does not extend to remote
branches. Each remote branch is removed with
`git push <remote> --delete refs/heads/<branch> --force-with-lease=refs/heads/<branch>:<oid>`,
in small batches, with the PR lookup renewed before every branch. A changed
OID, a new PR for the same branch or an open PR stops the batch and sends the
branch back to inventory, bundle and confirmation. At the end,
`git ls-remote --heads <remote>` must equal the approved list minus the
deleted refs.

The remote run uses the same approved-plan flow as step 5b, with
`delete --remote <remote> --base <remote base>` (for example `--remote origin
--base origin/main`) and the same `--plan`, `--expected-plan-sha256`,
`--execution-log`, `--backup-dir` and `--cold-storage-root` arguments, and
without the live-session guard (a remote ref is not a local session); the
log is a run of its own, as in step 5b. The items are `git-push-delete`, with `path` set to
`refs/remotes/<remote>/<name>` and `approved_identity` set to the OID of the
remote-tracking ref after the fetch. Each push gets its `attempt` and `result`
lines in the execution log (`failed` once the push was issued, `refused` when a
precondition such as an open PR stops it first), and the first item that is not
`ok` halts the batch. An owner order (rule 5, step 5b) works the same way for a
remote branch; on a remote without a PR lookup, such as Bitbucket, the item
needs the `no-pr-lookup` token too. A remote name that starts with `-` or contains anything
but letters, digits, `.`, `_` and `-` is refused before any git call, and a
remote branch name that differs only in letter case from the ref the remote
lists, or from a protected name (`Release/2026` against `release/*`), is
refused.

## Step 9: orphan worktrees

An orphan is a folder under `.claude/worktrees/*` (or a path in
`config.worktree_roots`) that is absent from `git worktree list` and has no
valid `.git`: no `.git`, or a `.git` file whose `gitdir` target does not exist.
Folders starting with a dot are skipped, and a linked worktree is never
touched. List them with `scripts/git_predicates.py orphans --repo <repo>`; the
output has size, `node_modules` size, the count of files outside
`node_modules`, and the secret-shaped names, counted but never opened.

The secret-shaped names are the `secret_names` of `scripts/denycore.json`, the
same list the deletion deny core uses. The command loads it every time it runs,
keeps no second copy of the JSON list, matches without regard to case (a
pattern with a path separator is matched against the relative path), and adds
an embedded floor on top of it (the minimum union with the deny core floor,
plus `id_ecdsa*`, `id_dsa*`, `*.ppk`, `.pgpass`, `.my.cnf`, `*.p8`, `*.jks`,
`*.keystore`, `.vault-token`, `secrets.json`, `*.tfvars`, `wallet.dat`,
`service-account*.json` and `*.ovpn`), so a JSON that lacks a shape cannot let
that shape into an archive. When the file is missing or has no valid list the
floor alone is used and the record says so (`secret_patterns_source` is
`embedded-floor`). A match on a folder such as `.ssh` excludes the
whole subtree and is listed with a trailing slash.

For each orphan the user selected: run `Get-PathLocker` on it, archive
everything that is not `node_modules` and not secret-shaped with
`scripts/git_predicates.py archive --repo <repo> --name <folder> --cold-storage-root <config.cold_storage_root> --dest <folder under config.cold_storage_root>`
(hidden files, listing and sha256 verified; the cold storage gate above runs
first, also without `--apply`), then the R rule, then remove it
as a directory with `Invoke-SafeDelete` through an approved `delete` plan item
(`-Path <folder> -Plan <plan> -ItemId <id> -ExecutionLog <log> -Lot <lot>`;
never `-Exempt`, because no catalog entry names a worktree folder). Never use git to remove, register,
repair or force the folder. The command exits with a non-zero status when the
archive was refused or, after `--apply`, when its verification failed.

Secret-shaped files are never copied: they are counted and reported
(`excluded_secret_shaped` and `excluded_secret_count`), and the archive is
verified to contain none of them. They must not disappear with the
folder. When `secret_shaped` is empty, remove the whole folder. When it is not,
remove every other item one by one with `Invoke-SafeDelete` through plan items, leave the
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
through `Invoke-SafeDelete` as an approved plan item after the R rule. `-Exempt`
applies only when a verified catalog entry names that exact folder (the
`build-*` entries under the repositories root) and `match_entries` returned the
path as `candidate`; `dist`, `build` and `cdk.out` have no entry, so they are
always plan items.

## Live-session guards

`scripts/git_predicates.py guard --repo <repo>` blocks when a process has its
working directory (or, on Windows, its command line) inside the repository or
any of its worktrees, when files that signal activity (index, `HEAD`, local
branch refs, locks) were written within `--window-seconds` (default 900; pass
`config.live_session_guard.window_seconds` when the config sets it), or
when the process list cannot be read, because a failed check counts as doubt.
On Windows the process list carries command lines but not working
directories, so the scan is always partial there and the guard needs the
user's confirmation. The agent running the skill passes its own PID with
`--ignore-pid`. Once the user confirms that every other session on the
repository is closed, pass `--confirmed-closed <repo>` (the same repository as
`--repo`) together with `--confirmed-by <name>`; the recent-write check still
applies. The flag takes exactly one path and it must resolve to the `--repo`
of that command: a comma-separated list of repositories never matches, so run
one `delete` per repository with its own confirmation. Because the Windows
scan is always partial, every local branch batch on Windows needs it. The confirmation is recorded in the verdict and, for a deletion, in the
manifest (who confirmed, when, which repository and what the process scan
returned).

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
