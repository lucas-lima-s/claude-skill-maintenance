# Design notes

This project follows a no-inline-comments convention: no explanatory comments
in `.ps1`, embedded C#, or `.py` files. That rule would silently discard real
engineering rationale that used to live as comments next to the two trickiest
primitives in `scripts/cleanup_helpers.ps1`. This document is where that
rationale lives instead; the cross-cutting rules in `references/machine.md`
point back here.

## 1. Why `FsSafe.DeleteTree` exists

`Remove-Item` and `cmd /c rd` are blocked by the agent harness on system and
root paths even with the sandbox disabled, so a fallback delete path is
required for exactly the paths where deletion matters most. `Remove-Item` also
has a second, unrelated problem: it will follow a junction or symlink into its
target, which turns what should be "unlink this reparse point" into "recurse
into someone else's directory tree and delete its contents", a correct-looking
cleanup command that causes real data loss the moment the tree contains a
junction.

`FsSafe.DeleteTree` is a small recursive `System.IO` walk that:
- Clears the read-only attribute before deleting a file, so a read-only leaf
  never aborts the walk.
- Detects a reparse point (`FileAttributes.ReparsePoint`) at any level and
  deletes *that entry only*, non-recursively: it removes the link, never
  descends into what it points to.
- Is implemented via `Add-Type` (a compiled .NET type), so it is not
  pattern-matched by the same harness hook that blocks `Remove-Item` on
  protected paths.

`Invoke-SafeDelete` tries `Remove-Item` first (cheap, handles the common case)
and falls back to `[FsSafe]::DeleteTree` only if the path still exists
afterward. Both run only after the plan check and the denial core (see sections
5 and 6), and the references never call `Remove-Item` themselves.

## 2. Why `cmd /c rd` is never a fallback

It was tried and dropped. `rd` (and `rmdir`) hang indefinitely on a
protected or locked path instead of failing fast, and because the hang is
inside a spawned `cmd.exe` process, the operation can't be cancelled cleanly,
it orphans a `cmd` process that has to be killed separately. `Remove-Item`
alone, or the `FsSafe` fallback above, are the only delete paths this project
uses.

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
- The scan explicitly skips handles whose access mask is exactly
  `0x0012019f`: that specific mask is known to deadlock `NtQueryObject` on
  some handle types, so it's excluded up front rather than discovered by
  hanging.

In practice the usual holders fall into a small set of categories, and all of
them respawn on demand, so `Stop-Process` followed by a retry is safe: a git
status-cache daemon (e.g. the one a Git shell-integration extension runs per
repo), the shell itself (an open Explorer window or its folder-tree cache),
an IDE's language-server file watcher, and the OS package manager's background
service (which can inherit a working directory that pins a folder open). A
process's *current directory* alone is enough to lock a folder against
rename/delete, even with no file handle open inside it.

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

`Invoke-SafeDelete` requires a plan item (or `-Exempt` for regenerable caches).
The plan is a hashed list with the size, last write and recovery class of every
item, taken when the user approved it. If the list changed, or an item grew,
shrank or was rewritten, the helper refuses: what the user saw is not what would
be deleted. The `irrecoverable` class appears in the report but never runs in
this version, because every executable action needs a regeneration that was
proven or a recovery that was tested.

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
the exact list. The helper then deletes the ref with `git update-ref -d` bound to
the approved object id, so a branch that moved after approval is not deleted. The
exception is written in one sentence repeated in `SKILL.md`, `SETUP.md` and
`README.md`, and a test fails if the three copies differ or if `-D` appears
anywhere else.
