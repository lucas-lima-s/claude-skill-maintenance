# claude-skill-maintenance

An agent skill (Claude Code, Codex, Gemini/agy, Cursor) for config-driven
Windows cleanup and storage tiering: scoped procedures across git
repositories, agent CLI folders, dev caches, application data, game
libraries, cloud-sync folders and the registry, with safe-delete primitives
and per-batch confirmation.

## Why

Disk cleanup advice on Windows is usually one of two things: a third-party
"cleaner" you cannot audit, or a pile of one-off commands copied from a forum
post. Neither scales to a machine an agent is trusted to operate on. This
skill is a third option: an auditable, scoped, confirm-per-batch procedure,
written once as a set of safe primitives and reused across every cleanup
category, that an agent executes on your behalf and that you can read start
to finish before you ever run it.

Nothing here calls a third-party cleaner. Every native operation is plain
PowerShell (or Python, for the one hashing utility) that you can read in full
in this repository.

## Scopes

`/maintenance <scope>` runs one scope. With no scope it runs nothing: it lists
the scopes and asks. `all` runs the scopes marked in `SKILL.md` (`claude`,
`agents`, `checks`, `dev-caches`, `appdata`, `app-residue`, `games`,
`cold-storage` and `empty-folders`) after one confirmation of that list; it is
destructive, and every batch still needs its own confirmation. `projects`,
`branches`, `worktrees`, `docker`, `system`, `onedrive`, `registry`,
`organize`, `update-tools`, `optimize` and `report` must be named explicitly.
`/maintenance report` is a dry run of every scope: it lists what each one would
do, with sizes and ages, and deletes and plans nothing.

Suggested cadence, by hand (there is no scheduler): `report` monthly and `all`
quarterly.

| Scope | Aliases | What it does |
|---|---|---|
| `claude` | `cc`, `workspace` | Cleanup under `~/.claude/` (workspaces, downloads, caches, reports); skill roots are report-only |
| `agents` | `other-agents`, `codex`, `cursor` | Regenerable caches of other agent CLIs (`~/.codex`, `~/.agents`, `~/.gemini`, `~/.cursor`) |
| `projects` | `projetos`, `repos`, `git` | Git sync and cleanup across configured repositories: skips linked worktrees, deletes only branches proven merged, after a verified bundle |
| `branches` | `branch` | Only the branch steps of `projects`: merged, squash-merged and remote branches |
| `worktrees` | `worktree` | Only the orphan-worktree step of `projects`: folders git no longer knows, archived before removal |
| `checks` | `consistency`, `health` | Consistency checks (repository inventory, secrets health and plaintext residue, skill freshness, Windows host health: tasks, startup, ai-memory, profile, drive letters) |
| `system` | `sys`, `windows` | Windows root-junk sweep + admin tiering (hiberfil/pagefile/minidump) |
| `dev-caches` | `dev`, `caches` | Relocatable dev tool caches + relocation env vars |
| `appdata` | `app` | Orphan AppData of uninstalled apps/games, decided by a cross-check of every owner source |
| `app-residue` | `residue`, `app-cache` | Catalog-driven caches, logs and old installers of installed apps (Chromium and Electron families, updaters) |
| `docker` | `containers` | Images, volumes and build cache by identifier from an approved plan, never a collective prune; outside `all` |
| `games` | `game`, `steam` | Orphan game depots, mod-manager residue, unregistered installs |
| `onedrive` | `od`, `cloud` | Intra-cloud-sync dedup (SHA-256, batched recycle); dehydration is listed for you to do |
| `cold-storage` | `cold`, `archive` | Moves cold data to another volume through quarantine items with a receipt; compression and dehydration are listed for you to do |
| `empty-folders` | `empty` | Lists empty dirs (reparse/Known-Folder/app-root safe); each one is removed through its own plan item |
| `registry` | `reg`, `bcd` | Orphan registry keys and scheduled tasks (export first, one item at a time, confirmed; never system, driver or runtime keys); BCD entries are report-only |
| `organize` | `organizar`, `tiering`, `dedup` | Dedup deletions and quarantine moves from an approved plan; junctions and relocation are listed for you to do |
| `update-tools` | `update`, `tools`, `atualizar` | `git pull --ff-only` on git-backed skills + configured tool version checks |
| `optimize` | `optimise`, `trim` | Trim an SSD or defragment a hard disk, only on volumes that changed in the round; opt-in, outside `all` |
| `report` | `dry-run`, `survey` | Dry run of every scope with an auditable line per candidate; deletes nothing |

`SKILL.md` holds the safety rules and the router; each scope's procedure
lives in `references/<scope>.md`.

## Safety model

- **Confirm per batch.** Every destructive operation (delete, move to another
  volume, branch deletion) shows what will be affected and its total size, and
  requires explicit confirmation before it runs. The only exemption is the
  delete of the exact folder a verified `exempt` catalog entry names
  (`SKILL.md`).
- **Git work is never discarded.** No `git clean`, no `git gc`, no reflog
  expiry, no worktree changes. A branch is deleted only when a predicate proves
  it merged or the owner's order is bound into the plan (rule 5), from an approved plan, after a verified `git bundle`, with the
  OID-pinned `git update-ref -d refs/heads/<name> <oid>` run by
  `git_predicates.py delete`; a remote branch goes with
  `git push <remote> --delete ... --force-with-lease=<ref>:<oid>`. A typed
  `git branch -d` stays a manual action of the user. There is one exception to
  the ban on forced deletion, in these exact words:

  git branch -D is allowed only in the squash-merge section of projects.md, after a verified git bundle, rules 1 to 3 and the R rule.

  The skill and its helper never type it; it stays a manual action of the user.

  The owner can also order a branch deleted without the merge proof (rule 5,
  `owner-order` in the plan item's `rule`, plus `no-pr-lookup` where no PR
  lookup exists). The order is part of the signed plan; it never overrides the
  never-list (including `config.protected_branches`, the remote's default
  branch and a branch under rebase or bisect), a moved OID, a shallow
  repository or the verified and restore-tested bundle. An open PR the lookup
  reports always refuses; with `no-pr-lookup` in force no lookup answered, so
  an open PR on that forge is not seen (`references/projects.md`, "Rule 5:
  owner order").

- **A fixed denial core.** The delete helper refuses other accounts' profiles,
  the profile root, system roots, `Windows\Installer`, `Package Cache`,
  `WindowsApps`, secret-shaped names and live links on the path. The config only
  adds protections; it cannot remove one.
- **A closed list of actions.** Only these are ever run, one plan action each:
  the helper's delete and move (and the removal of an expired quarantine copy),
  a delete of a folder that is already empty (only through its own
  `empty-dir-delete` item), the OID-pinned `git update-ref -d`, the lease-pinned
  `git push <remote> --delete`, `docker rmi <id>`, `docker volume rm <id>`, an
  age-filtered `docker builder prune`, single-key registry removal after its
  own export and one scheduled task whose executable is gone. A typed
  `git branch -d` is recorded by `git-branch-delete` but run by the user only.
  A test checks that the list, the plan code, the executors and `SKILL.md`
  agree.
- **The plan signs integrity, not approval.** Plans (schema 2) carry the hashes
  of the code, the config and the catalog, and each item has a `decision`
  (`approved`, `rejected`, `pending`) that is filled from the owner's answers,
  never from the agent's recommendation. The owner confirms the plan's hash and
  the helpers refuse a different one. Every batch is also written to an
  append-only execution log that is required by default.
- **Owner acceptance is bound to the tree.** A folder with secret-shaped names,
  a `node_modules`/`.venv` or a nested `.git` inside is refused unless the owner
  accepts that exact set of names, by a hash the skill computes and rechecks at
  execution (names only, not contents); a repository root also needs a recorded
  backup, which the owner makes and checks. The configured protections are never
  accepted. An
  `irrecoverable` delete also needs the owner's confirmation right before it
  runs (`SETUP.md`, section 11).
- **Least privilege.** The skill does not pre-authorize `Bash` or `PowerShell`.
  The simulation (`report`) runs in a normal session and its only side effects
  are a fetch without prune, a throwaway clone outside every target, and the
  files in its report folder; elevation is kept for the few steps that need it,
  in a session you already opened, in separate batches (`SETUP.md`, section 10).
- **A program is never a candidate.** Anything with an uninstall entry, a
  service or a running process stays; only its regenerable artifacts can go.
- **Doubt becomes a question.** The skill asks about every uncertain candidate;
  a plan with an undecided item is refused whole, and only `approved` items
  run. A scope that cannot run (no Docker, no administrator rights) is
  reported as not covered, never as empty.
- **Links are removed as links.** Skill roots full of symlinks are reported,
  not swept; a broken link is removed with a non-recursive delete.
- **Missing directory means skip, never create.** A scope never manufactures
  the directory structure it expects; if it isn't there, that's a no-op, not
  an error.
- **Recovery is measured, not estimated.** Freed space is reported from a
  free-space delta after the fact, never from a recursive pre-scan (slow, and
  it competes with the deletion for I/O on a spinning disk).
- **Unconfigured means skip, never guessed.** A scope whose required
  configuration keys are unset reports `<scope>: not configured, see
  SETUP.md` and stops. The example config is never loaded as a live one. It never falls back to "every drive" or "every folder
  under this root" for anything destructive.

## Configuration

Every machine-specific fact (which drives to scan, where the spillover and
cold-storage tiers are, which repositories to clean, which paths are
off-limits, which external tools to version-check) lives in one JSON file
you create yourself:

```bash
cp config/maintenance.example.json config/maintenance.json
```

```json
{
  "drives": ["C", "D"],
  "spillover_drive": null,
  "scratch_root": null,
  "scratch_max_age_days": 30,
  "repos": [],
  "repos_root_env": "SKILLS_REPOS_ROOT",
  "repos_clean_excludes": [],
  "target_branch": null,
  "protected_branches": ["main", "master"],
  "worktree_roots": [],
  "live_session_guard": {"window_seconds": 900},
  "docker_keep_images": [],
  "registry_delete_allow": null,
  "stale_owner_days": 30,
  "catalog_path": "config/catalog.json",
  "catalog_local_path": "config/catalog.local.json",
  "defrag_threshold_percent": 10,
  "require_execution_log": true,
  "in_use_guard": true,
  "in_use_max_pending": 64,
  "in_use_budget_seconds": 60,
  "in_use_cache_seconds": 60,
  "in_use_probe_max_files": 200,
  "snapshot_max_entries": 200000,
  "snapshot_budget_seconds": 600,
  "protected_paths": [],
  "protected_patterns": [],
  "root_junk_names": ["$Windows.~WS", "OneDriveTemp", "Symbols", "Config.Msi", "found.000", "msdownld.tmp", "DumpStack.log.tmp", "TMP*.tmp"],
  "temp_dir_globs": [],
  "temp_dir_max_age_days": 7,
  "transient_state_max_age_days": 30,
  "report_retention_days": 30,
  "skill_cache_names": [".mypy_cache", "__pycache__", ".pytest_cache", ".ruff_cache"],
  "skill_cache_paths": [],
  "game_library_roots": [],
  "cloud_sync_roots": [],
  "secrets_check_command": null,
  "scratch_purge_task": "scratch-purge",
  "task_recent_run_days": 2,
  "temp_growth_patterns": ["cdk.out*"],
  "extra_cache_roots": [],
  "ai_memory_data_dir": "%LOCALAPPDATA%\\ai-memory",
  "ai_memory_port": 49374,
  "ai_memory_wal_warn_mb": 512,
  "ai_memory_task": "ai-memory serve",
  "ai_memory_spool_warn_files": 10,
  "ai_memory_spool_warn_hours": 24,
  "profile_exit_warn_seconds": 5,
  "profile_exit_timeout_seconds": 60,
  "profile_bisect_slow_seconds": 2,
  "profile_bisect_parallel": 4,
  "startup_known_debuggers": ["vsjitdebugger", "ntsd", "cdb", "windbg", "drwtsn32", "dbgx.shell"],
  "startup_ignored_entries": [],
  "store_background_dependent_packages": ["MSTeams_8wekyb3d8bbwe", "5319275A.*_cv1g1gvanyjgm", "Microsoft.YourPhone_8wekyb3d8bbwe", "Microsoft.OutlookForWindows_8wekyb3d8bbwe"],
  "onedrive_ignored_accounts": ["FileCoAuth"],
  "tools": [],
  "update_tools": {
    "workers": 4,
    "timeout_seconds": 180,
    "global_timeout_seconds": 1800,
    "delegate_user_scope": false,
    "include_unknown_versions": false,
    "include_disabled_plugins": false,
    "allow_when_claude_running": false,
    "winget_force_portable": false,
    "choco_retry_ignore_deps_on_kb_error": false,
    "wsl_apt": false,
    "wsl_update": false,
    "disabled_providers": [],
    "self_exclude": [],
    "extra_skill_roots": [],
    "ai_memory_repo": "akitaonrails/ai-memory",
    "ai_memory_post_hook": [],
    "local_targets": [],
    "post_hooks": []
  }
}
```

Every one of drives, spillover, cold storage, scratch root, game libraries,
cloud-sync roots and protected paths is yours to fill in; none of them ships
with a default that points at any real machine. See `SETUP.md` for a
key-by-key table of what each one controls and what happens when it is left
unset.

## The primitives

Everything destructive routes through a handful of PowerShell functions in
`scripts/cleanup_helpers.ps1`, which loads the denial core, the plan, the
measurement, the log and the quarantine modules next to it; dot-source
`scripts/executors.ps1` instead to get all of them plus the executors.
`SETUP.md`, section 12, walks through a first batch from `report` to the log:

| Function | Purpose |
|---|---|
| `Import-MaintenanceConfig` / `Get-MaintenanceConfig` | Load `config/maintenance.json` (returns `$null`, meaning not configured, when it is missing) and merge its protections into the active set |
| `Test-DenyPath` / `Test-ProtectedPath` | Check a path against the fixed denial core, the technical baseline plus your configured protections |
| `Get-PathState` | `present`, `absent`, `denied` or `unknown`: access denied is doubt, never an empty folder |
| `New-CleanupPlan` / `Test-CleanupPlan` | A hashed plan (schema 2) of the owner's decisions, with code, config and catalog hashes; the helpers refuse a plan, a hash or an item that changed, and an item that is not `approved` |
| `Invoke-SafeDelete` | The only delete: needs an approved plan item (or `-Exempt` with a verified catalog entry for regenerable caches), runs the denial core, the program-owner check and the handle guard, removes a link as a link and never follows a junction |
| `Move-ToQuarantine` / `Restore-Quarantine` / `Remove-Quarantine` | Cross-volume move with the same guards, an inventory and a JSONL receipt; the same volume is refused; an expired `operational` copy is removed only through its plan, token and log |
| `Invoke-PlannedDockerRmi` / `Invoke-PlannedDockerVolumeRm` / `Invoke-PlannedDockerBuilderPrune` / `Invoke-PlannedRegistryDelete` / `Invoke-PlannedTaskDelete` | The executors of the actions that have no path (`scripts/executors.ps1`): each checks the approved identity against the live state, writes the attempt and result to the log and runs one fixed command |
| `New-ExecutionLog` / `Test-BatchShouldStop` | Append-only, write-ahead log of every item; a failure or an unsettled attempt stops the batch, and the log is required by default |
| `Get-AllocatedSize` / `Measure-FreeSpace` | Allocated size, free-space window and a contamination alert when the real change disagrees with what was deleted |
| `Measure-Recovery` | Report free-space delta across drives around the scriptblock it is given, which may itself be destructive |
| `Remove-EmptyFolders` | Lists empty-directory candidates, deepest first, skipping protected/reparse paths and anything it cannot verify; it deletes nothing, and each folder goes through its own `empty-dir-delete` plan item |
| `Get-CloudOnlyState` | Count cloud-only vs. local files under a path (by the `Offline` attribute) |
| `Get-PathLocker` | Find which process holds a path open, when a delete/rename reports it's still there; the delete helper uses the same scan as its handle guard, which cannot see every writer |
| `Invoke-ShardedBatch` / `Invoke-BatchWorker` / `Invoke-BatchMonitor` | Run a large list of owner-decided deletions in parallel (`scripts/run_batch.ps1`, `scripts/batch_monitor.ps1`): items sorted by size and dealt round-robin to worker processes, each with its own run id, execution log, chunked plans and done list, so one failure stops one shard and a restart resumes; the monitor prints per-shard progress and flags stalls. See `SETUP.md`, section 13 |

See `docs/design-notes.md` for why the trickier two (`Invoke-SafeDelete`'s
fallback and `Get-PathLocker`'s handle-table walk) exist and why the obvious
simpler approach for each doesn't work, and for the known limitations and
residual risks.

## `dedup_sha256.py`

Hashes files under one or more roots, groups byte-identical duplicates by a
size prefilter + SHA-256, and emits a keep/delete plan. It never deletes
anything itself; deletion is always a separate, confirmed step.

```console
$ "$SKILLS_PYTHON" scripts/dedup_sha256.py ./sample-tree
duplicate groups: 1
reclaimable: 0.0 GB across 1 files
  DELETE sample-tree/copy/notes.txt

$ "$SKILLS_PYTHON" scripts/dedup_sha256.py ./sample-tree --json
{
  "duplicate_groups": 1,
  "keep": ["sample-tree/original/notes.txt"],
  "delete": ["sample-tree/copy/notes.txt"],
  "reclaim_gb": 0.0,
  "groups": [
    {
      "sha256": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
      "members": [
        {"path": "sample-tree/copy/notes.txt", "size": 4},
        {"path": "sample-tree/original/notes.txt", "size": 4}
      ]
    }
  ]
}
```

## Install

1. Clone this repository and link it into each agent's skill directory
   (`~/.claude/skills/maintenance`, `~/.agents/skills/maintenance`, ...), or
   let your skill-sync tool create the links.
2. `cp config/maintenance.example.json config/maintenance.json` and fill in
   your own drives, roots, and protected paths.
3. Set `SKILLS_PYTHON` (and, for the `projects` scope, `SKILLS_REPOS_ROOT` or
   whatever env var name you put in `config.repos_root_env`); see
   `SETUP.md`.
4. Run `/maintenance report` and `/maintenance checks` first (both change nothing) before running any
   destructive scope.

## Requirements

- Windows 10/11
- PowerShell 7+ (`pwsh`)
- Python 3.11+, for the helper scripts under `scripts/` (dedup, git predicates, report, catalog)

## License

MIT, see `LICENSE`.
