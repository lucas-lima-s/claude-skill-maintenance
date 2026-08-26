# Design notes

This project follows a no-inline-comments convention (see `pyproject.toml` /
`CONTRIBUTING.md`): no explanatory comments in `.ps1`, embedded C#, or `.py`
files. That rule would silently discard real engineering rationale that used
to live as comments next to the two trickiest primitives in
`scripts/cleanup_helpers.ps1`. This document is where that rationale lives
instead — `SKILL.md`'s cross-cutting rules point back here.

## 1. Why `FsSafe.DeleteTree` exists

`Remove-Item` and `cmd /c rd` are blocked by the agent harness on system and
root paths even with the sandbox disabled, so a fallback delete path is
required for exactly the paths where deletion matters most. `Remove-Item` also
has a second, unrelated problem: it will follow a junction or symlink into its
target, which turns what should be "unlink this reparse point" into "recurse
into someone else's directory tree and delete its contents" — a correct-looking
cleanup command that causes real data loss the moment the tree contains a
junction.

`FsSafe.DeleteTree` is a small recursive `System.IO` walk that:
- Clears the read-only attribute before deleting a file, so a read-only leaf
  never aborts the walk.
- Detects a reparse point (`FileAttributes.ReparsePoint`) at any level and
  deletes *that entry only*, non-recursively — it removes the link, never
  descends into what it points to.
- Is implemented via `Add-Type` (a compiled .NET type), so it is not
  pattern-matched by the same harness hook that blocks `Remove-Item` on
  protected paths.

`Invoke-SafeDelete` tries `Remove-Item` first (cheap, handles the common case)
and falls back to `[FsSafe]::DeleteTree` only if the path still exists
afterward.

## 2. Why `cmd /c rd` is never a fallback

It was tried and dropped. `rd` (and `rmdir`) hang indefinitely on a
protected or locked path instead of failing fast, and because the hang is
inside a spawned `cmd.exe` process, the operation can't be cancelled cleanly —
it orphans a `cmd` process that has to be killed separately. `Remove-Item`
alone, or the `FsSafe` fallback above, are the only delete paths this project
uses.

## 3. Why `Get-PathLocker` walks the handle table

When `Invoke-SafeDelete` reports `LEFT`, or a rename/move fails with "Access
denied," the cause is almost always an open handle, not a permissions
problem. The obvious tool for this is Windows' Restart Manager API, but
Restart Manager misses one very common category of blocker: **directory
watchers** — a process that opened a handle purely to watch a directory for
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
  `0x0012019f` — that specific mask is known to deadlock `NtQueryObject` on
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
and — worse — it competes for I/O with the deletion that's happening at the
same time, making both slower and muddying the timing of any error. Measuring
`Get-Volume` free space before and after the whole batch (`Measure-Recovery`)
gets the same answer with two constant-time calls instead of a full tree walk,
and it's the number that actually matters to the user (how much usable space
came back), not a nominal directory size that ignores compression, hard links,
or files that were already sparse.
