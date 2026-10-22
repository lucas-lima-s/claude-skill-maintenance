# Native machine scopes (Phases 4 to 11)

Read `SKILL.md` first. These scopes operate outside the agent folders. They
never invoke CCleaner or any third-party cleaner; every category is plain
PowerShell. Dot-source `scripts/cleanup_helpers.ps1` for the safe primitives
(`Invoke-SafeDelete`, `Measure-Recovery`, `Remove-EmptyFolders`,
`Get-CloudOnlyState`, `Test-ProtectedPath`, `Get-PathLocker`, plus the denial
core, the plan, the measurement and the quarantine functions it loads), then
call `Import-MaintenanceConfig`. When it returns `$null` (no
`config/maintenance.json`), every scope in this file reports
`<scope>: not configured, see SETUP.md` and stops. The `docker` and `optimize`
scopes have their own files, `references/docker.md` and
`references/optimize.md`.

## Cross-cutting rules

- **Elevation:** `system` and parts of `games` need an elevated shell, and
  `registry` runs elevated only when the session already is; otherwise it is
  `not covered`. The skill never asks for elevation. Elevate only what is
  needed: listings, the plan and every step that works without privilege run in
  a normal session, and only the step that requires it runs elevated, in a
  batch of its own, after which the elevated session ends. Before any admin
  action, create a System Restore point (`Checkpoint-Computer`) and confirm
  BitLocker state (`Get-BitLockerVolume`).
- **Done means the real trigger ran.** A change to a startup entry, scheduled
  task, service or path is reported as applied only after the step the real
  trigger runs (the logon task, the service start) was executed and its result
  read; flipping a switch or running part of it by hand is "attempted, not
  verified". Task and service audits need an elevated session, because
  protected entries are invisible without it; when not elevated the audit is
  `not covered`, never "nothing found".
- **Verify every effect.** System side effects (removing `hiberfil.sys` via
  `powercfg`, moving the pagefile, toggling services, `bcdedit`) and on-disk
  deletes can be silently suppressed by an agent sandbox. Check the free-space
  delta or attribute change after each operation; never trust a silent
  success. See `SKILL.md`, "Agent portability", for how each agent runs these.
- **Deletion primitive:** `Invoke-SafeDelete`, the only way this skill deletes
  a path. The full call is
  `Invoke-SafeDelete -Path <path> -Plan <plan> -ItemId <id> -ExecutionLog <log> -Lot <lot>`
  (`-Path` is mandatory and must be the item's path), where the plan comes from
  `New-CleanupPlan`, schema 2: one item per path with size, last write,
  recovery class and the owner's `decision`, plus the hashes of the code, the
  config and the catalog. The helper refuses when the plan, a hash or an item
  changed, when any item of the plan is still `pending`, when the item is not
  `approved` or its `evidence_state` is not `ok`, and when a tree holds
  secret-shaped or protected descendants unless the owner accepted that exact set
  (`secrets-accepted:<hash>`, `devtree-accepted:<hash>`,
  `gitdirs-accepted:<hash>` from `Get-OwnerAcceptanceEvidence`; names only, not
  contents), and when the item root is a repository without a `backup` value
  (`repository-needs-backup`; making and checking that backup is the owner's
  job, the helper only records it). The `irrecoverable` class runs only as `delete`
  or `empty-dir-delete` with the `irrecoverable-accepted` token and
  `-IrrecoverableConfirmedBy`, the owner's confirmation asked right before it
  (`SETUP.md`, section 11). At the final stage add `-Stage5` and
  `-ExpectedPlanSha256 <plan_sha256>`, plus `-RequireFrozenList` and the current
  `-CurrentFrozenListSha256` when the plan carries a frozen list (`SETUP.md`,
  section 12, is the end-to-end guide). Without a plan item or `-Exempt` it
  answers `NO-PLAN` and deletes nothing. The plan signs integrity, never the
  owner's approval: `decision` is filled only from the owner's answers (see
  `SETUP.md`, section 11, for the schema). Unless `config.require_execution_log`
  is `false`, `-ExecutionLog <log> -Lot <lot>` is required
  (`references/execution-log.md`) or the helper answers `log-required`.
  `-Exempt -CatalogId <id>` is the only path-based alternative to a plan item:
  it deletes exactly the folder that a verified `exempt` catalog entry names,
  never one of its children, and only for a path that `match_entries`
  (`scripts/catalog.py`) returned as `candidate`, because the helper checks the
  entry it is given and not the `neverTouch` entries around it; it also takes
  `-ExecutionLog` and `-Lot` (`references/catalog.md`, "What `-Exempt`
  requires"). A path that a program owns, or that a process holds open
  (`config.in_use_guard`), is refused as `program-owned`, `in-use` or
  `in-use-unknown`. Before every deletion it runs the denial core
  (`Test-DenyPath`): other
  accounts' profiles, the profile root, system roots, `Windows\Installer`,
  `Package Cache`, `WindowsApps`, secret shapes, a live reparse point in the
  path and names with a trailing dot or space are refused as `PROTECTED`; the
  config only adds protections. The state of the path comes from
  `Get-PathState`: `absent` is a skip, but `denied` or `unverifiable` answers
  `unknown` (doubt), never `absent`. A tree is removed without following any
  junction or symlink into its target (a link is removed as a link). Never use
  `cmd /c rd` (hangs, orphans `cmd`). If it reports `LEFT`, a handle holds the
  path. Rationale: `docs/design-notes.md`.
- **Moving instead of deleting:** `Move-ToQuarantine -Path <path>
  -QuarantineRoot <root> -PlanItem <item> -Plan <plan> -ExecutionLog <log>
  -Lot <lot>` takes an approved `move` plan item of recovery `quarantine`, with
  the same hash, frozen-list, token and execution-log checks as the delete
  helper (it computes the provenance hashes itself). Before copying it applies
  the same denial core (`.git`, `node_modules`, protected paths and the rest),
  the program-owner check and the handle guard (`in-use`). The item's
  `destination` must equal `-QuarantineRoot` exactly: an existing folder on
  another volume (the same volume is refused), never under a cloud-sync root.
  It copies into `<root>\items\<plan prefix>_<id>\`, verifies against an
  inventory, writes a JSONL receipt in `<root>\receipts\` and only then removes
  the origin; cloud placeholders and secret-shaped files inside are refused.
  `Invoke-QuarantineBatch` runs every `move` item of a plan in order and stops
  at the first item that is not `ok`. `Restore-Quarantine -ReceiptPath <receipt>`
  copies the tree back from the receipt, then removes the quarantine copy; it
  writes nothing to the execution log. `Remove-Quarantine -ReceiptPath
  <receipt> -ValidationDone -Plan <plan> -ExpectedPlanSha256 <token>
  -ExecutionLog <log> -Lot <lot>` deletes a copy only when it was moved with
  `-RetentionClass operational -RetentionDays <n>` and the days elapsed (the
  default `one-time-work` is refused as `retention-class-never-expires`); it
  needs the same plan file whose hash the receipt recorded and the item still
  `approved`, so keep that file.
- **Closed action list (every scope):** the only destructive actions are the
  delete helper for a path (`delete`) and for a folder that is already empty,
  only through an item of its own (`empty-dir-delete`); `Move-ToQuarantine`
  (`move`), with `Remove-Quarantine` for an expired `operational` copy through
  the same plan; the local `git update-ref -d` bound to the approved OID
  (`git-update-ref-delete`) and the lease-pinned `git push <remote> --delete`
  (`git-push-delete`), only through `git_predicates.py delete` after the
  predicate and a verified bundle (the manual `-D` exception stays as written
  in `references/projects.md`, step 5b); a typed `git branch -d`
  (`git-branch-delete`) is a manual action of the user that no helper runs;
  `docker rmi <id>` (`docker-rmi`), `docker volume rm <id>`
  (`docker-volume-rm`), the age-filtered `docker builder prune`
  (`docker-builder-prune`), the registry removal of Phase 11
  (`registry-delete`) and one scheduled task whose executable is gone
  (`task-delete`), each only through its `Invoke-Planned*` executor in
  `scripts/executors.ps1`, which is dot-sourced on its own
  (`. "<skill-dir>/scripts/executors.ps1"`; `cleanup_helpers.ps1` does not load
  it). Anything else that deletes, rewrites permissions or ownership, wipes
  free space, prunes collectively or stops a virtualization service is outside
  the list and is never run, however a reference or a tool suggests it;
  `SKILL.md` names the excluded commands.
- **Locked paths** ("Access denied" on rename, move or delete): almost always
  an open handle, not permissions. `Get-PathLocker <path>` lists the holders
  (the same scan is the delete helper's handle guard, which can miss writers
  that use certain access masks; the operating system still refuses to delete
  a file that is open without delete sharing). Report the holder (a git
  status-cache daemon, an open Explorer window, an IDE file watcher and the OS
  package-manager service are the usual ones) and ask the user to close it
  themselves. Never end a process, never take the path over and never retry
  with a bypass: the item stays in the report as locked.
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
`config.scratch_max_age_days` (default 30), keeping anything recent and any
active working dir; skip when `config.scratch_root` is unset. SRU and usage
reports: report-only. Every deletion list goes through the R rule.

Admin tiering (elevated, restore point first) is skipped when
`config.spillover_drive` is `null`. These are system configuration changes,
not deletions, and they sit outside the closed list of destructive actions:
each one is confirmed on its own, never batched, and when the session is not
elevated the skill hands the user the exact command to run in an elevated
terminal instead of running it. The changes: `powercfg -h off`, then verify
`hiberfil.sys` is gone; relocate the pagefile to `config.spillover_drive`
(`AutomaticManagedPagefile=$false`, `PagingFiles` = `<drive>:\pagefile.sys 0 0`);
ensure crash dump is small/minidump (`CrashDumpEnabled=3`). The pagefile move
frees space only after reboot.

**Orphan user profiles (`C:\Users`), report-only:** stale `defaultuser*`
folders and incrementing `TEMP.Font Driver Host.NNN` / `UMFD-0.*` folders.
Cross-check each against `HKLM\...\ProfileList` (`ProfileImagePath`) and report
the folder, its size and whether a profile key points at it. Nothing is removed:
the denial core refuses another account's profile folder (`other-profile`) and
the registry executor always refuses `ProfileList`, so a stale profile is a
manual action of the user (through the operating system's own profile
management). Never touch `All Users`, `Default User`, `Default`, `Public`,
profiles loaded under `HKEY_USERS`, or disabled but live system accounts with
scheduled tasks bound to their SID.

## Phase 5: `dev-caches`

Regenerable dev caches (exempt from the R rule only when the owning tool is not
running and the catalog has a verified `exempt` entry for the folder, see
`references/catalog.md`; otherwise a plan item): pip, npm `_cacache`/`_npx`, yarn/pnpm store, NuGet, Gradle, Maven,
Cargo, Go module cache, Cypress, Playwright (`ms-playwright`), `.sonarlint`,
`.cache` subdirs. Also in this phase, each only when its owner is not running
and its path is not one a package manager reports as its own store:

- `.turbo` build caches inside repositories (older than a week, repository not
  active);
- `.sonarlint` analyzer caches and downloaded analyzers;
- `puccinialin` and other cache folders that tools create next to their
  installers;
- the Cypress binary cache (`Cypress`);
- the `pre-commit` environment cache (repositories re-create their hook
  environments on the next run);
- the graphics shader cache `NVIDIA\DXCache` and similar per-vendor `DXCache`
  folders under `LocalLow` or `Local` (regenerated by the driver);
- `CachedExtensionVSIXs` of VS Code style editors (downloaded packages of
  extensions that are already installed);
- old IDE versions: JetBrains keeps the current IDE version and lists every
  stale version directory under its caches, config and log roots (R rule);
  an older release of any other IDE is listed the same way.

Tool runtime folders that are not proven to be caches (an agent runtime, a
virtual-environment folder owned by a tool such as a dependency manager) are
`review`, never exempt. Docker is not handled in this phase: it belongs to the
`docker` scope, which removes by identifier and never with a collective prune.

Relocation is a manual action of the user: no helper moves a cache, sets an
environment variable or creates a junction. The skill reports the cache sizes
and prints the exact steps for a configured target: with
`config.spillover_drive`, user-scope `NUGET_PACKAGES`, `GRADLE_USER_HOME`,
`CYPRESS_CACHE_FOLDER`, `PLAYWRIGHT_BROWSERS_PATH` there; with
`config.cold_storage_root`, `PIP_CACHE_DIR` there. For per-version caches a
directory junction of the cache root is simpler than app-specific config keys.
The user runs those steps; the skill never runs them. The Docker data disk is
not relocated at all (see `references/docker.md`, step 5).

## Phase 6: `appdata`

Read `references/discovery.md` first: it defines the evidence required, the
rejection rule and the verdicts. Candidates are direct children of the current
user's `$LOCALAPPDATA`, `$APPDATA`, `LocalLow` and of ProgramData whose owner is
neither installed nor running. The decision is made by the pure function
`classify_residue` in `scripts/owner.py`; this phase only collects its facts.

**Cross-check algorithm.** For every folder, collect each source below as its
own collector and record its status (`ok`, `failed`, `partial`, `denied`). A
collector that did not finish cleanly makes the folder `unknown`, never a
candidate.

1. **Uninstall entries** (machine, user and 32-bit views): match the folder by
   exact name, by name prefix, and by the paths inside `DisplayIcon`,
   `UninstallString`, `ModifyPath` and `InstallLocation`. A prefix match alone
   only downgrades to `review`.
2. **Program Files** (both views) and per-user `Programs`: a folder of the same
   vendor or product name is an owner.
3. **Store packages** by package family. Enumerating other accounts' packages
   needs admin; without it the answer is `unchecked`, which yields `review`.
4. **Services**, including auto-start services and kernel drivers: the image
   path or the service name points into the folder.
5. **Scheduled tasks and shortcuts** (Start Menu, Desktop, Startup): they
   protect the folder only while their target exists; a task or shortcut whose
   target is gone is a signal of residue, not an owner.
6. **Running processes**: image path or working directory inside the folder.
   Whatever an explorer reported as "in use" is re-checked here; without a
   process, service, package or Uninstall entry as proof, it counts for
   nothing.
7. **Tool paths**: ask each tool for its own paths (npm prefix and cache, pnpm
   store, pip cache, NuGet locals, Gradle user home). These are never residue.
8. **References**: user and machine environment variables, `PATH`, registry
   values and the configuration of tools and IDEs, read as data.
9. **Links**: live junction or symlink (never deleted), broken link (only the
   link is removed), hardlink (left in place and reported).
10. **Shared roots**: ProgramData and Program Files are shared with other
    accounts; without proof that no other account depends on the folder it stays
    `unknown`. Another account's profile is never touched.

Feed the facts to `classify_residue` (`"$SKILLS_PYTHON" "<skill-dir>/scripts/owner.py"`
takes the facts as JSON on stdin or from a file). Only `candidate` goes to the deletion list;
`review` and `unknown` go to the user as questions, per `discovery.md`. A folder
whose owner is installed but idle for `config.stale_owner_days` goes to the
"installed owner, idle" band: informational, never a candidate.

**System folders ignored** (never classified as residue; also passed as
`public_windows_folder_list`): under AppData, `Microsoft`, `Packages`, `Temp`,
`Programs`, `Comms`, `ConnectedDevicesPlatform`, `D3DSCache`, `Publishers`,
`PlaceholderTileLogoFolder` and `VirtualStore`; under ProgramData, `Microsoft`,
`Package Cache`, `Packages`, `regid.*`, `SoftwareDistribution`, `USOShared`,
`USOPrivate` and `ssh`. Windows Installer storage and `WindowsApps` are never
touched.

**Orphaned updater folders:** `*-updater`, `*Updater` and similar folders whose
application has no owner under the algorithm above are candidates like any other
folder. When the application is installed, only the oldest superseded installers
inside the updater folder are listed, keeping the newest one.

The caches of installed apps (Chromium and Electron families, updater
leftovers, extension downloads) belong to the `app-residue` scope below, not to
this one. Before listing any app or
game data folder, scan it for save data (`Saves`, `SaveGames`, `*.sav`,
profile DBs); a save with an unknown owner goes to the cold save archive, never
deletion. A path with the shape of a secret (`.ssh`, `.aws`, `Login Data`,
`Cookies`, `.env`, `*.pem`, `*.key`) is counted and never opened, copied or
planned. R rule for the candidate list.

## Phase 6b: `app-residue`

Regenerable leftovers of applications that are installed. It is driven by the
catalog (`references/catalog.md`: `config/catalog.json` plus the gitignored
`config/catalog.local.json`), never by guesses, and it only nominates entries
with status `verified`; a `draft` or stale entry is reported, not a candidate.

- Chromium and Electron families: only `Cache`, `Code Cache`, `GPUCache`,
  `Service Worker\CacheStorage`, crash folders and logs, each with its age
  guard. The profile folder itself, local storage, IndexedDB, sessions and
  cookies are never touched, and a communication client's local message store
  is never a candidate.
- `*-updater` folders: when the application is installed, only superseded
  installers inside them, keeping the newest one.
- Extension downloads of editors (`CachedExtensionVSIXs`) whose extension is
  already installed.

A match becomes a candidate only when every file in it is older than the entry's
`minAgeDays`, the owning program is not running (`ownerCheck`), nothing was
unreadable and no link sits inside. Candidates go to the plan and the R rule
(entries marked `exempt` appear in the summary and use `-Exempt -CatalogId <id>`;
the catalog id is also recorded as `catalog_id` in the plan item). A candidate
whose evidence is `unknown` is a question for the user, per `discovery.md`.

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
of FullName, Length, Attributes) so nothing hydrates. The CSV is written into
the report or work folder, never inside a target or a cloud-sync root.
Candidate duplicates are same relative name and size; confirm byte identity with
`"$SKILLS_PYTHON" "<skill-dir>/scripts/dedup_sha256.py"` and only when both
copies are local (`Offline` absent). Delete redundant copies locally with
`Invoke-SafeDelete` through plan items while the client runs, so they go to the
cloud Recycle Bin, in batches under the R rule, verifying sync after each.
Dehydration (`attrib +U -P`) of cold, already-uploaded files is a manual action
of the user: the skill reports the candidates and their sizes and never runs it.

## Phase 9: `cold-storage`

If `config.cold_storage_root` is unavailable, abort with a clear message;
never fall back to another drive. Cold data moves to the cold tier only as
`move` plan items executed by `Move-ToQuarantine` (or `Invoke-QuarantineBatch`),
with a quarantine root under `config.cold_storage_root` on another volume and
outside every cloud-sync root. The inventory and the JSONL receipt are the
manifest of what moved, and `Restore-Quarantine` is the way back. R rule per
batch. Dehydrating moved data and compressing text, code, datasets or cold
saves are manual actions of the user (never video, images or archives; measure
compressibility first): the skill reports the candidates and their sizes and
runs neither.

## Phase 10: `empty-folders`

`Remove-EmptyFolders` over the requested roots (ask for the roots; there is no
default) only lists candidates, deepest first, each with the action
`empty-dir-delete`; it deletes nothing. It skips reparse points, redirected
Known Folders, app install roots, active game dirs and protected paths. The list
follows the R rule: build a plan with one `empty-dir-delete` item per folder,
show it, and remove a folder only through its approved item with
`Invoke-SafeDelete -Path <folder> -Plan <plan> -ItemId <id> -ExecutionLog <log> -Lot <lot>`.
The item is refused when the folder is no longer empty at execution time.

## Phase 11: `registry`

Detection is report-only. The skill also removes a key, but only as a
`registry-delete` plan item under the R rule, one key at a time, executed by
`Invoke-PlannedRegistryDelete` (`scripts/executors.ps1`, dot-sourced on its
own), never by a typed command:

1. Detect Uninstall entries whose quote-stripped `InstallLocation` is missing,
   Run/RunOnce values pointing to a missing exe, broken App Paths, and orphan
   `Software\<vendor>` keys left by an app removed earlier in the same run.
   Report each finding with its key and value data. Orphan BCD entries are
   report-only: there is no plan action for them and the user handles them.
2. Back up first: `reg export` the exact key to a file outside the target, read
   it back as text and compute its hash with
   `Get-RegistryExportSha256 -Text ([IO.File]::ReadAllText(<export file>))`.
   Confirm the export exists and is not empty.
3. Ask for approval of that single key. The approval is one `registry-delete`
   item whose `path` is the key (hive first, for example
   `HKCU\Software\<vendor>`), whose `approved_identity` is
   `<key>|<export hash>` and whose `decision` is the owner's answer for that one
   key. Build one plan per lot after the answers, and pass the plan's
   `plan_sha256` as `-ExpectedPlanSha256` (`SETUP.md`, section 12).
4. `Invoke-PlannedRegistryDelete -Plan <plan> -ItemId <id> -ExecutionLog <log>
   -ExpectedPlanSha256 <token>` refuses a plan with a pending item or a changed
   hash, then runs its own `reg export` of the key into the run's log folder and
   compares the hash with the approved one (a key that changed since the
   approval is refused). Only then it runs `reg delete <key> /f` for exactly
   that key, never a parent, never a wildcard and never a batch, and a
   `reg query` verifies that the key is gone. The result has `Status`
   (`removed`, `refused`, `failed` or `unknown`) and `Reason`, and the log gets
   an `attempt` and a `result` line with the action name `registry-remove`.
5. The saved export is how the key is restored (`reg import`); note its path in
   the report.

The executor allows only one level directly under `HKCU\Software\<vendor>` and
under `HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall` unless
`config.registry_delete_allow` replaces that list (`SETUP.md`). It always
refuses hives other than `HKCU` and `HKLM`, keys shallower than three segments,
`HKLM\SYSTEM`, services and drivers, `ProfileList`, runtime registrations and
the machine-wide Windows policy, `Run` and installer locations.

Scheduled tasks whose executable no longer exists are removed the same way: a
`task-delete` item whose `path` is `\<folder>\<task name>` and whose
`approved_identity` is `Get-TaskXmlSha256 -Text <Export-ScheduledTask output>`,
executed by `Invoke-PlannedTaskDelete`. The executor refuses a task under
`\Microsoft\`, a task with any action whose executable still exists or cannot
be resolved, and a task whose XML changed since the approval; it saves the XML
into the run's log folder before it unregisters the task (log action
`task-remove`).

Never touch system, driver or runtime keys, and never anything under
`HKLM\SYSTEM`, the Windows or driver stores, or a runtime's registration. Never
ask for elevation and never take ownership of a key or change its permissions to
get past an access error: an access-denied key is reported and left alone, and a
step that needs administrator rights is `not covered` unless the session is
already elevated.
