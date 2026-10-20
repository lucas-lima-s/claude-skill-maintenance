# Scope `organize`: tiering, dedup and real moves

Read `SKILL.md` and `references/machine.md` (cross-cutting rules) first.
`organize` plans tiering and executes only what the closed action list allows:
deletions of confirmed duplicates and moves of approved items into a quarantine
root, each as an item of an approved plan with per-batch confirmation. Every
other relocation is a manual action of the user. It is never part of `all`.

1. **Plan:** build an origin to destination map for every move (path,
   category, tier, destination) from the configured rules. Hot or
   non-relocatable: keep. Warm: `config.spillover_drive`. Cold, large or
   archive: `config.cold_storage_root`. The map is a report for the user.
2. **Dedup:** `"$SKILLS_PYTHON" "<skill-dir>/scripts/dedup_sha256.py"` over
   candidate sets; delete confirmed byte-identical extras (keep the canonical
   copy) with `Invoke-SafeDelete` through plan items, cloud-synced ones via the
   batched Recycle Bin flow.
3. **Saves:** never move or delete a game save without an approved map; an
   unknown owner goes to the cold save archive bucket, never deletion.
4. **Execute:** every deletion is an `approved` item of the plan, and every move
   is an `approved` `move` item of recovery `quarantine` executed by
   `Move-ToQuarantine`, whose destination is the quarantine root on another
   volume and outside every cloud-sync root; both are recorded in the execution
   log. The receipts are the undo: `Restore-Quarantine` reverses a move. Run
   in batches; verify the free-space delta and cloud sync before the next batch.
5. **Confirm** the whole plan with the user before the first destructive batch,
   then each batch under the R rule.
6. **Manual actions of the user.** Copying a tree with `robocopy`, renaming a
   folder, creating a junction, relocating a Known Folder or copying between
   cloud-sync roots are never run by the skill. It writes the map and the exact
   steps, the user runs them, and the skill can then verify the result and list
   what is left to delete through a plan.

## Cloud-sync rule (guidance for the user's own copies)

Never move across different cloud-sync roots (for example two accounts): the
client turns a cross-root move into copy plus delete, and file locks can leave
the source half-deleted with no local copy. Copy instead of moving, validate
count and bytes at the destination, and only then delete the source through a
plan item with `Invoke-SafeDelete` (recoverable from the cloud Recycle Bin for
its retention window). A rename is an instant move only within the same
volume. For Known Folder relocation, export `User Shell Folders` and
`Shell Folders` first.

## Junction tiering (manual)

When a folder must stay reachable at its old path, the user copies it with a
tool that keeps symlinks as links, verifies there were no failures and that the
reparse-point count matches, renames the source to `<name>.old`, creates the
directory junction from the old path to the new one and smoke-tests it. The
skill then offers to delete `.old` through a plan item after a confidence window
(R rule). The rename fails until every handle on the source is freed (see
"Locked paths" in `references/machine.md`).
