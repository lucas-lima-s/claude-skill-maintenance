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
| `drives` | Phase 4 root-junk sweep, `Measure-Recovery` | The root-junk sweep is skipped; `Measure-Recovery` (read-only) measures every fixed volume. |
| `spillover_drive` | Phase 4 pagefile relocation, Phase 5 cache relocation, `organize` | Admin tiering / cache relocation to spillover is skipped entirely. |
| `cold_storage_root` | Phase 5 cache relocation, Phase 9 `cold-storage`, `organize`, branch bundles and worktree archives | Not in the example file: set it only in your local `config/maintenance.json`. When unset, `cold-storage` aborts with a clear message, the Phase 5 half that targets cold storage is skipped and no bundle or archive is written, so the deletions that need one are refused. |
| `scratch_root` | Phase 4 scratch sweep | The scratch-root cleanup step is skipped entirely. |
| `scratch_max_age_days` | Phase 4 scratch sweep | Defaults to `30`. |
| `repos` | Phase 1, Phase 3.1 | Falls through to `data/repos.json`, then dynamic discovery under `repos_root_env`; if all three are empty, `projects: not configured`. |
| `repos_root_env` | Phase 1, Phase 3.1 | Defaults to the literal name `SKILLS_REPOS_ROOT`. |
| `repos_clean_excludes` | `projects` step 4 (`git clean -nd` / `-fd` exclusions) | No extra excludes beyond the built-in list. |
| `target_branch` | `projects` sync target | `null` uses each repo's remote default branch (`origin/HEAD`). A literal name or a glob such as `release-*` (newest matching remote branch) also works. |
| `protected_branches` | `projects` merged-branch deletion | Defaults to `main`, `master`; these are never deleted even when merged. |
| `worktree_roots` | `worktrees` scope, `projects` step 9 | Only `.claude/worktrees/*` inside each repository is searched for orphan worktree folders. Each entry is an extra folder whose children are checked the same way. |
| `live_session_guard` | `projects`, `branches`, `worktrees` | Defaults to `{"window_seconds": 900}`. The guard blocks switches, pulls and deletions while a process or a recent write shows a live session; `window_seconds` is passed as `--window-seconds`. The guard itself cannot be turned off. |
| `docker_keep_images` | `docker` scope, image step | Empty: nothing is kept beyond the images that compose projects and containers reference. Each entry is an image reference (`name:tag` or digest) that is never offered for removal. |
| `stale_owner_days` | `appdata`, `report` | Defaults to `30`. An installed owner whose sentinel file was not written for this many days appears in the "installed owner, idle" band. Informational only: it never makes a folder a candidate. |
| `catalog_path` | `app-residue`, `report` | Defaults to `config/catalog.json`, the tracked catalog of generic cache and log locations. |
| `catalog_local_path` | `app-residue`, `report` | Defaults to `config/catalog.local.json`, the gitignored catalog for this machine; a missing file means no local entries. |
| `defrag_threshold_percent` | `optimize` scope | Defaults to `10`. A hard disk is defragmented only when the analysis shows more fragmentation than this. |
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
| `secrets_check_command` | Phase 3.2 | The command health check is skipped; 3.2 still reports plaintext `credentials.env*` residue. The command must print secret names only, never values (for example a vault CLI's `list` subcommand). |
| `tools` | Phase 13.2 | The configured-tool version-check loop is skipped entirely. |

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

## 4. External dependencies

- **Windows PowerShell / pwsh**: all native scopes (Phases 4 to 11, plus `docker` and `optimize`) run PowerShell.
- **`$SKILLS_PYTHON`**: `dedup_sha256.py` (SHA-256 dedup report) and, when `AGENT_WORKBENCH_ROOT` is set, the skill-root report.
- **Cloud-sync client running**: required for the `onedrive` scope (deletions of
  synced files must propagate to the cloud Recycle Bin while the client runs).
- No third-party cleaners. CCleaner and similar are **never** invoked or driven.

## 5. Scripts

| Script | Runtime | Purpose |
|---|---|---|
| `scripts/cleanup_helpers.ps1` | PowerShell | Entry point: safe-delete primitives, free-space delta report, root-junk sweep, empty-folder sweep, config loading. Dot-sources the five PowerShell modules below. Dot-source it, then call its functions. |
| `scripts/denycore.ps1` + `scripts/denycore.json` | PowerShell | The denial core (`Test-DenyPath`) and the tri-state path check (`Get-PathState`). The JSON lists what is never touched and the secret-shaped names. |
| `scripts/plan.ps1` | PowerShell | Hashed cleanup plans (`New-CleanupPlan`, `Test-CleanupPlan`, `Assert-PlanItemUnchanged`) that the delete helper checks. |
| `scripts/execution_log.ps1` | PowerShell | Per-item execution log (`New-ExecutionLog`, `Add-ExecutionLogEntry`, `Test-BatchShouldStop`, `Test-ExecutionLogComplete`); the delete and quarantine helpers take an optional `-ExecutionLog`. See `references/execution-log.md`. |
| `scripts/measure.ps1` | PowerShell | Allocated size, free-space samples and the contamination check. Read-only. |
| `scripts/quarantine.ps1` | PowerShell | Cross-volume move with an inventory, a JSONL receipt and `Restore-Quarantine`. |
| `scripts/git_predicates.py` | `$SKILLS_PYTHON` | Branch classification, bundle-first deletion, orphan worktrees, unpublished commits and the live-session guard. Every command is a dry run until `--apply`. |
| `scripts/owner.py` | `$SKILLS_PYTHON` | The pure residue classifier (`classify_residue`) fed with collected facts. Touches no disk. |
| `scripts/catalog.py` | `$SKILLS_PYTHON` | Loads, validates and matches the cache and log catalog. |
| `scripts/report.py` | `$SKILLS_PYTHON` | Renders and diffs the `report` output; writes only inside its output directory. |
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
   `Windows\Installer`, `Package Cache`, `WindowsApps`, secret-shaped names,
   live links on the path, names with a trailing dot or space) lives in
   `scripts/denycore.json` and the code, and no config key can remove an entry.
   `config.protected_paths` and `config.protected_patterns` add protections on
   top of it and of the technical baseline; an unconfigured install keeps the
   whole denial core and no destructive scope guesses its way around it.
7. **Registry/BCD**: detection is report-only. A key is removed only under the
   R rule, one key at a time, after its own `reg export` (`bcdedit /export` for
   BCD). Never system, driver or runtime keys; never ask for elevation or take
   ownership to get past an access error.
8. **Git is never destructive by default**: no `git clean`, no `git gc`, no
   `git reflog expire`, no `git remote prune`, no worktree changes; only
   branches proven merged are deleted, after a verified bundle and the R rule.
   There is one exception, in these exact words (the same in `SKILL.md` and `README.md`):

   git branch -D is allowed only in the squash-merge section of projects.md, after a verified git bundle, rules 1 to 3 and the R rule.

9. **Links are removed as links**: `[IO.Directory]::Delete(path, $false)` for
   a directory symlink or junction, never a recursive delete.
10. **No scope runs without being named**: a bare `/maintenance` lists the
    scopes and asks.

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
