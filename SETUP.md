# maintenance: SETUP

Deep cleanup of git repos, the Claude Code workspace, and the whole machine
(disk tiering, dev/app caches, cloud-sync dedup, cold storage, registry).

Every machine-specific fact (drive letters, root paths, protected paths,
tool versions to track) lives in `config/maintenance.json`, not in code or in
`SKILL.md`. Nothing here ships with a default that points at any real machine.

## 1. Environment variables

| Var | Default | Used by |
|---|---|---|
| `SKILLS_PYTHON` | *(none)* | Absolute path to the interpreter used for `scripts/dedup_sha256.py` and the optional skill-root report. When unset, fall back to `python3`/`python` on `PATH`. |
| `SKILLS_REPOS_ROOT` (or whatever `config.repos_root_env` names) | *(none)* | The parent folder holding your git checkouts, used only by the `projects` scope. When unset **and** `config.repos` / `data/repos.json` are both empty, the scope reports `projects: not configured, see SETUP.md` and skips. |
| `AGENT_WORKBENCH_ROOT` | *(none)* | Optional. When it points at a checkout that has `scripts/skills_sync.py`, section 2.4 runs that script in preview mode to report broken or divergent skill links. When unset, 2.4 lists links itself. |

`config.repos_root_env` lets you use a different variable name than
`SKILLS_REPOS_ROOT` if you already have one; the value of that key is the name
of the env var to read, not the path itself.

## 2. Configuration file

```bash
cp config/maintenance.example.json config/maintenance.json
```

`config/maintenance.json` is gitignored: it is your machine's copy. Without it every config-gated scope reports `not configured` and skips; the example file is never loaded as a live config. Every key
below defaults to an empty list, `null`, or a neutral technical value in the
example; nothing is pre-filled with a real path.

| Key | Read by | When unset |
|---|---|---|
| `drives` | Phase 4 root-junk sweep, `Measure-Recovery` | The root-junk sweep is skipped; `Measure-Recovery` measures every fixed volume before and after the scriptblock it is given, which may be destructive. |
| `spillover_drive` | Phase 4 pagefile relocation, Phase 5 cache relocation, `organize` | Admin tiering / cache relocation to spillover is skipped entirely. |
| `cold_storage_root` | Phase 9 `cold-storage`, `organize`, branch bundles, worktree archives and the execution log | Not in the example file: set it only in your local `config/maintenance.json`. When unset, `cold-storage` aborts with a clear message and no bundle, archive or log is written, so the deletions that need one are refused. |
| `scratch_root` | Phase 4 scratch sweep | The scratch-root cleanup step is skipped entirely. |
| `scratch_max_age_days` | Phase 4 scratch sweep | Defaults to `30`. |
| `repos` | Phase 1, Phase 3.1 | Falls through to `data/repos.json`, then dynamic discovery under `repos_root_env`; if all three are empty, `projects: not configured`. |
| `repos_root_env` | Phase 1, Phase 3.1 | Defaults to the literal name `SKILLS_REPOS_ROOT`. |
| `repos_clean_excludes` | `projects` step 4 (exclusions of the untracked-file listing) | No extra excludes beyond the built-in list. |
| `target_branch` | `projects` sync target | `null` uses each repo's remote default branch (`origin/HEAD`). A literal name or a glob such as `release-*` (newest matching remote branch) also works. |
| `protected_branches` | `projects` merged-branch deletion | Defaults to `main`, `master`; these are never deleted even when merged. |
| `worktree_roots` | `worktrees` scope, `projects` step 9 | Only `.claude/worktrees/*` inside each repository is searched for orphan worktree folders. Each entry is an extra folder whose children are checked the same way. |
| `live_session_guard` | `projects`, `branches`, `worktrees` | Defaults to `{"window_seconds": 900}`. The guard blocks switches, pulls and deletions while a process or a recent write shows a live session; `window_seconds` is passed as `--window-seconds`. The guard itself cannot be turned off. |
| `docker_keep_images` | `docker` scope, image step | Empty: nothing is kept beyond the images that compose projects and containers reference. Each entry is an image reference (`name:tag` or digest) that is never offered for removal. |
| `registry_delete_allow` | `Invoke-PlannedRegistryDelete` | `null` (or absent): only one-level keys directly under `HKCU\Software\<vendor>` and `HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall` are allowed. An array replaces that default; each entry is an exact key or a parent ending in `\*` (one level below it). An empty array allows nothing. Keys under `HKLM\SYSTEM`, services, drivers, runtimes, `ProfileList` and hive roots stay refused whatever the list says. |
| `stale_owner_days` | `appdata`, `report` | Defaults to `30`. An installed owner whose sentinel file was not written for this many days appears in the "installed owner, idle" band. Informational only: it never makes a folder a candidate. |
| `catalog_path` | `app-residue`, `report`, `-Exempt` deletes, plan hashes | Defaults to `config/catalog.json`, the tracked catalog of generic cache and log locations. A relative value resolves against the skill folder. `-Exempt` reads only this catalog and `-CatalogPath`, when given, must be the same file (`catalog-path-mismatch`); the plan records the catalog's hash. |
| `catalog_local_path` | `app-residue`, `report` (`scripts/catalog.py` only) | Defaults to `config/catalog.local.json`, the gitignored catalog for this machine; a missing file means no local entries. No `.ps1` reads it, so a local entry nominates a folder but never enables `-Exempt`. |
| `defrag_threshold_percent` | `optimize` scope | Defaults to `10`. A hard disk is defragmented only when the analysis shows more fragmentation than this. |
| `require_execution_log` | `Invoke-SafeDelete`, `Move-ToQuarantine`, `Remove-Quarantine` | Defaults to `true`, also when the config is missing or unreadable. A delete or move without `-ExecutionLog` is refused as `log-required`. Only a literal `false` turns it off, which is meant for tests and throwaway runs; the `Invoke-Planned*` executors always require a log. |
| `in_use_guard` | `Invoke-SafeDelete`, `Move-ToQuarantine` | Defaults to `true`. Before a delete or a move, the helper scans the open handles of the system; a path held by a process is refused as `in-use`, and a scan that did not finish is refused as `in-use-unknown`. Only a literal `false` turns it off. |
| `in_use_max_pending` | `in_use_guard` | Defaults to `64`. The scan gives up (`in-use-unknown`) when this many handle-name queries are stuck at once. A value that is not a positive number is ignored. |
| `in_use_budget_seconds` | `in_use_guard` | Defaults to `60`. Time budget of one handle scan; past it the answer is `in-use-unknown`. |
| `in_use_cache_seconds` | `in_use_guard` | Defaults to `60`. A finished handle scan is reused for this long, so a batch of items does not rescan for each one. |
| `in_use_probe_max_files` | `in_use_guard` | Defaults to `200`. After the handle scan, the guard opens up to this many files of the item with exclusive sharing (the most recently written first); a sharing violation means a process holds the file and the item is refused as `in-use`. When the item has more files than this limit, or a file cannot be probed, the answer is `in-use-unknown`. A value that is not a positive number is ignored. |
| `snapshot_max_entries` | `Get-PathSnapshot` (plan build, `Test-PlanItemExecutable`, every delete and move) | Defaults to `200000`. The most descendants one directory snapshot walks; a larger tree is `unknown` and is refused. Accepts an integer from `1000` to `1000000`; any other value (a string, a fraction, `true`, out of range) is ignored and the default applies. Raising it costs memory and time on each snapshot. The in-use probe walks up to the larger of 200,000 entries and this value. |
| `snapshot_budget_seconds` | `Get-PathSnapshot`, `Get-OwnerAcceptanceEvidence` | Defaults to `600`. Wall-clock budget of one descendant walk; when it runs out the tree is `unknown` and refused, never measured in part. Accepts a number from `10` to `7200`; any other value is ignored and the default applies. |
| `protected_paths` | `Test-ProtectedPath` (all destructive scopes) | No literal-path protections beyond the denial core and the technical baseline. |
| `protected_patterns` | `Test-ProtectedPath` (all destructive scopes) | No regex protections beyond the denial core and the technical baseline. |
| `root_junk_names` | Phase 4 root-junk sweep | Defaults to the example list (`$Windows.~WS`, `OneDriveTemp`, etc.). |
| `temp_dir_globs` | Phase 2.12 | The stale-scratch-directory sweep is skipped entirely. |
| `temp_dir_max_age_days` | Phase 2.12 | Defaults to `7`. |
| `transient_state_max_age_days` | Phase 2.9, `agents` scope | Defaults to `30`. |
| `report_retention_days` | Phase 2.5 | Defaults to `30`. |
| `skill_cache_names` | Phase 2.7 | Defaults to `.mypy_cache`, `__pycache__`, `.pytest_cache`, `.ruff_cache`. |
| `skill_cache_paths` | Phase 2.7 | No extra skill-specific cache paths swept. |
| `game_library_roots` | Phase 7 | `games: not configured, see SETUP.md`, scope skipped. |
| `cloud_sync_roots` | Phase 8 | Falls back to `$env:OneDrive` / `$env:OneDriveConsumer` when present. |
| `secrets_check_command` | Phase 3.2 | The command health check is skipped; 3.2 still reports plaintext `credentials.env*` residue. The command must print secret names only, never values (for example a vault CLI's `list` subcommand). It is shown to you and runs only after you confirm it; it never runs in `report`. |
| `scratch_purge_task` | `checks` host health (`hh_tasks.ps1`) | Defaults to `scratch-purge`. Name of the scheduled task that purges `scratch_root`; the check verifies it exists, is enabled, last exited `0`, ran recently and that every absolute `.exe`/`.ps1` it names exists. |
| `task_recent_run_days` | `checks` host health (`hh_tasks.ps1`) | Defaults to `2`. A purge task that did not run for longer is reported for review. |
| `temp_growth_patterns` | `checks` host health (`hh_tempgrowth.ps1`) | Defaults to `["cdk.out*"]`. Name globs counted in the effective `TEMP`, `%LOCALAPPDATA%\Temp` and `scratch_root`; 20 or more matches, or 1 GiB, makes a candidate with the probable origin. Nothing is deleted. |
| `extra_cache_roots` | `checks` host health (`hh_extracaches.ps1`) | Defaults to `[]`. Objects `{"path": "...", "kind": "pnpm-store"}` for caches outside the profile; each is measured and reported for review, never offered for deletion (the pnpm store is hardlink-shared; the safe removal is `pnpm store prune`, run by you). |
| `ai_memory_data_dir` | `checks` host health (`hh_aimemory.ps1`) | Defaults to `%LOCALAPPDATA%\ai-memory`. A missing folder reports `not covered` (ai-memory not installed). |
| `ai_memory_port` | `checks` host health (`hh_aimemory.ps1`) | Defaults to `49374`. The check looks for a listener and for a Windows dynamic excluded range that covers it. |
| `ai_memory_wal_warn_mb` | `checks` host health (`hh_aimemory.ps1`) | Defaults to `512`. A `memory.sqlite-wal` above this size is reported for review. |
| `ai_memory_task` | `checks` host health (`hh_aimemory.ps1`) | Defaults to `ai-memory serve`. Scheduled task of the server. |
| `ai_memory_spool_warn_files` | `checks` host health (`hh_aimemory.ps1`) | Defaults to `10`. Old files in `hook-spool` at or above this count are reported for review. |
| `ai_memory_spool_warn_hours` | `checks` host health (`hh_aimemory.ps1`) | Defaults to `24`. Age that makes a `hook-spool` file old. |
| `profile_exit_warn_seconds` | `checks` host health (`hh_profile.ps1`) | Defaults to `5`. A `pwsh` start-and-exit with the profile that takes this long is reported for review. |
| `profile_exit_timeout_seconds` | `checks` host health (`hh_profile.ps1`) | Defaults to `60`. The measured process is killed past this. |
| `profile_bisect_slow_seconds` | `checks` host health (`hh_profile.ps1 -Bisect`) | Defaults to `2`. A profile line that takes this long in isolation is named. |
| `profile_bisect_parallel` | `checks` host health (`hh_profile.ps1 -Bisect`) | Defaults to `4`. Isolated profile lines run at once. |
| `startup_known_debuggers` | `checks` host health (`hh_startup.ps1`) | Defaults to the system debuggers. Any other `Debugger` under Image File Execution Options is reported for review. |
| `startup_ignored_entries` | `checks` host health (`hh_startup.ps1`) | Defaults to `[]`. Startup entry names (wildcards allowed) skipped by the missing-executable check. |
| `store_background_dependent_packages` | `checks` host health (`hh_storebg.ps1`) | Defaults to Teams, WhatsApp, Phone Link and the new Outlook. Installed packages (`-like` wildcards) that need background execution and are not in the policy's allow list are reported for review. |
| `onedrive_ignored_accounts` | `checks` host health (`hh_onedrive.ps1`) | Defaults to `["FileCoAuth"]`. Account keys skipped by the orphan-account check. |
| `tools` | Phase 13.2 | The configured-tool version-check loop is skipped entirely. Each `version_command` is shown to you and runs only after you confirm it. |
| `update_tools` | `update-tools` scope (`update_machine.py`) | Built-in defaults apply: 4 workers, no user-scope delegation, no local targets and no post hooks. |

## 3. How to protect your own paths

`protected_paths` are path prefixes that match on a path boundary (`keep`
protects `keep\x` but not `keeper`), accept `*` and `?` inside one segment, and
ignore case and the direction of slashes; `protected_patterns` are regexes used
verbatim. Both are merged with the denial core that lives in
`scripts/denycore.json` and the built-in technical baseline (`.git`,
`node_modules`, `.venv`, `site-packages`, `*.dist-info`); you don't need to
repeat those. The config can only add protections, never remove one.

Categories worth adding, if they apply to your machine: other user profiles
on the same computer, a communication client whose local message store isn't
regenerable from the server, a WSL distro's filesystem, and any file an
always-on background service writes to continuously.

```json
{
  "protected_paths": [
    "C:/Users/<other-account>"
  ],
  "protected_patterns": [
    "\\\\MyMessagingApp($|\\\\)"
  ]
}
```

Network paths are refused by default (`unc-not-allowed`). `allow_unc` is not a
`maintenance.json` key: it is a list in `scripts/denycore.json`, empty as
shipped, whose entries are share roots of the form `\\server\share`. It is part
of the code the plan hashes, so editing it invalidates every earlier plan, and
it is meant for a share you own and want swept on purpose. The handle guard
cannot inspect a network path, so a deletion there is refused as `in-use-unknown`
unless `in_use_guard` is `false`.

## 4. External dependencies

- **Windows PowerShell / pwsh**: all native scopes (Phases 4 to 11, plus `docker` and `optimize`) run PowerShell.
- **`$SKILLS_PYTHON`**: `dedup_sha256.py` (SHA-256 dedup report) and, when `AGENT_WORKBENCH_ROOT` is set, the skill-root report.
- **Cloud-sync client running**: required for the `onedrive` scope (deletions of
  synced files must propagate to the cloud Recycle Bin while the client runs).
- No third-party cleaners. CCleaner and similar are **never** invoked or driven.

## 5. Scripts

| Script | Runtime | Purpose |
|---|---|---|
| `scripts/cleanup_helpers.ps1` | PowerShell | Safe-delete primitives (denial core, plan check, program-owner check, handle guard), free-space delta report, root-junk sweep, empty-folder candidates, config loading. Dot-sources `denycore.ps1`, `plan.ps1`, `measure.ps1`, `execution_log.ps1` and `quarantine.ps1`, but not `executors.ps1`: to use the executors, dot-source `scripts/executors.ps1`, which loads all of them. |
| `scripts/denycore.ps1` + `scripts/denycore.json` | PowerShell | The denial core (`Test-DenyPath`) and the tri-state path check (`Get-PathState`). The JSON lists what is never touched, the secret-shaped names and `allow_unc`. |
| `scripts/plan.ps1` | PowerShell | Hashed cleanup plans, schema 2 (`New-CleanupPlan`, `Test-CleanupPlan`, `Test-PlanItemExecutable`, `Assert-PlanItemUnchanged`) that the delete and move helpers check. See section 11. |
| `scripts/execution_log.ps1` | PowerShell | Per-item, write-ahead execution log (`New-ExecutionLog`, `Add-ExecutionLogEntry`, `Test-BatchShouldStop`, `Test-ExecutionLogComplete`, `Resolve-ExecutionLogAttempt`); the delete and quarantine helpers take `-ExecutionLog` and `-Lot`, and refuse to run without a log unless `require_execution_log` is `false`. See `references/execution-log.md`. |
| `scripts/executors.ps1` | PowerShell | Plan-gated executors for the actions that have no path (`docker-rmi`, `docker-volume-rm`, `docker-builder-prune`, `registry-delete`, `task-delete`); see section 11. |
| `scripts/run_batch.ps1` | PowerShell | Sharded runner for a large list of owner-decided deletions (`Invoke-ShardedBatch`, `Invoke-BatchWorker`, `Get-BatchShards`); dot-sources `executors.ps1`. See section 13. |
| `scripts/batch_monitor.ps1` | PowerShell | Read-only progress monitor of a sharded batch (`Invoke-BatchMonitor`). See section 13. |
| `scripts/measure.ps1` | PowerShell | Allocated size, free-space samples and the contamination check. It only reads. |
| `scripts/quarantine.ps1` | PowerShell | Cross-volume move of an approved `move` plan item, with the denial core, owner and handle guards, an inventory, a JSONL receipt, `Restore-Quarantine` and `Remove-Quarantine`. |
| `scripts/git_predicates.py` | `$SKILLS_PYTHON` | Branch classification (`classify`), plan-gated bundle-first deletion (`delete`: local refs with an OID-pinned `git update-ref -d`, remote branches with a lease-pinned push), orphan worktrees, unpublished commits and the live-session guard. `delete` needs `--plan`, `--expected-plan-sha256`, `--execution-log` and `--cold-storage-root`; every command is a dry run until `--apply`, and a dry run still fetches and may clone into a throwaway folder (section 10). |
| `scripts/owner.py` | `$SKILLS_PYTHON` | The pure residue classifier (`classify_residue`) fed with collected facts, from a JSON file argument or standard input. Touches no disk. |
| `scripts/catalog.py` | `$SKILLS_PYTHON` | A library, with no command line: `load_catalog`, `validate_catalog` and `match_entries` load, validate and match the cache and log catalog. |
| `scripts/report.py` | `$SKILLS_PYTHON` | Renders and diffs the `report` output from three JSON files (section 12); writes only inside its output directory. |
| `scripts/dedup_sha256.py` | `$SKILLS_PYTHON` | Hash a set of files, group byte-identical duplicates, emit a keep/delete plan as JSON. Never deletes. |

## 6. Hard safety rules (baked into every scope)

1. **"Installed" = physical file + appmanifest**: never infer install state from
   the registry or Steam VDF.
2. **Never `cmd /c rd` as a fallback**: it hangs on protected/locked paths.
   Delete with `Invoke-SafeDelete` only; if it fails, report and move on.
3. **Run deletions in the foreground**; do not pre-measure folder size with a
   recursive scan on the HDD tier; measure recovery by free-space delta.
4. **System ops** (hiberfil, pagefile, services, BCD) need elevation, and their
   side effects may be silently blocked by an agent sandbox. Verify every
   effect, and when one is blocked, report it rather than bypassing the
   sandbox without the user's approval. Create a System Restore point and
   check BitLocker first.
5. **Cloud-sync deletions** can trigger hydration (download) of cloud-only files.
   Read the `Offline`/`ReparsePoint` attribute first; analyze from a metadata
   snapshot CSV instead of touching content; delete synced duplicates by local
   `Invoke-SafeDelete` (the client moves them to the cloud Recycle Bin) **in
   batches**, verifying sync after each batch.
6. **The denial core is fixed in the code; the config only adds.** What is never
   touched (other accounts' profiles, the profile root, system roots,
   `Windows\Installer`, `Package Cache`, `WindowsApps`, secret-shaped names (a
   folder holding one is removed only under the hashed owner acceptance of
   section 11), live links on the path, names with a trailing dot or space) lives in
   `scripts/denycore.json` and the code, and no config key can remove an entry.
   `config.protected_paths` and `config.protected_patterns` add protections on
   top of it and of the technical baseline; an unconfigured install keeps the
   whole denial core and no destructive scope guesses its way around it.
7. **Registry/BCD**: detection is report-only, and BCD entries and orphan
   profile keys stay report-only. A key is removed only under the R rule, one
   key at a time, by `Invoke-PlannedRegistryDelete` after its own `reg export`.
   Never system, driver or runtime keys; never ask for elevation or take
   ownership to get past an access error.
8. **Git is never destructive by default**: no `git clean`, no `git gc`, no
   `git reflog expire`, no `git remote prune`, no worktree changes; only
   branches proven merged (or ordered by the owner, rule 5) are deleted, from an approved plan, after a verified
   bundle and the R rule. The commands that run, only inside `git_predicates.py
   delete`, are `git update-ref -d refs/heads/<name> <oid>` (pinned to the
   approved OID, so a branch that moved is not deleted, for every proof rule
   including the plain merged case) and, for a remote branch, `git push <remote>
   --delete refs/heads/<name> --force-with-lease=refs/heads/<name>:<oid>`. A
   typed `git branch -d` is a manual action of the user, without a pin, that no
   helper runs. The skill and its helper never type the forced form; it is a
   manual action of the user. There is one exception, in these exact words (the
   same in `SKILL.md` and `README.md`):

   git branch -D is allowed only in the squash-merge section of projects.md, after a verified git bundle, rules 1 to 3 and the R rule.

9. **Links are removed as links**: `[IO.Directory]::Delete(path, $false)` for
   a directory symlink or junction, never a recursive delete.
10. **No scope runs without being named**: a bare `/maintenance` lists the
    scopes and asks.
11. **A closed list of actions.** The only destructive actions are the ones
    `SKILL.md` lists, one plan action id each: `delete`, `move`,
    `empty-dir-delete`, `git-branch-delete`, `git-update-ref-delete`,
    `git-push-delete`, `docker-rmi`, `docker-volume-rm`, `docker-builder-prune`,
    `registry-delete` and `task-delete`. A folder is removed as empty only through an
    `empty-dir-delete` item; the folder sweep (`Remove-EmptyFolders`) only lists
    candidates. `git-branch-delete` is the one id no helper executes: it records
    a typed `git branch -d` that only the user runs. A test checks that this
    list, the plan code, `SKILL.md` and the executors agree.
12. **The plan signs integrity, not approval.** See section 11.
13. **Dehydration, compression, junctions and relocation are the user's.** The
    skill lists the candidates and prints the exact steps; it never runs
    `attrib`, `robocopy`, `mklink`, `Move-Item` or an environment-variable
    change for the user.

## 7. Installing for several agents

The skill folder is self-contained; any agent that reads `SKILL.md` files can
use it. Either clone it once and link it into each agent's skill directory
(`~/.claude/skills/maintenance`, `~/.agents/skills/maintenance`, and so on), or
let a skill-sync tool create those links. Provide the environment variables
from section 1 through your shell profile or your agent harness's environment
settings, not by editing the skill.

## 8. Formatting

`[tool.black]` is declared in `pyproject.toml` for tooling that expects it,
but `ruff format` is the formatter actually run in CI.

## 9. Cadence

There is no scheduler. Run `report` monthly (a dry run that changes nothing) and
`all` quarterly, naming the scopes you want when you need more than the default
set. `docker` and `optimize` are never part of `all`: name them when you want
them.

## 10. Least privilege, the simulation and an optional hook

**No blanket tool pre-approval.** The skill's `allowed-tools` lists only `Read`,
`Write` and `AskUserQuestion`. It does not pre-authorize `Bash` or `PowerShell`,
so Claude Code asks before each command. If the prompts get tiresome, add narrow
rules for the exact commands you trust in your own settings, never a bare
`PowerShell` or `Bash` rule.

**Elevate only what is needed.** Run `report`, every listing and every
non-privileged scope in a normal, non-elevated session. Elevation is for the
steps that cannot work without it (`system`, `registry`, `optimize`, parts of
`games`), and the skill never asks for it: a session the user already elevated
runs only one batch, then the user closes it, or the step is handed over as a
command or left `not covered`. Never run a whole round elevated, and never take
ownership to get past an access error; an access-denied item is reported and
left alone.

**The simulation (`report`) is not strictly write-free.** Exactly these side
effects are accepted: `git fetch` with no prune (it writes remote-tracking refs,
objects and `FETCH_HEAD` inside the repository's `.git`), a throwaway bare clone
used by the squash-merge probe (outside every target repository and linked
worktree and outside every cloud-sync root, removed afterwards; pin another
folder with `--scratch-clone-root`), and the files written to the report folder:
the three input files of section 12, the metadata snapshot CSV and the output of
`scripts/report.py`. The report folder lies outside every target, every git work
tree and every sync root. `report` does not run `secrets_check_command` or a
`version_command`, and it does not start a container (a Docker volume's content
is `unknown` there). It never creates a bundle, a manifest, a backup folder, a
plan, an execution log or a ref change. Free space of each configured drive is
measured before and after the run, and a change that does not match what the
simulation says it did is flagged as contamination, not as recovery. The full
protocol is in `references/discovery.md`.

**`Write` is scoped by convention.** `allowed-tools` lists `Write` so the agent
can save the report inputs and the plan files in the work folder. It is not a
license to edit `config/maintenance.json` (a key such as `require_execution_log`
or `in_use_guard` would weaken the helpers) or to rewrite a plan file after its
hash was shown: the code cannot tell those writes apart, so either one needs the
owner's confirmation first.

**Limit of the handle guard.** Before a delete, `in_use_guard` walks the open
handles of the system and refuses a path that a process holds. It cannot see
everything: handles opened with a few specific access masks are skipped on
purpose (querying their name can hang), so a writer that uses one of those masks
stays invisible, and a scan that runs out of budget or hits the pending limit
answers `in-use-unknown` and the item is refused. A second probe covers that gap
for files: it opens a bounded, deterministic sample of the item (see
`in_use_probe_max_files`) with exclusive sharing, so a file held by another
process is refused as `in-use` whatever access mask the holder used. The probe
is a sample: an item with more files than the limit is refused as
`in-use-unknown` unless the limit is raised. The backstop is the operating
system: it still refuses to delete a file that another process holds open
without delete sharing. Treat the guard as an early, clear refusal, not as proof
that nothing uses a path.

**An optional `PreToolUse` hook.** The skill does not ship or install one. If
you want a second line of defence outside the skill, you can write a small hook
script of your own and register it in your own settings:

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Bash|PowerShell",
        "hooks": [{ "type": "command", "command": "<absolute-path-to-your-hook-script>" }]
      }
    ]
  }
}
```

The script reads the event JSON from standard input, takes `tool_input.command`,
and, when the text matches the forbidden list below, writes the reason to
standard error and exits with code 2, which blocks the call. The forbidden list
is the one in `SKILL.md`: `git clean`, `git gc`, `git reflog expire`,
`git remote prune`, `git stash clear`, `git push --force` (not
`--force-with-lease`), `git worktree remove`, `git worktree prune`, `takeown`,
`icacls`, `cipher`, `docker system prune`, `docker image prune`,
`docker volume prune`, `wsl --unregister`, `wsl --shutdown`, `rm -rf`,
`find -delete` and any `Remove-Item` (the helpers delete through compiled .NET
code, not through that cmdlet). A hook only sees the command text, not what a
script does inside, so it complements the helper's own checks and never
replaces them.

## 11. Plans, approval and the execution log

A plan (schema 2, a JSON file written by `New-CleanupPlan`) is the list the
owner approved, hashed so that the helpers can tell it changed.

| Field | Meaning |
|---|---|
| `version` | Always `2`; any other value is refused (`version-unsupported`). |
| `created_utc` | UTC time the plan was built. |
| `hashes` | Required `code_sha256`, `config_sha256` and `catalog_sha256`: the code the helpers run (the PowerShell modules and `denycore.json`), `config/maintenance.json` and the catalog, each with line ends normalized. Execution recomputes them and refuses on a mismatch (`code-changed`, `config-changed`, `catalog-changed`). |
| `frozen_list_sha256` | Hash of the frozen candidate list the owner answered, supplied by the caller. At the final stage the helpers run with `-RequireFrozenList` (a plan without it is refused as `frozen-list-missing`) and with the current value, so a list that changed after the answers is refused (`frozen-list-changed`). |
| `items` | At most 50000 items; an unknown field is refused. |
| `plan_sha256` | Hash of everything above; any edit breaks it (`plan-hash-mismatch`). |

Each item has `id`, `path` (a label such as the image reference for a Docker
item), `kind`, `action` (one of the ids in rule 11 of section 6), `bytes`,
`mtime_utc`, `recovery` (`regenerable`, `recoverable`, `quarantine` or
`irrecoverable`; the last executes only under the owner acceptance below),
`catalog_id`, `rule` (free text; the tokens in the table below are read, the
rest is a note), `backup`, `destination` (a move only, never under a
cloud-sync root), the descendant counters (`links_inside`, `secret_shaped`,
`protected_count`, `unverifiable`) and the fields below. The set of item fields
is closed: an unknown field aborts the build.

Tokens are separated by spaces, commas or semicolons and are case-sensitive.

| `rule` token | Effect |
|---|---|
| `links-unlinked` | A tree with links inside may be removed: each link is unlinked, never followed. |
| `artifact-of:<catalog id>` | Names the catalog entry whose regenerable artifact the path is (owner check). |
| `secrets-accepted:<64 lowercase hex>` | Lifts `secret-named-descendants` only when the hash equals the live `SecretSetSha256` of the tree; any other value, a malformed or second differing hash, or a tree without secret-shaped names is refused as `secrets-set-changed`. |
| `devtree-accepted:<64 lowercase hex>` | Lifts `protected-descendants` for descendants protected only by the baseline dev-environment patterns (`node_modules`, `.venv`, `site-packages`, `*.dist-info`) when the hash equals the live `DevTreeSetSha256`; otherwise `devtree-set-changed`. Any other protected descendant still refuses the item. |
| `gitdirs-accepted:<64 lowercase hex>` | Lifts `protected-descendants` for nested `.git` entries (a directory or a pointer file) and the descendants protected only by living under one, when the hash equals the live `GitDirSetSha256`; otherwise `gitdirs-set-changed`. An item whose root is a repository also needs a meaningful `backup` text (rules below), else `repository-needs-backup`. |
| `irrecoverable-accepted` | Lets an `irrecoverable` `delete` or `empty-dir-delete` item run when the caller also passes `-IrrecoverableConfirmedBy`. |
| `secrets-accepted` (bare, legacy) | Ignored: it lifts nothing. |

### Owner acceptance bound to the tree

Some trees are refused by the guards even after the owner decided to delete
them: a project folder with a `.env` inside, a checkout whose `node_modules` or
`.venv` is protected by the baseline, a cache or worktree folder holding nested
`.git` entries, an item whose recovery class is `irrecoverable`. The owner may
accept such an item explicitly, one item at a time, and the acceptance is bound
to the exact tree it was given for.

- `Get-OwnerAcceptanceEvidence -Path <folder> [-ExtraDeny]` walks the tree
  (names only, never contents) and returns `SecretPaths`, `DevTreePaths` and
  `GitDirPaths` (relative paths), `SecretSetSha256`, `DevTreeSetSha256`,
  `GitDirSetSha256`, `GitDirCount`, `RootIsRepository`, `ProtectedHardCount`,
  `LinksInside`, `Acceptable` and the `Tokens` to copy into the item's `rule`.
  Show the owner the lists in the session before they accept; never copy
  `SecretPaths` into the report, the plan or the log (the plan keeps only the
  hash). `Acceptable` does not look at `backup`.
- **Nested repositories.** The git set holds every descendant named `.git`
  (a directory, or the pointer file of a linked worktree or of a
  `--separate-git-dir` checkout), every directory with the layout of a git
  directory (a `HEAD` file plus `objects` and `refs` directories, which covers
  bare repositories and separate git directories whatever their name), and
  every descendant protected only by living under one of them. A `.git` that is
  a junction or symbolic link is counted as a link (it needs `links-unlinked`
  and is never followed), not in the git set. A `.git` entry under a
  secret-shaped folder is in the git set, and the secret-shaped names below it
  are in the secret set, so that tree needs both tokens. A git directory that
  lacks one of the three markers (a damaged or partial copy) is not recognised
  and is treated like any other folder.
- **A repository root needs a backup value.** When the item root holds `.git`
  at its top level, or has the git directory layout itself (a bare
  repository), the item must also carry a `backup` text, or it is refused as
  `repository-needs-backup`. The value must be a string; control and format
  characters are removed, and the rest must keep at least 3 visible characters
  and at most 200 characters. These values are refused, ignoring case and
  trailing `.`, `,`, `;`, `:`, `!` or `?`: `none`, `null`, `n/a`, `-`, `no`,
  `nil`, `false`, `0`; so is a JSON `false`, a number or a list. The skill
  records the value but does not create, open or verify the backup: making a
  bundle, zip or other copy and checking it is the owner's and the
  coordinator's responsibility before the plan is built.
- Each hash is the SHA-256 (lowercase hex) of the relative paths (backslash
  separators) sorted ordinally by their upper-case invariant form, ties broken
  ordinally, each written as a 4-byte big-endian byte length followed by its
  UTF-8 bytes. A name with a character below `0x20` cannot be hashed and makes
  the tree unverifiable. The skill computes the hash; there is no reason to
  compute it by hand.
- **What the acceptance binds.** The tokens bind the names (relative paths) of
  the accepted descendants, and the plan item binds the total size and the
  newest last-write time of the tree. They do not bind file contents: a file
  rewritten with the same size and an older timestamp is not detected. A token
  is generic for a name set (two trees with the same names produce the same
  token), so produce it with `Get-OwnerAcceptanceEvidence` for the folder the
  owner is looking at, never copy it from another item.
- `New-CleanupPlan`, `Test-PlanItemExecutable` and `Invoke-SafeDelete` compare
  each hashed token with the live tree. A secret-shaped file or a
  `node_modules` child added after the plan changes the counters
  (`descendants-changed`) or the set (`secrets-set-changed`,
  `devtree-set-changed`, `gitdirs-set-changed`), and the item is refused. The
  delete itself scans the tree again and then walks it with the accepted sets: a
  secret-shaped name, a `.git` entry, a hard-protected path, a dev-environment
  path or a link that the last check did not see stops it as `tree-changed`
  (status `LEFT`).
- Never accepted this way: a deny-core path, a `protected_paths` or
  `protected_patterns` match (even one that repeats a baseline pattern such as
  `.git`, and even under a secret-shaped folder such as `.ssh\<protected
  name>`), a name that cannot be
  represented safely (a trailing dot or space, also inside a secret-shaped
  folder), an unreadable descendant, or a link without `links-unlinked`.
  `ProtectedHardCount` counts them and must be `0`.
- A tree with more than 1,000,000 secret-shaped, dev-environment, git or link
  entries is truncated and refused as unverifiable, and so is a walk that runs
  past `snapshot_budget_seconds`.
- `irrecoverable` items: `Invoke-SafeDelete ... -IrrecoverableConfirmedBy '<who
  confirmed, and when>'` is the owner's second confirmation, asked right before
  that item runs. It is a free string supplied by the caller and is not checked
  against `decided_by`. Control and format characters are removed; what remains
  must hold at least 3 visible characters and at most 120 characters, otherwise
  the item is refused as `irrecoverable-confirmer-invalid`. Without the
  `irrecoverable-accepted` token or without a confirmation the item is refused
  as `irrecoverable-not-confirmed`; `move`, Docker, registry, task and git
  actions keep refusing `irrecoverable` as `irrecoverable-not-supported`. The
  item needs an execution log even when `require_execution_log` is `false`
  (`log-required`), and the cleaned confirmation goes into the `reason` of its
  `attempt` and `result` lines only when the item actually runs; a refusal never
  logs it.
- Quarantine still refuses a tree with a secret-shaped name inside
  (`secret-shape-inside`); a `devtree-accepted` move copies the dev tree into
  the quarantine like any other content.

| Field | Meaning |
|---|---|
| `decision` | `approved`, `rejected` or `pending` (the default). Only `approved` executes. |
| `decided_by`, `decided_utc` | Required for `approved`: who decided and when (UTC). |
| `evidence_state` | `ok` or `unknown`. The plan builder refuses an item whose evidence is not `ok`. |
| `approved_identity` | Required for every action that has no path to re-measure, and checked by shape: a 40-character object id for `git-branch-delete`, `git-update-ref-delete` and `git-push-delete`; the full image id (`sha256:` plus 64 hex) for `docker-rmi`; `<volume name>\|<UTC creation time>` for `docker-volume-rm` (a bare name is refused as `identity-not-pinned`); a UTC cutoff time for `docker-builder-prune`; `<full key path>\|<SHA-256 of its export>` for `registry-delete`; the SHA-256 of the task XML for `task-delete`. The `path` of those items is a label that the executor compares: the ref for the git actions, the key for `registry-delete` and `\Folder\TaskName` for `task-delete`. |

For `delete`, `move` and `empty-dir-delete` the builder measures the path itself
(kind, size, last write, descendants), and execution measures it again and
refuses on any change; `empty-dir-delete` also refuses a folder that is no
longer empty.

**The plan signs integrity, not the owner's approval.** A valid hash means the
file was not edited after it was built. Approval is the `decision` field, which
is filled from the owner's answers (AskUserQuestion in Claude Code, a chat
answer elsewhere) and never from the agent's recommendation.

**The execution log** (`references/execution-log.md`) is required by default.
Every batch writes an `attempt` line before the action and a `result` line
after it, so a crash leaves an open attempt that stops the lot until someone
settles it with `Resolve-ExecutionLogAttempt`.

### Executors by action

Every action has one function that runs it. The path actions refuse an item
whose path, size, last write or descendants changed since the plan was built;
the other actions compare the approved identity with the live state. All of them
write an `attempt` line before the action and a `result` line after it.

| Plan action | Function | Approved identity | What it checks | Log action and what it records |
|---|---|---|---|---|
| `delete`, `empty-dir-delete` | `Invoke-SafeDelete -Path -Plan -ItemId -ExecutionLog -Lot [-IrrecoverableConfirmedBy]` | the path itself | denial core, owner check, handle guard, provenance hashes, the item as built; `empty-dir-delete` also that the folder is still empty | `delete`: path, bytes, backup, reason |
| `move` | `Move-ToQuarantine -Path -QuarantineRoot -PlanItem -Plan` (one item) or `Invoke-QuarantineBatch -Plan -QuarantineRoot` (all `move` items, stops at the first failure) | the path, the `destination` equal to `-QuarantineRoot` | the same guards as the delete, another volume, free space, copy verified by inventory hashes | `quarantine`: path, bytes, receipt path as backup |
| `move` (expired copy) | `Remove-Quarantine -ReceiptPath -ValidationDone -Plan -ExpectedPlanSha256 -ExecutionLog` | the receipt | class `operational` and its days elapsed, the plan whose hash the receipt holds, the item still `approved` | `delete`: the quarantine copy |
| `git-update-ref-delete`, `git-push-delete` | `git_predicates.py delete` (section 12.7) | the tip object id | classification still `safe`, ref still at the id, bundle verified, live-session guard | `branch-delete`: the ref |
| `git-branch-delete` | none: a typed `git branch -d` that only the user runs | the object id | nothing | nothing |
| `docker-rmi` | `Invoke-PlannedDockerRmi` | `sha256:` plus 64 hex | the engine's image id equals it, no container uses it | `docker-rm`: image id |
| `docker-volume-rm` | `Invoke-PlannedDockerVolumeRm` | `<name>\|<UTC creation time>` | name and creation time match, no container references it | `docker-rm`: volume name |
| `docker-builder-prune` | `Invoke-PlannedDockerBuilderPrune` | an absolute UTC cutoff in the past | no build in progress; derives `until=<N>s` from the cutoff plus 60 seconds | `docker-rm`: sizes before and after in the reason |
| `registry-delete` | `Invoke-PlannedRegistryDelete` | `<key>\|<SHA-256 of the export>` | key on the allow list and not denied, a fresh export hashes to the approved value | `registry-remove`: the key, the export file as backup |
| `task-delete` | `Invoke-PlannedTaskDelete` | SHA-256 of the task XML | not under `\Microsoft\`, every action's executable is gone, the XML hashes to the approved value | `task-remove`: the task path, the XML file as backup |

The five `Invoke-Planned*` executors take `-Plan -ItemId -ExecutionLog
-ExpectedPlanSha256 [-Stage5] [-Lot] [-CurrentFrozenListSha256]`
(`Invoke-PlannedRegistryDelete` also `-AllowedKeys`). They always require a log
and the plan's hash token, whatever `require_execution_log` says, and they
refuse a plan with a pending item. The command runs as an argument array (never
`-f`, never a shell string). The result has `Status` (`removed`, `refused`,
`failed` or `unknown`), `Reason`, `Logged`, `BatchStopped`, `Backup` and
`Command`. `-Runner <scriptblock>` replaces the process call for tests.

### The approval token and Stage 5

`-ExpectedPlanSha256` is the owner's explicit approval of the hash of the final
list: the coordinator shows the `plan_sha256` and passes back the value the owner
confirmed, and any other plan is refused (`plan-sha-mismatch`). There is no
signature behind it (no HMAC): whoever holds the token and the file can run the
plan, so the coordinator is the keeper of the token and never invents one. The
executors and `Remove-Quarantine` always need it; `Invoke-SafeDelete` and
`Move-ToQuarantine` need it only with `-Stage5`.

`-Stage5` marks the final stage: the plan must be 100% approved, any `pending`,
`rejected` or unknown-evidence item refuses every item of it, and it implies
`-RequireFrozenList` and the provenance check. Rebuild the plan without the
rejected items before the final stage. `-CurrentFrozenListSha256` is compared
with the plan's `frozen_list_sha256` whenever it is passed (`frozen-list-changed`).

## 12. From `report` to the first batch

A walk-through for a new reader. The coordinator is the agent session; the owner
is the person who answers. Placeholders in angle brackets are yours to fill; no
snippet here depends on a real path.

### 12.1 The report inputs

Pick a work folder outside the skill, every target, every git work tree and every
sync root. No collector script ships: the coordinator assembles three JSON files
from the commands in the references (`scripts/owner.py` classifies collected
facts, `scripts/catalog.py` matches paths against the catalog) and renders them.

```bash
"$SKILLS_PYTHON" "<skill-dir>/scripts/report.py" --candidates "<work-dir>/c.json" --excluded "<work-dir>/e.json" --measurements "<work-dir>/m.json" --out-dir "<work-dir>/report" --code "<skill-dir>/scripts" --catalog "<skill-dir>/config/catalog.json" --config "<skill-dir>/config/maintenance.json"
```

`--previous <report.json>` adds the diff; `--criteria` hashes a criteria file;
without `--code` the script hashes its own folder. That header hash covers the
whole `scripts` folder and is not the plan's `code_sha256`, so never compare
the two. The output is `report.md` and `report.json` inside `--out-dir`.

| File | Shape |
|---|---|
| `c.json` | A list (or `{"candidates": [...]}`) of items. Required: `id` (unique string) and `path`. Optional: `scope`, `kind`, `rule`, `signals` and `vetoes` (lists of text), `last_write`, `allocated_bytes`, `logical_bytes`, `cloud` (boolean), `reversibility` (`regenerable`, `recoverable`, `quarantine` or `irrecoverable`; anything else is read as `irrecoverable`), `batch`, `status` (`candidate`, `review`, `unknown`, `decision`, `approved`, `approved_blocked_by_evidence` or `retained`), `user_decision` (`approved` or `kept`), `evidence_state` (`ok` or `unknown`; anything else is read as `unknown`), `unit`, `destination_unit` and `result`. |
| `e.json` | A list (or `{"excluded": [...]}`) of `{"path": "...", "reason": "...", "id": "...", "unit": "..."}`; only `path` is required. |
| `m.json` | An object: `generated_at`, `hashes` (`code`, `catalog`, `config`, `criteria`), `admin` and `docker_available` (booleans), `scopes_run` and `partial_scopes` (scope names or aliases), `cloud_roots`, `free_before`, `free_after` and `written_bytes` (bytes per unit letter), `tolerance_percent` (default 10), `tolerance_bytes` (default 268435456), `admin_areas` and `covered_areas` (lists). A scope that is absent from `scopes_run`, or that is partial, forces its candidates to `unknown`. |

### 12.2 Ask, then build the plan

The owner answers each `review`, `unknown` and decision candidate
(`references/discovery.md`). Only then does the coordinator build the plan, one
plan per lot, holding only decided items:

```powershell
. "<skill-dir>/scripts/executors.ps1"
$null = Import-MaintenanceConfig
$hashes = Get-CurrentProvenanceHashes -ConfigPath (Get-ResolvedConfigPath) -CatalogPath (Get-ResolvedCatalogPath)
$decided = [datetime]::UtcNow
$items = @(
    [ordered]@{
        id = 'c-001'; action = 'delete'; recovery = 'regenerable'
        path = '<absolute-path-of-the-folder>'; catalog_id = '<catalog-id>'
        decision = 'approved'; decided_by = '<owner-name>'; decided_utc = $decided; evidence_state = 'ok'
    }
    [ordered]@{
        id = 'c-002'; action = 'move'; recovery = 'quarantine'
        path = '<absolute-path-of-the-folder>'; destination = '<quarantine-root>'
        decision = 'approved'; decided_by = '<owner-name>'; decided_utc = $decided; evidence_state = 'ok'
    }
)
$frozen = Get-StringSha256 -Text ((@($items | ForEach-Object { $_.id + '|' + $_.path }) | Sort-Object) -join "`n")
$planFile = '<work-dir>/plan-lot1.json'
$plan = New-CleanupPlan -Path $planFile -Items $items -CodeSha256 $hashes.code -ConfigSha256 $hashes.config -CatalogSha256 $hashes.catalog -FrozenListSha256 $frozen -RequireFrozenList
$token = (Test-CleanupPlan -Plan $planFile).ComputedSha256
```

- Map each `c.json` row down to the plan's item fields (section 11); the set is
  closed. For a path action the builder measures the path itself (kind, size,
  last write, descendants) and fills those fields.
- The decisions are part of each item and `plan_sha256` covers every item, so a
  plan built before the answers cannot be reused: rebuild it after the answers,
  and again whenever an answer changes (`-Force` overwrites an existing file).
  A `pending` item refuses the whole plan, so a deferred item stays out of it.
- The builder aborts on the first bad item (denied path, evidence `unknown`,
  secret-shaped, dev-environment or link descendants without their `rule`
  token, a hashed token that no longer matches the tree, a move with no allowed
  destination); fix or drop that item and build again.
- `New-CleanupPlan` returns the plan it just wrote and checked. The hashes of the
  code, config and catalog come from `Get-CurrentProvenanceHashes`.
- `frozen_list_sha256` is the hash of the list the owner answered. No helper
  computes it: the convention above (sorted `id|path` lines) is the caller's,
  and the same expression must run again at execution to pass
  `-CurrentFrozenListSha256`.
- Show the owner the final list, its total and `$token` (the `plan_sha256`); the
  owner's confirmation of that hash is the approval that `-ExpectedPlanSha256`
  carries. The coordinator keeps the token; nothing signs it.

### 12.3 Delete and move

```powershell
$log = New-ExecutionLog -Root '<cold-storage-root>' -RunId '<run-id>'
$done = Invoke-SafeDelete -Path '<absolute-path-of-the-folder>' -Plan $planFile -ItemId 'c-001' -ExecutionLog $log -Lot 'lot1' -ExpectedPlanSha256 $token -CurrentFrozenListSha256 $frozen
$done.Status
$item = (Get-Content -LiteralPath $planFile -Raw | ConvertFrom-Json).items | Where-Object { $_.id -eq 'c-002' }
$moved = Move-ToQuarantine -Path $item.path -QuarantineRoot '<quarantine-root>' -PlanItem $item -Plan $planFile -ExpectedPlanSha256 $token -ExecutionLog $log -Lot 'lot1'
$all = Invoke-QuarantineBatch -Plan $planFile -QuarantineRoot '<quarantine-root>' -ExpectedPlanSha256 $token -ExecutionLog $log -Lot 'lot1'
```

- The final lot adds `-Stage5`, which needs a plan with every item `approved`.
- Signatures: `Move-ToQuarantine -Path -QuarantineRoot -PlanItem -Plan
  [-RetentionClass] [-RetentionDays] [-ExpectedPlanSha256] [-Stage5]
  [-CurrentFrozenListSha256] [-ExecutionLog] [-Lot]`; `Invoke-QuarantineBatch
  -Plan -QuarantineRoot [-ItemIds]` with the same optional arguments;
  `Restore-Quarantine -ReceiptPath`; `Remove-Quarantine -ReceiptPath
  -ValidationDone -Plan -ExpectedPlanSha256 [-Stage5] [-ExecutionLog] [-Lot]`.
- `Move-ToQuarantine` needs the destination of the item to equal `-QuarantineRoot`,
  an existing folder on another volume that is not under a sync root. The default
  retention class `one-time-work` never expires; pass `-RetentionClass
  operational -RetentionDays <days>` for a copy that may be removed later.
- `Restore-Quarantine -ReceiptPath <receipt>` puts the origin back from the
  receipt, removes the quarantine copy and writes nothing to the log.
  `Remove-Quarantine -ReceiptPath <receipt> -ValidationDone -Plan <plan file>
  -ExpectedPlanSha256 <token> -ExecutionLog <log> -Lot <lot>` deletes an expired
  `operational` copy; keep the plan file whose hash is in the receipt.
- `Invoke-SafeDelete -Exempt -CatalogId <id>` replaces `-Plan` for the one
  folder a catalog entry names (`references/catalog.md`).

### 12.4 Docker, registry and scheduled tasks

These actions have no path to re-measure, so the identity is the thing the owner
approved. The coordinator reads it from the live state, puts it in the item and
builds the plan as in 12.2 (`path` is the label in the table of section 11,
`bytes` and `kind` are free):

```powershell
$imageId = docker image inspect --format '{{.Id}}' '<image-reference>'
$created = ConvertTo-EngineUtc -Text (docker volume inspect --format '{{.CreatedAt}}' '<volume-name>')
$volumeIdentity = '<volume-name>|' + $created
$cutoff = Format-PlanTimestamp -Value ([datetime]::UtcNow.AddHours(-720))
reg export '<hive>\Software\<vendor>' '<work-dir>/key.reg' /y
$keyIdentity = '<hive>\Software\<vendor>|' + (Get-RegistryExportSha256 -Text ([System.IO.File]::ReadAllText('<work-dir>/key.reg')))
$taskXml = @(Export-ScheduledTask -TaskPath '<\Folder\>' -TaskName '<task-name>') -join "`n"
$taskIdentity = Get-TaskXmlSha256 -Text $taskXml
Invoke-PlannedDockerRmi -Plan $planFile -ItemId 'd-001' -ExecutionLog $log -Lot 'lot2' -ExpectedPlanSha256 $token
Invoke-PlannedDockerVolumeRm -Plan $planFile -ItemId 'd-002' -ExecutionLog $log -Lot 'lot2' -ExpectedPlanSha256 $token
Invoke-PlannedDockerBuilderPrune -Plan $planFile -ItemId 'd-003' -ExecutionLog $log -Lot 'lot2' -ExpectedPlanSha256 $token
Invoke-PlannedRegistryDelete -Plan $planFile -ItemId 'r-001' -ExecutionLog $log -Lot 'lot3' -ExpectedPlanSha256 $token
Invoke-PlannedTaskDelete -Plan $planFile -ItemId 't-001' -ExecutionLog $log -Lot 'lot3' -ExpectedPlanSha256 $token
```

Each call is one item; a failure or an unknown result stops the lot. The registry
key must be on the allow list (`config.registry_delete_allow`) and the item's
`path` must equal the key. A scheduled task's `path` is `\Folder\TaskName`. A
`docker-builder-prune` item's identity is the cutoff, and the executor derives the
relative `until` filter from it at run time.

### 12.5 Branches

`classify` is read-only; the owner decides branch by branch; the plan has one
`git-update-ref-delete` item per local branch (`path` `refs/heads/<name>`) or one
`git-push-delete` item per remote branch (`path` `refs/remotes/<remote>/<name>`),
with the `tip_oid` that `classify` printed as `approved_identity`:

```bash
"$SKILLS_PYTHON" "<skill-dir>/scripts/git_predicates.py" classify --repo "<repo>" --base "<base>"
"$SKILLS_PYTHON" "<skill-dir>/scripts/git_predicates.py" delete --repo "<repo>" --base "<base>" --plan "<plan file>" --expected-plan-sha256 "<token>" --execution-log "<git-run-folder>/execution-log.jsonl" --backup-dir "<cold-storage-root>/bundles" --cold-storage-root "<cold-storage-root>"
```

The second command is the dry run; the same line with `--apply` runs it. Remote
branches add `--remote <remote>` and a remote base. Use a run log of its own for
branches: `git_predicates.py` stops on any failure anywhere in its log, whatever
the lot. A typed `git branch -d` or the forced form is never part of this flow.

### 12.6 Logs, receipts and resuming

- The log is `<cold-storage-root>/maintenance/<run-id>/execution-log.jsonl`;
  registry exports and task XML land in the same folder. Quarantine receipts are
  `<quarantine-root>/receipts/<12 hex of the plan hash>_<item id>.jsonl`.
- `Test-ExecutionLogComplete -Log $log -Plan $planFile` says whether every item
  has a final line; `Get-ExecutionLogSummary -Log $log` totals them.
- A lot (and every lot of the same plan hash) stops after a `failed` or
  `unknown` result, or while an attempt is open. `Resolve-ExecutionLogAttempt
  -Log $log -AttemptId <id> -Outcome <ok|skipped|failed> -Reason <text>` closes
  only an open attempt, after the real state was checked; a failed result stays
  and blocks that plan. To retry, rebuild the plan (a new hash), get the owner's
  confirmation of the new token and use a new lot. A corrupt line in the middle
  of a log stops everything for that log: start a new run id.

## 13. Running a large batch

Section 12 runs one plan in one process. A cleanup with thousands of decided
items (a whole disk of old caches and dev trees) needs the sharded runner in
`scripts/run_batch.ps1` and the monitor in `scripts/batch_monitor.ps1`. They
add no new decision: every item still goes through `New-CleanupPlan` and
`Invoke-SafeDelete` with `-Stage5`, the same guards and an execution log.

### 13.1 Where the time goes

Measured on a real run (24 logical cores, a fast SSD, hundreds of thousands of
files):

- One `Invoke-SafeDelete` costs about 0.23 s per item on a single thread. Before
  the owner-location cache of 1.3.0 it cost about 0.9 s, most of it the
  program-owner check normalising every uninstall, service and process entry
  again for each item.
- The first in-use check of a process builds a system handle snapshot, 7 to
  13 s. It is reused for `in_use_cache_seconds`, then rebuilt.
- A tree walk costs about 0.67 ms per entry, and it runs several times per item
  (plan build, the check before the delete, the walk of the delete itself). A
  tree of a few hundred thousand files takes minutes per walk. Verification is
  the bottleneck, not deletion: removing 11 GB once verified took seconds.
- The exclusive-open probe opens files one by one. With
  `in_use_probe_max_files` at its default of 200, any directory with more files
  is refused as `in-use-unknown`. At 20,000 the probe costs seconds; at
  1,500,000 it took 24 minutes for one 7 GB cache.
- Independent items scale with processes: 16 workers handled about 930 items a
  minute on 24 logical cores.

### 13.2 Tuning keys and their price

| Key | Raise it when | What it costs |
|---|---|---|
| `in_use_probe_max_files` | Large caches are refused as `in-use-unknown` only because they have more files than the limit. | Time per item grows with the file count; the probe is exhaustive, so a huge tree can take tens of minutes. |
| `in_use_cache_seconds` | Each worker spends a large share of its time rebuilding the handle snapshot. | A process that opens a file after the snapshot is not seen by the handle scan until the next rebuild; only the exclusive-open probe catches it. |
| `snapshot_max_entries` | Trees above 200,000 entries are refused as `unknown`. | Memory and time per walk, paid by every walk of the item. |
| `snapshot_budget_seconds` | A big tree on a slow disk runs out of time during the walk. | A stuck walk holds its worker for longer before it gives up. |

Every key is part of the config hash, so changing one invalidates the plans
built before the change; the runner builds its plans at run time and takes the
hashes from the live files.

### 13.3 The recipe

The input is one JSON file: an array of rows, each with `id`, `path`,
`recovery` (`regenerable`, `recoverable` or `irrecoverable`), `backup`, `rule`
(a string or a list of tokens), `decision`, `decided_by` and `decided_utc`, and
optionally `bytes` (used only to balance the shards), `action` (`delete` or
`empty-dir-delete`), `catalog_id` and `evidence_state`. The owner reviews this
file; its SHA-256 is the frozen-list hash that binds every plan of the run.

This changes the approval model of section 12. There the owner confirms each
plan's `plan_sha256`; here the workers build their chunk plans at run time and
pass each plan's own hash to `Invoke-SafeDelete`, so no chunk hash is shown.
What the owner confirms is the list, its total and the SHA-256 of the decided
file (`Get-FileSha256`), passed as `-Frozen`; every chunk plan records it as
`frozen_list_sha256` and the final stage checks it. It also differs from the
sorted `id|path` convention of 12.2: here the frozen-list hash is the hash of
the file itself, so any edit of the file after the confirmation refuses the
run.

```powershell
. "<skill-dir>/scripts/run_batch.ps1"
$null = Import-MaintenanceConfig
$frozen = Get-FileSha256 -Path '<work-dir>/decided.json'
$run = Invoke-ShardedBatch -ItemsPath '<work-dir>/decided.json' -WorkDir '<work-dir>/batch' -ColdRoot '<cold-storage-root>' -Frozen $frozen -RunId '<run-id>' -Workers 8 -ChunkSize 500
$run.Refused
```

In a second terminal:

```powershell
. "<skill-dir>/scripts/batch_monitor.ps1"
$null = Import-MaintenanceConfig
Invoke-BatchMonitor -WorkDir '<work-dir>/batch' -IntervalSeconds 120
```

- The launcher refuses the whole run when the file's hash differs from
  `-Frozen`, when two ids differ only in case, when the work folder or the cold
  storage root is inside the skill folder (its files are part of the code hash),
  or when a lot or run id would exceed 64 characters.
- Rows that are not runnable are listed in `refused.json` and never planned:
  any `decision` other than exactly `approved`, a missing `decided_by` or
  `decided_utc`, an `evidence_state` other than `ok`, an action other than
  `delete` or `empty-dir-delete`, `quarantine` recovery (moves go through
  section 12.3), and an `irrecoverable` row without `irrecoverable-accepted` in
  its `rule` or without `-IrrecoverableConfirmedBy`. The runner never adds a
  token or a decision: owner acceptance tokens come only from the row.
- Rows are sorted by `bytes`, largest first, and dealt round-robin, so the
  largest items land in different shards and every item is in exactly one.
- Each worker is a separate `pwsh` process with its own run id
  `<run-id>-w<k>` and its own execution log under
  `<cold-storage-root>/maintenance/<run-id>-w<k>/`. The log stops a whole plan
  on any failure and is not safe for concurrent appends, so shards never share
  one.
- A worker cuts its shard into plans of at most `-ChunkSize` items (500 at
  most) with lots `w<k>-c<nnn>`. When the builder rejects one item, it is
  recorded as `plan-refused` and the plan is rebuilt without it; an error that
  names no item fails the chunk as `plan-build-failed`. A path already gone is
  recorded as `absent`.
- After a `failed` or `unknown` result, or a stop signalled by the log, the
  worker records its remaining items as `not-attempted` and ends as `stopped`;
  the other shards go on.
- `-Wait` makes the launcher wait for every worker and return their final
  markers in `Outcomes`; without it, use the monitor.

### 13.4 Files, monitoring and resuming

| File in the work folder | Content |
|---|---|
| `refused.json` | Rows refused before planning, with the reason. |
| `shard-w<k>.json` | The ids of shard `k`; the worker reads the rows from the decided file again, never from here. |
| `workers.json` | Run id, process id and planned count of each shard. |
| `results-w<k>.jsonl` | One line per item: status, reason, bytes, lot. |
| `done-w<k>.txt` | The ids of the items that shard removed. |
| `worker-w<k>.json` | `running` while it works, then `done`, `stopped` or `failed` with counters and the error. |
| `plans/` | The chunk plans, named `<run-id>-w<k>-c<nnn>.json`. |

The monitor prints one line per interval: free space of `config.drives`, and
per shard its state, removed over planned, refused and failed counts and CPU
seconds. A running shard whose counters and CPU did not move since the last
line shows as `STALLED`; a shard whose process is gone without a final marker
shows as `DEAD`. It ends with `ALL WORKERS ENDED`.

To resume, run `Invoke-ShardedBatch` again with the same decided file and work
folder: every id in any `done-w*.txt` is skipped and the rest is partitioned
again, so shard `k` of the new run is not the old shard `k`. A worker refuses
to start (`shard-log-stopped`) while the log of `<run-id>-w<k>` holds an open
attempt or a `failed` or `unknown` result. Check the real state first. An open
attempt can be closed with `Resolve-ExecutionLogAttempt`; a `failed` or
`unknown` result stays in that log for good, so the resumed run needs a new
`-RunId`. The done lists still apply under the new run id.

### 13.5 Lessons and pitfalls

- `New-CleanupPlan -Items` needs a plain array. Passing a
  `System.Collections.Generic.List` of ordered dictionaries wrapped in `@()`
  fails in PowerShell 7 with "Argument types do not match"; pass `.ToArray()`.
- `git_predicates.py delete --confirmed-closed` takes one path, which must be
  the same repository as `--repo`. A comma-separated list never matches, so run
  one `delete` per repository with its own confirmation. On Windows the process
  scan never sees working directories, so every local branch batch needs that
  confirmation.
- The cold storage root must have a restricted access list: a folder created
  under a drive root inherits read access for Users, and every git plan then
  fails with `cold-storage-unverified`. Create it with inheritance disabled
  (`references/projects.md`).
- The Docker, registry and scheduled task executors run in apply mode only with
  the plan hash the owner confirmed passed back as `-ExpectedPlanSha256`
  (`references/docker.md`).
- The in-use guard only sees files that a process holds open. A live agent tool
  (plugin cache, settings, sign-in and session state) reads its files and
  closes them, so deleting them passes the guard and breaks every running
  session. Those trees are `neverTouch` catalog entries
  (`references/catalog.md`, "Live agent tool state"); add one for any other tool
  that behaves like this.
- Owner overrides of a guard are hashed tokens in the item's `rule`:
  `secrets-accepted:<sha256>`, `devtree-accepted:<sha256>` and
  `gitdirs-accepted:<sha256>` from `Get-OwnerAcceptanceEvidence` shown to the
  owner, `irrecoverable-accepted` with `-IrrecoverableConfirmedBy`, and
  `owner-order` for branches. A repository root also needs a `backup` text
  (`repository-needs-backup`), and an owner-ordered branch on a remote whose PR
  lookup is unavailable needs `no-pr-lookup`.
- Windows Update cleanup through `cleanmgr /sagerun` frees much less than the
  size of `SoftwareDistribution\Download` suggests. Measure it by the
  free-space delta, never by the folder size.
- Stalls come from verification of huge trees, not from deletion. Split such a
  tree into its own item, give it its own shard if needed, and budget minutes
  per walk.

## 14. Parallel headless updates (`update-tools`)

`scripts/update_machine.py` implements the opt-in `update-tools` scope using
Python standard library only (`--check` dry-run by default, `--apply` after
owner confirmation). All subprocesses launch with `CREATE_NO_WINDOW` and
`DEVNULL` stdin, writing per-item logs and `run.json` (schema v1) under
`<AGENT_TEMP>/maintenance-updates/` (or `config.scratch_root`).

Optional keys under `config.update_tools` in `config/maintenance.json`:

| Key | Default | Effect |
|---|---|---|
| `workers` | `4` | Worker threads (`>= 3`). Lane 1 serializes Windows Installer operations (`winget`, `choco`, `uses_msi` targets) while Lanes 2 and 3 run concurrently. |
| `timeout_seconds` | `180` | Per-item subprocess timeout in seconds. |
| `global_timeout_seconds` | `1800` | Whole-run budget in seconds. |
| `delegate_user_scope` | `false` | When `true` and already running elevated, delegates user-scope `winget` items refused by admin context through a temporary `RunLevel Limited` task invoking `sys.executable --winget-worker` with strict ID validation and `finally` cleanup. Refused in non-elevated sessions. |
| `include_unknown_versions` | `false` | When `false`, skips `winget` entries whose installed version is `Unknown` or `< ...`. |
| `include_disabled_plugins` | `false` | When `false`, skips disabled Claude Code user plugins. |
| `allow_when_claude_running` | `false` | When `false`, marks Claude plugin updates `blocked-in-use` if a `claude` process is active. |
| `winget_force_portable` | `false` | When `true`, retries modified portable `winget` packages with `--force`. |
| `choco_retry_ignore_deps_on_kb_error` | `false` | When `false`, legacy `KB2919355`/`kb2919442` dependency errors are reported with a suggested command without bypassing dependencies. |
| `wsl_apt`, `wsl_update` | `false` | Opt-in toggles for WSL `apt-get upgrade` and `wsl --update`. |
| `self_exclude` | `[]` | Extra CLI names or Winget IDs skipped as `skipped-self-host` alongside detected ancestor host processes. |
| `local_targets` | `[]` | Structured per-machine targets (`npm-dir`, `pip-venv`, `github-release`, optional `uses_msi: true`). |
| `ai_memory_post_hook` | `[]` | Optional argument array run after `ai-memory upgrade`; failure marks the item `partial`. |
| `post_hooks` | `[]` | Optional argument arrays (`{"name", "when", "command", "report_only"}`) run after `--apply` (`when`: `always` or `git-skills-updated`; `report_only: true` logs non-zero exit as `warn` without failing exit code). |

Exit codes: `0` when all selected items succeeded or were intentionally skipped,
`2` on partial completion (any `requires-elevation`, `blocked-in-use`,
`msi-busy`, `partial`, `timeout`, `parse-error`, `parse-warning`, `failed`,
`failed-lock`, `not-covered`, or failed post-hook), and `1` on fatal config or
argument errors.
