# Native machine scopes (Phases 4 to 11)

Read `SKILL.md` first. These scopes operate outside the agent folders. They
never invoke CCleaner or any third-party cleaner; every category is plain
PowerShell. Dot-source `scripts/cleanup_helpers.ps1` for the safe primitives
(`Invoke-SafeDelete`, `Measure-Recovery`, `Remove-EmptyFolders`,
`Get-CloudOnlyState`, `Test-ProtectedPath`, `Get-PathLocker`), then call
`Import-MaintenanceConfig`. When it returns `$null` (no
`config/maintenance.json`), every scope in this file reports
`<scope>: not configured, see SETUP.md` and stops.

## Cross-cutting rules

- **Elevation:** `system`, `registry` and parts of `games` need an elevated
  shell. Before any admin action, create a System Restore point
  (`Checkpoint-Computer`) and confirm BitLocker state (`Get-BitLockerVolume`).
- **Verify every effect.** System side effects (removing `hiberfil.sys` via
  `powercfg`, moving the pagefile, toggling services, `bcdedit`) and on-disk
  deletes can be silently suppressed by an agent sandbox. Check the free-space
  delta or attribute change after each operation; never trust a silent
  success. See `SKILL.md`, "Agent portability", for how each agent runs these.
- **Deletion primitive:** `Invoke-SafeDelete`. It runs `Remove-Item`, then
  falls back to `[FsSafe]::DeleteTree`, which never follows a junction or
  symlink into its target. Never use `cmd /c rd` (hangs, orphans `cmd`). If it
  reports `LEFT`, a handle holds the path. Rationale: `docs/design-notes.md`.
- **Locked paths** ("Access denied" on rename, move or delete): almost always
  an open handle, not permissions. Confirm by renaming a sibling temp dir.
  `Get-PathLocker <path>` lists the holders. Usual suspects, all respawning on
  demand so `Stop-Process` plus retry is safe: a git status-cache daemon, the
  shell (an open Explorer window), IDE language-server file watchers, and the
  OS package-manager service.
- **Measurement:** report recovery via free-space delta (`Measure-Recovery`),
  not a recursive pre-scan on the HDD tier.
- **"Installed" = physical file + appmanifest**, never the registry or Steam VDF.
- **Protected (always):** the technical baseline (`.git`, `node_modules`,
  `.venv`, `site-packages`, `*.dist-info`), reparse points and junctions,
  redirected Known Folders, application install roots, installed-game folders,
  plus `config.protected_paths` and `config.protected_patterns`.

## Phase 4: `system`

Root-junk sweep on the drives in `config.drives`, matching
`config.root_junk_names`. Driver and peripheral logs and temp only, never
driver binaries or stores. `config.scratch_root`: remove items older than
`config.scratch_max_age_days` (default 45), keeping anything recent and any
active working dir; skip when `config.scratch_root` is unset. SRU and usage
reports: report-only. Every deletion list goes through the R rule.

Admin tiering (elevated, restore point first) is skipped when
`config.spillover_drive` is `null`. Otherwise, each change confirmed
separately: `powercfg -h off`, then verify `hiberfil.sys` is gone; relocate
the pagefile to `config.spillover_drive` (`AutomaticManagedPagefile=$false`,
`PagingFiles` = `<drive>:\pagefile.sys 0 0`); ensure crash dump is
small/minidump (`CrashDumpEnabled=3`). The pagefile move frees space only
after reboot.

**Orphan user profiles (`C:\Users`):** stale `defaultuser*` folders and
incrementing `TEMP.Font Driver Host.NNN` / `UMFD-0.*` folders. Cross-check
each against `HKLM\...\ProfileList` (`ProfileImagePath`). A registered but
stale profile needs both its ProfileList key (by SID) and the folder removed:
`reg export` ProfileList first, R rule per profile. Never touch `All Users`,
`Default User`, `Default`, `Public`, profiles loaded under `HKEY_USERS`, or
disabled but live system accounts with scheduled tasks bound to their SID.

## Phase 5: `dev-caches`

Regenerable dev caches (exempt from the R rule when the owning tool is not
running): pip, npm `_cacache`/`_npx`, yarn/pnpm store, NuGet, Gradle, Maven,
Cargo, Go module cache, Cypress, Playwright (`ms-playwright`), `.sonarlint`,
`.cache` subdirs. JetBrains: keep the current IDE version, list stale version
dirs (R rule). `docker system prune` / `docker builder prune` need the R rule
and a running engine.

Relocation needs the R rule and a configured target: with
`config.spillover_drive`, set user-scope `NUGET_PACKAGES`, `GRADLE_USER_HOME`,
`CYPRESS_CACHE_FOLDER`, `PLAYWRIGHT_BROWSERS_PATH` there; with
`config.cold_storage_root`, set `PIP_CACHE_DIR` there. For per-version caches
prefer a directory junction of the cache root over app-specific config keys.
Docker Desktop's WSL2 data disk: move `...\Docker\wsl\disk` and junction it
back.

## Phase 6: `appdata`

Build one map of installed apps (Uninstall keys with a present
`InstallLocation` plus running processes). Candidates are `$LOCALAPPDATA` /
`$APPDATA` folders whose owner is neither installed nor running. Electron
caches (`Cache`, `Code Cache`, `GPUCache`) of installed apps are exempt,
except a communication client's local store. Before listing any app or game
data folder, scan it for save data (`Saves`, `SaveGames`, `*.sav`, profile
DBs); a save with an unknown owner goes to the cold save archive, never
deletion. R rule for the candidate list.

## Phase 7: `games`

Driven by `config.game_library_roots`; empty means `games: not configured`.
A folder under `steamapps\common` without a matching `appmanifest_*.acf` is
orphan. Phantom `libraryfolders.vdf` entries on missing drives are config-only
(clean via the client). Unregistered raw depots (`app_<id>\depot_<id>`) are
manual removals after checking `Documents\My Games\<game>` and `Saved Games`
for saves. Mod-manager residue only once the manager is uninstalled. R rule
per removal, confirmed against the installed-game inventory.

## Phase 8: `onedrive` (cloud-sync folders)

If the sync client is not running or signed in, or its folder is unavailable,
report and skip; never operate on placeholder files. Roots come from
`config.cloud_sync_roots`, defaulting to `$env:OneDrive` /
`$env:OneDriveConsumer` when present.

Analyze from a metadata snapshot CSV (`Get-ChildItem -Recurse | Export-Csv`
of FullName, Length, Attributes) so nothing hydrates. Candidate duplicates are
same relative name and size; confirm byte identity with
`"$SKILLS_PYTHON" "<skill-dir>/scripts/dedup_sha256.py"` and only when both
copies are local (`Offline` absent). Delete redundant copies with local
`Remove-Item` while the client runs, so they go to the cloud Recycle Bin, in
batches under the R rule, verifying sync after each. Dehydration
(`attrib +U -P`) on cold, already-uploaded files, R rule per batch.

## Phase 9: `cold-storage`

If `config.cold_storage_root` is unavailable, abort with a clear message;
never fall back to another drive. Move cold data to the cold tier and
dehydrate it if it lives in a cloud-sync folder. Compress only
text/code/datasets/cold saves, never video, images or archives; measure
compressibility first. Preserve structure and write a manifest of what moved.
R rule per batch.

## Phase 10: `empty-folders`

`Remove-EmptyFolders` over the requested roots (ask for the roots; there is no
default). It skips reparse points, redirected Known Folders, app install
roots, active game dirs and protected paths, deepest first. Exempt once the
user has named the roots.

## Phase 11: `registry`

Report-only by default. Back up first (`reg export` of Uninstall, Run,
RunOnce, App Paths; `bcdedit /export` for BCD). Detect Uninstall entries whose
quote-stripped `InstallLocation` is missing, Run/RunOnce pointing to a missing
exe, broken App Paths, orphan BCD entries (delete the osloader and its device
options entry together), and orphan `Software\<vendor>` keys left by an app
removed earlier in the same run. Present findings one by one with explicit
approval per key. Never touch system, driver or runtime keys.
