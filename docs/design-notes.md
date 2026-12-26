# Design notes

This project follows a no-inline-comments convention: no explanatory comments
in `.ps1`, embedded C#, or `.py` files. That rule would silently discard real
engineering rationale that used to live as comments next to the two trickiest
primitives in `scripts/cleanup_helpers.ps1`. This document is where that
rationale lives instead; the cross-cutting rules in `references/machine.md`
point back here.

## 1. Why `FsSafe.Delete` exists

`Remove-Item` has a problem that matters more than any permission error: it
will follow a junction or symlink into its target, which turns what should be
"unlink this reparse point" into "recurse into someone else's directory tree and
delete its contents", a correct-looking cleanup command that causes real data
loss the moment the tree contains a junction. A path check done before the
delete does not help either, because the tree can change between the check and
the delete.

`FsSafe.Delete` (a compiled .NET type added with `Add-Type`) deletes by handle
instead of by name:
- It opens every entry without following reparse points, reads the final path
  of the handle and compares it with the path that was approved. Any difference
  aborts the walk (`tree-changed`) and nothing further is touched.
- It marks a directory for deletion only after its children are gone, and checks
  the final path of the directory handle again right before, so a directory that
  was renamed or replaced during the walk is reported as `moved` instead of
  deleted.
- It deletes a reparse point as that entry only, never descending into what it
  points to, and refuses a directory that is not empty when it was asked for an
  empty-only delete.
- It ignores the read-only attribute through the delete disposition instead of
  clearing it first, so a read-only leaf never aborts the walk and no attribute
  of anything that survives is changed.

`Invoke-SafeDelete` removes a link as a link and every other tree with
`[FsSafe]::Delete`; it never calls `Remove-Item`, and the references never call
it either. It runs only after the plan check, the denial core, the program-owner
check and the handle guard (see sections 5, 6 and 11). The reason for a compiled
type is fail-fast, handle-based behavior with a small, testable surface, not a
way around any other tool's checks: a harness hook that blocks a destructive
command is a safeguard the skill respects, and a delete that it blocks is
reported, not retried through another route.

## 2. Why `cmd /c rd` is never a fallback

It was tried and dropped. `rd` (and `rmdir`) hang indefinitely on a
protected or locked path instead of failing fast, and because the hang is
inside a spawned `cmd.exe` process, the operation can't be cancelled cleanly,
it orphans a `cmd` process that has to be killed separately. The `FsSafe`
walk above is the only tree delete this project uses.

## 3. Why `Get-PathLocker` walks the handle table

When `Invoke-SafeDelete` reports `LEFT`, or a rename/move fails with "Access
denied," the cause is almost always an open handle, not a permissions
problem. The obvious tool for this is Windows' Restart Manager API, but
Restart Manager misses one very common category of blocker: **directory
watchers**: a process that opened a handle purely to watch a directory for
changes (`ReadDirectoryChangesW`), rather than to read or write a specific
file. Restart Manager's registration model is built around file handles a
process actually uses, so a bare watch handle doesn't show up there.

`Get-PathLocker` instead enumerates the raw system handle table directly:
`NtQuerySystemInformation` (undocumented but stable class `0x40`, the handle
list) to get every open handle in the system, then `NtQueryObject` per
candidate handle to resolve its path. Two things make this safe to run
unattended:
- The name query runs on a worker thread with a short timeout. Querying the
  name of a handle to a pipe or a device can block indefinitely inside
  `NtQueryObject` itself; without the timeout, one bad handle would hang the
  whole scan.
- The scan explicitly skips handles whose access mask is one of a few
  known values (`0x0012019f` and three close relatives): those masks are known
  to deadlock `NtQueryObject` on some handle types, so they are excluded up
  front rather than discovered by hanging. The price is that a writer opened
  with one of those masks is invisible (see section 11).

In practice the usual holders fall into a small set of categories: a git
status-cache daemon (for example the one a Git shell-integration extension runs
per repository), the shell itself (an open Explorer window or its folder-tree
cache), an IDE's language-server file watcher, and the OS package manager's
background service (which can inherit a working directory that pins a folder
open). A process's *current directory* alone is enough to lock a folder against
rename or delete, even with no file handle open inside it. The skill reports the
holder and asks the user to close it; it never ends a process on its own and
never retries with a bypass, because a process the user did not name may hold
unsaved work.

## 4. Why recovery is measured by free-space delta

The natural way to report "how much did this recover" is to size the target
directory before and after. On a spinning disk (the usual home for a cold
tier), a recursive `Get-ChildItem`-style size scan over a large tree is slow,
and, worse, it competes for I/O with the deletion that's happening at the
same time, making both slower and muddying the timing of any error. Measuring
`Get-Volume` free space before and after the whole batch (`Measure-Recovery`)
gets the same answer with two constant-time calls instead of a full tree walk,
and it's the number that actually matters to the user (how much usable space
came back), not a nominal directory size that ignores compression, hard links,
or files that were already sparse.

## 5. Why the denial core is in the code and the config only adds

A protection that lives only in a config file protects exactly as well as the
last person who edited that file. The paths that must never be touched (other
accounts' profiles, the profile root, system roots, the Windows installer store,
the package cache, `WindowsApps`) and the names that look like secrets are the
same on every machine, so they are fixed in `scripts/denycore.json` and the
helper code, and a config key can only add to them. Matching is on path
boundaries after normalization (slashes, case, `..`, 8.3 short names, device and
alternate-stream prefixes), because a plain prefix test makes `keep` also block
`keeper` and lets a `..` segment or a short name slip past. Names with a trailing
dot or space are refused outright: Windows resolves them to a different entry
than the one that was approved. A live reparse point anywhere on the path is a
denial, because a deletion that arrives through a junction lands in someone
else's tree.

## 6. Why deleting needs a plan, and why a failed read is doubt

`Invoke-SafeDelete` requires a plan item (or `-Exempt` with a verified catalog
entry for regenerable caches). The plan is a hashed list with the size, last
write and recovery class of every item, taken when the user approved it. If the
list changed, or an item grew, shrank or was rewritten, the helper refuses: what
the user saw is not what would be deleted. The plan also carries the hashes of the
code, the config and the catalog, so a plan built by one version of the rules is
not executed by another, and an optional hash of the frozen candidate list that
the final stage requires.

A valid hash proves integrity, not consent: anyone who can write the file can
build a plan whose hash is correct. Consent is the `decision` field of each item,
filled from the owner's answer, and execution refuses any item that is not
`approved` or whose evidence is not `ok`. Actions with no path to re-measure
(Docker, git refs, registry keys) carry an `approved_identity` instead (an object
id, an image id, a volume name, a cutoff time or a key path), checked by shape, so
the thing that was approved is the thing that runs. An action normally needs a
regeneration that was proven or a recovery that was tested, so the
`irrecoverable` class is never eligible by itself; it runs only under the owner
acceptance below.

### Owner acceptance bound to the tree

The descendant guards refuse a whole tree when anything inside it is
secret-shaped or protected. That is the right default, and it also blocks
deletions the owner did decide on: a dead project folder with a `.env`, a
checkout whose `node_modules` or `.venv` makes every descendant protected, a
folder whose loss cannot be undone. A bare "accept" flag would be a blank cheque:
a tree that gained a new key file after the owner looked would be accepted too,
which is why the old bare `secrets-accepted` token never lifted the execution
refusal and now lifts nothing.

The acceptance is therefore bound to what the owner saw. The skill walks the
tree (names only, never contents) and hashes the sorted relative paths of every
secret-shaped descendant, and separately of every descendant protected only by
the four dev-environment baseline patterns. The owner's token carries that hash;
the plan hash covers the token; the builder, `Test-PlanItemExecutable` and
`Invoke-SafeDelete` recompute the set from the live tree and refuse on any
difference. A changed count is caught first as `descendants-changed`, a
same-count rename as `secrets-set-changed` or `devtree-set-changed`.

The binding covers names, not contents. The tokens fix the relative paths of the
accepted descendants and the plan item fixes the total size and the newest
last-write time; a file rewritten in place with the same size and an older
timestamp passes. A token is also generic for a name set: two trees with the
same accepted names produce the same token. Both limits are deliberate (hashing
contents would mean reading secrets), which is why the tokens are produced only
by `Get-OwnerAcceptanceEvidence` for the folder the owner reviews.

Nested `.git` entries are a third bound class. A cache clone, a pre-commit or
plugin checkout, or an orphan worktree whose `.git` is a pointer file holds
history that may exist nowhere else, so it is never swept along by a secrets or
dev-tree token: it needs its own `gitdirs-accepted` token over the names of every
`.git` entry, of every directory with the git directory layout (`HEAD` plus
`objects` and `refs`, so bare repositories and `--separate-git-dir` targets are
caught whatever their name), and of everything that is protected only because it
lives under one. The layout check costs three existence probes per directory,
which is cheap next to the enumeration itself; a damaged git directory missing
one marker is not recognised. A `.git` junction or symbolic link stays a link.
When the item root is itself a repository, the plan item must also name a
`backup`; the skill records the text and refuses a meaningless one (not a
string, fewer than 3 visible characters, more than 200, or a word such as
`none`, `no`, `false` or `0`) as `repository-needs-backup`, but it never makes or
verifies that backup, which stays the owner's and the coordinator's job. Like
the other classes, this binds names only.

What it does not accept, by construction: deny-core paths, anything matched by
the owner's own `protected_paths` or `protected_patterns` (including a pattern
that repeats a baseline one such as `.git`, since the owner wrote it on
purpose), unrepresentable names, unreadable descendants and links (which keep
their own `links-unlinked` rule). Every descendant goes through these hard
checks first, also when it inherits the secret shape of a folder above it, so a
protected name under `.ssh` stays hard. Dev trees are soft because they are regenerable
from a lockfile; the classification uses the identity of the baseline matcher,
not its text, so it cannot be widened by configuration. The walk is bounded: it
stops at `snapshot_max_entries` (at most 1,000,000), at
`snapshot_budget_seconds` of wall-clock time, and when an accepted set passes
1,000,000 entries, and each of those makes the tree unverifiable rather than
partly measured. The set hash is computed incrementally over length-prefixed
names, so no joined string is built.

The last check and the delete are not atomic. To close most of that window the
delete scans the tree once more and then walks it with the accepted name sets:
a secret-shaped name, a `.git` entry, a hard-protected path, a dev-environment
path or a link that the check did not see stops the walk as `tree-changed` before anything is
removed, and the walk applies the same test to each entry it deletes, so a name
created during the delete stops it at that point.

`irrecoverable` items follow the same idea with a second gate in time. The
`irrecoverable-accepted` token records the decision in the signed plan; the
`-IrrecoverableConfirmedBy` text is the owner's confirmation right before that
item runs (a free caller string, cleaned of control and format characters,
3 to 120 characters, not checked against `decided_by`), and it is written to the
`attempt` line of the execution log before the delete, so a crash still leaves
the confirmation on record. A refusal never logs it. Only `delete` and
`empty-dir-delete` accept it; a move, a Docker, registry, task or git action keeps
refusing the class, because those executors have their own recovery story and no
reason to bypass it.

"Absent" and "access denied" are different outcomes. A collector that treats an
error as an empty result turns every permission problem into "nothing there",
and the next step happily proceeds. Every read therefore returns one of
`present`, `absent`, `denied` or `unknown`, and only `present` and `absent` are
acted on; the other two make the candidate `unknown`, which goes to the user as a
question.

## 7. Why quarantine copies, verifies and then deletes

Moving between volumes is a copy followed by a delete, and a crash between the
two is where data is lost. `Move-ToQuarantine` copies into a partial folder,
verifies an inventory with per-file hashes, renames it into place, writes a JSONL
receipt, re-checks that the origin did not change and only then removes the
origin file by file. A restart resumes from the receipt. The same volume is
refused, because a move there is a rename and needs none of this. Cloud
placeholders, hardlinks, links and secret-shaped files inside the tree are
refused instead of copied: reading a placeholder downloads it, and a secret must
never be opened.

## 8. Why measurement is allocated space and can be "contaminated"

The size of a file and the space it frees are different numbers: clusters round
up, hardlinks are counted once, and a cloud placeholder frees nothing locally.
The report therefore uses allocated size, shows cloud files as logical size with
zero recoverable, and compares the real free-space change with what was deleted.
Other processes also write to the disk, so when the two disagree by more than a
tolerance the unit is flagged `contaminated` instead of claiming the recovery.

## 9. Why `projects` mixes `-d` and `-D`, and how that is contained

Squash merges leave no ancestry, so `git branch -d` refuses a branch that is
fully merged in substance, and only `-D` (or deleting the ref directly) can
remove it. The `projects` scope was loosened to cover that case instead of
getting a separate scope, which means the safe flow (`-d`, after a merge) and the
flow that bypasses git's own check (`-D`) now sit in the same file. The
mitigation is a section of its own in `references/projects.md` with three locks:
the branch must be proven merged by one of the stated rules, a `git bundle` of
every ref must be created and verified before any deletion, and the user confirms
the exact list. The helper never types `-D`: it deletes the ref with
`git update-ref -d` bound to the approved object id, so a branch that moved after
approval is not deleted, and a remote branch goes with a push whose lease names
the same id. The forced command stays a manual action of the user. The exception
is written in one sentence repeated in `SKILL.md`, `SETUP.md` and `README.md`, and
a test fails if the three copies differ or if the typed forced command appears in
any other Markdown file. The classifier still prints a `delete_flag` field with
`-d` or `-D`; it only says which typed command would be equivalent and is never
an instruction (see section 14).

## 10. Why the execution log writes the attempt first

A log written after the action cannot tell "not started" from "started and
crashed": both leave no line. The helpers therefore append an `attempt` line,
flushed to disk, before they act, and a `result` line after. An attempt without a
result stops its lot until someone checks the real state of the path and settles
it with a `reconciled` line. If the attempt line cannot be written the item is
refused before anything is touched, which is why the log is required by default.

## 11. Why the handle guard is an early refusal, not a proof

Before deleting, the helper walks the system handle table (section 3) and refuses
a path that a process holds. Three limits are accepted on purpose. Handles with
the access masks that can hang a name query are skipped, so a writer that uses one
is invisible. A scan that runs out of its time budget or meets too many stuck
queries answers "unknown", which refuses the item instead of guessing. And network
paths are not inspected at all. The operating system is the backstop: it still
refuses to delete a file that another process holds open without delete sharing.
The guard exists to refuse early with a clear reason, not to certify that nothing
uses a path.

## 12. Why least privilege and an optional hook instead of a blanket allow

A skill that pre-authorizes `Bash` and `PowerShell` turns every prompt injection
in a file name or a log line into a command that runs without asking, so the
frontmatter lists only `Read`, `Write` and `AskUserQuestion`. The same reasoning
keeps the simulation in a normal session and confines elevation to the few steps
that need it, one batch at a time: an elevated session that stays open is the
widest blast radius the skill could have. A `PreToolUse` hook that rejects the
forbidden commands is documented but not shipped, because a hook only sees command
text and each machine's setup differs; it is a second line of defence behind the
helper's own checks. `Write` stays in the list because the agent must save the
report inputs and the plan files, but the code cannot tell a write to the work
folder from a write to `config/maintenance.json` or to a plan after its hash was
shown, so the limit is a rule in `SKILL.md` and `SETUP.md` (section 10), not a
mechanism.

## 13. Why `allow_unc` is code, not config

Network paths are refused by default because the handle guard, the junction
checks and the cloud-sync rules were designed for local volumes. The list of share
roots that are allowed lives in `scripts/denycore.json` next to the other denial
data, so it is hashed with the code into every plan and cannot be widened by a
config edit after a plan was approved.

## 14. Known limitations and residual risks

Each item below is a limit that the code does not close in this version, with
the reason and what keeps the risk bounded. None of them is hidden behind a
claim elsewhere in the documentation.

- **Approval has no signature.** `plan_sha256` proves that a plan was not edited,
  and `-ExpectedPlanSha256` makes the helper refuse any other plan, but the token
  is a plain string that the coordinator holds: there is no HMAC or key outside
  the agent's reach, so a session that can write the work folder could build a
  plan with `approved` items and hash it. Closing this needs a secret or a
  prompt that the agent cannot answer for the owner. What bounds it: the harness
  asks the user for each command, the owner confirms the hash that is shown, and
  every execution is logged.
- **The handle guard is blind to some writers.** Handles with the access masks
  that can hang a name query are skipped, network paths are not inspected, and a
  scan that runs out of budget refuses the item. The operating system still
  refuses to delete a file held open without delete sharing (sections 3 and 11).
- **Process detection without a working directory.** On Windows the process list
  carries command lines but not working directories, so the live-session guard of
  `git_predicates.py` is always partial there and the user must confirm, for each
  repository, that no other session is open (`--confirmed-closed`, recorded in
  the manifest). A wrong confirmation cannot be detected by the code.
- **Plan validation is memoized.** A validated plan is cached in the session by
  the digest of its file (or by a serialization of the object), up to eight
  entries, so reading the same bytes again does not rehash them. Any edit changes
  the key, and the provenance hashes are recomputed on every call; what remains
  is that the cache is process-wide state that only a new session clears, and
  that the key of an in-memory plan serializes to a depth of 10, which a plan
  does not reach.
- **The builder prune uses a relative duration.** The engine accepts only
  `until=<duration>`, so the executor derives it from the approved absolute
  cutoff plus a 60 second margin at run time. The set that is pruned can still
  differ from the set listed at approval time, because cache records change; the
  log keeps the sizes before and after.
- **`-Exempt` trusts the entry it is given.** The PowerShell helper reads only
  `config.catalog_path`, checks the one entry named by `-CatalogId` and does not
  see a `neverTouch` entry that overlaps the path or the local catalog; that
  rule is enforced by `match_entries` in `scripts/catalog.py`. The documented
  rule is to pass `-Exempt` only for a path that `match_entries` returned as
  `candidate`.
- **No collector ships.** The candidate, excluded and measurement files are
  written by the coordinator from the commands in the references. `report.py`
  downgrades invalid input to the safe value but cannot check that the files
  describe the machine. The `code` hash in its header covers the whole `scripts`
  folder and is not the plan's `code_sha256`.
- **The frozen list hash is the caller's.** No helper computes it, and
  `-CurrentFrozenListSha256` is compared only when it is passed. The final stage
  requires the plan to carry a hash but cannot know how the caller built it.
- **Resume rules are strict by design.** A `failed` or `unknown` result stops its
  plan and lot for good, `Resolve-ExecutionLogAttempt` closes only open
  attempts, and `ExecutionJournal` in `git_predicates.py` stops on a failure in
  any lot of its log. A retry needs a rebuilt plan, a new token and a new lot, and
  branch deletion needs a run log of its own.
- **`Restore-Quarantine` writes nothing to the execution log** and removes the
  quarantine copy after a verified restore; its receipt is the only record.
- **`git-branch-delete` has no executor.** The id exists so that a typed
  `git branch -d` can be recorded in a plan; no helper runs it. The classifier
  still prints `delete_flag` as `-d` or `-D` in its output, which only names the
  equivalent typed command; renaming the field needs a code change.
- **The owner acceptance trusts the owner's look at the lists.** The hash proves
  the tree did not change after the token was written, not that the owner read
  `SecretPaths` and `DevTreePaths`; the coordinator must show them. The hash
  depends on the platform's invariant upper-casing, so a plan built in one
  PowerShell edition and run in another may refuse a tree with unusual
  non-ASCII names (`*-set-changed`), never accept a different one. The binding
  covers names, size and newest last-write time, not contents.
- **Large trees and the handle guard.** `snapshot_max_entries` raises the
  snapshot walk up to 1,000,000 entries, and the in-use probe walks up to the
  larger of 200,000 entries and `snapshot_max_entries`; past that the item is
  refused as `in-use-unknown` while `in_use_guard` is on.
- **The delete walk checks names, not every change.** It stops on a new
  secret-shaped name, hard-protected path, dev-environment path or link, but a
  new ordinary file created during the delete is removed with the tree.
- **`git_predicates.py` keeps refusing `irrecoverable`.** The Python plan
  checker of the git actions still raises `irrecoverable-not-supported`, which
  matches the rule that only `delete` and `empty-dir-delete` accept the class.
- **`Remove-EmptyFolders` only lists.** Each folder needs its own
  `empty-dir-delete` item, and a plan holds at most 50000 items.
- **System tiering is not a plan action.** `powercfg`, the pagefile and the crash
  dump setting are system configuration changes confirmed one by one, outside the
  closed list of destructive actions, and handed to the user as a command when the
  session is not elevated.
- **Configured commands are a documentation rule.** `secrets_check_command` and
  `version_command` run only after the user confirms them, as one executable with
  an argument list; the code does not parse them.
- **The Docker volume probe starts a container.** It runs only in the `docker`
  scope, never in `report`, from an image that is already local, with no network
  and a read-only mount, and the container is removed with `--rm`.
- **`lastVerified` records a review pass.** Every tracked catalog entry carries the
  date of the review that produced this version, not a re-check on each
  machine; repeat the evidence on a real machine before trusting an entry.
- **The Ubuntu leg of the CI matrix has not been exercised in this review.** The
  Windows-only code (the handle walk, `FsSafe`, quarantine, the executors) is
  covered only where a Windows runner exists, and the PowerShell tests skip when
  `pwsh` is missing.
- **Dehydration, compression, junctions, relocation and Known Folder moves** are
  not actions of this skill. It lists candidates and prints the steps; the user
  runs them.

## 15. Why `update-tools` runs headless in concurrency lanes

Updating a developer workstation spans both OS-level Windows Installer packages
and independent user-space tools (git skill checkouts, standalone agent CLIs,
IDE extensions, npm and dotnet tools, and local virtual environments). Running
everything sequentially takes tens of minutes, while running everything
blindly in parallel collides on Windows Installer's global `_MSIExecute` mutex
(error `1618`), shared git checkouts behind multiple skill symlinks, and
`installed_plugins.json`.

`scripts/update_machine.py` therefore splits work into three coordinated lanes
inside a single stdlib-only `ThreadPoolExecutor` (minimum three threads) with
`CREATE_NO_WINDOW` and `DEVNULL` stdin on every subprocess:

- **Lane 1 serializes MSI-capable installers** (`winget`, `choco`, and any
  `local_targets` entry flagged `uses_msi: true`) with bounded retries on error
  `1618`, running concurrently with all non-MSI lanes.
- **Git checkouts are deduplicated by canonical top-level path** before
  dispatch and guarded by per-repo locks plus `.git/index.lock` checks, using
  `git pull --ff-only --no-autostash` so external edits never get clobbered.
- **Self-host protection walks the Win32 Toolhelp32 ancestor chain** in-process
  so an agent session never terminates or replaces its own host binary mid-run.
- **User-scope Winget delegation from an elevated session** is opt-in, refuses
  non-elevated callers, avoids dynamic PowerShell script files by invoking the
  static Python worker (`--winget-worker`) with regex-validated package IDs and
  sources inside a private `%LOCALAPPDATA%` directory, and always unregisters
  the temporary `RunLevel Limited` task in `finally`.
- **Exit code `2` distinguishes partial runs from clean (`0`) and fatal (`1`)
  runs**, ensuring blocked apps, elevation gaps, parse warnings, and failed
  post-hooks are never mistaken for full completion.
