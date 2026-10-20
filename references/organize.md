# Scope `organize`: tiering, dedup and real moves

Read `SKILL.md` and `references/machine.md` (cross-cutting rules) first.
`organize` performs real moves and deletions, with per-batch confirmation and
an undo manifest. It is never part of `all`.

1. **Plan:** build an origin to destination map for every move (path,
   category, tier, destination) from the configured rules. Hot or
   non-relocatable: keep. Warm: `config.spillover_drive`. Cold, large or
   archive: `config.cold_storage_root`, or a cloud-sync root plus dehydration.
2. **Dedup:** `"$SKILLS_PYTHON" "<skill-dir>/scripts/dedup_sha256.py"` over
   candidate sets; delete confirmed byte-identical extras (keep the canonical
   copy) with `Invoke-SafeDelete` through plan items, cloud-synced ones via the
   batched Recycle Bin flow.
3. **Saves:** never move or delete a game save without an approved map; an
   unknown owner goes to the cold save archive bucket, never deletion.
4. **Execute:** move in batches; after each, write the undo manifest
   (destination, origin, action) so any batch can be reversed; verify the
   free-space delta and cloud sync before the next batch.
5. **Confirm** the whole plan with the user before the first destructive batch,
   then each batch under the R rule.

## Cloud-sync rule

Never move across different cloud-sync roots (for example two accounts): the
client turns a cross-root move into copy plus delete, and file locks can leave
the source half-deleted with no local copy. Always copy (`robocopy /e`, never
`/move`), validate count and bytes at the destination, and only then delete
the source with `Invoke-SafeDelete` (recoverable from the cloud Recycle Bin for
its retention window).
`Move-Item` is an instant rename only within the same volume. For Known Folder
relocation use `SHSetKnownFolderPath` (GUID) after a `reg export` of
`User Shell Folders` and `Shell Folders`.

## Junction tiering

When a folder must stay reachable at its old path: `robocopy <src> <dst> /E
/COPY:DAT /DCOPY:DAT /SL` (`/SL` keeps symlinks as links), verify `Failed:0`
and a matching reparse-point count, `Move-Item` the source to `<name>.old`,
`mklink /J <original> <dst>`, smoke-test, and delete `.old` with
`Invoke-SafeDelete` after a confidence window (R rule). The rename fails until every handle on the source is freed
(see "Locked paths" in `references/machine.md`).
