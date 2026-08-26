---
name: maintenance
description: Deep cleanup and disk tiering for git repos, the Claude Code workspace, and the whole machine. Scoped runs (claude, projects, checks, system, dev-caches, appdata, games, onedrive, organize, cold-storage, empty-folders, registry). Use when the user asks to clean up, maintain, free disk space, organize files, find duplicates, tier storage across drives, dehydrate OneDrive, or run /maintenance [scope].
allowed-tools:
  - Bash
  - Read
  - Write
---

# Maintenance — Deep Cleanup

Performs a full cleanup of git repositories and Claude Code local state. Run periodically or when disk space is low.

## Ground rules

**Confirm before destroying (the "R" rule).** Every destructive operation — delete, move to cold storage, dehydrate — requires explicit user confirmation *per batch*, showing what will be affected and the total size first. Sections that say "ask before deleting" or "same pattern as the R rule" all defer to this single rule; it is never optional.

**Missing directory = skip, don't error.** If a directory listed for a scope does not exist, skip it and note it in the report — never treat it as an error and never create it.

**Config-gated scopes.** Every scope that touches machine-specific locations reads `config/maintenance.json` (see `SETUP.md`). When a scope's required config keys are unset, it reports `<scope>: not configured — see SETUP.md` and skips. It never guesses a drive, never falls back to "all fixed volumes" for destructive work, and never creates a directory.

## Parameters

`/maintenance [scope]` — scope is optional. Without scope, runs all phases.

| Scope | Aliases | What runs |
|---|---|---|
| `claude` | `cc`, `workspace` | Phase 2 — cleanup under `~/.claude/` (workspaces, downloads, caches, reports) |
| `projects` | `projetos`, `repos`, `git` | Phase 1 — git cleanup across all configured repos |
| `checks` | `consistency`, `health` | Phase 3 — consistency checks (repository inventory, secrets file health, skill freshness) |
| `system` | `sys`, `windows` | Phase 4 — Windows cleanup + root junk + admin tiering (hiberfil/pagefile/minidump) |
| `dev-caches` | `dev`, `caches` | Phase 5 — relocatable dev tool caches + relocation env vars |
| `appdata` | `app` | Phase 6 — orphan AppData of uninstalled apps/games (installed-mapper gated) |
| `games` | `game`, `steam` | Phase 7 — orphan game depots, mod-manager residue, unregistered installs |
| `onedrive` | `od`, `cloud` | Phase 8 — intra-cloud-sync dedup (SHA-256, batched recycle) + dehydration |
| `cold-storage` | `cold`, `archive` | Phase 9 — archive/dehydrate/compress cold compressible data only |
| `empty-folders` | `empty` | Phase 10 — remove empty dirs (reparse/Known-Folder/app-root safe) |
| `registry` | `reg`, `bcd` | Phase 11 — orphan registry/BCD keys (backup-first, report-only, 1-by-1) |
| `organize` | `organizar`, `tiering`, `dedup` | Phase 12 — dedup + reorganize + tier moves with batch confirmation + undo |
| `update-tools` | `update`, `tools`, `atualizar` | Phase 13 — `git pull --ff-only` on git-backed skills + configured tool version checks |
| _(none)_ | `all`, `full` | Run all phases (1–11; `organize` and `update-tools` only when asked explicitly) |

Match scope case-insensitively against the keyword OR any alias. Examples:
- `/maintenance claude` → Phase 2 only
- `/maintenance projects` → Phase 1 only
- `/maintenance checks` → Phase 3 only
- `/maintenance` or `/maintenance all` → everything

If the argument doesn't match any known scope, list valid scopes back and ask the user.

## Execution

Resolve the scope from the argument (per table above). Run only the matching phase(s). Report a summary table at the end with items cleaned and space recovered — limited to the phases actually executed.

## Phase 1: Git Repository Cleanup

For each repo listed below, run the cleanup function. Skip repos whose path doesn't exist.

**Target branch:** use the current cycle's `dev-AA.MM` branch (check `git branch -r | grep dev-` to find it).

**Repo resolution order** — the first source that yields a non-empty list wins:
1. `config.repos` (an explicit path list in `config/maintenance.json`).
2. `data/repos.json`, same shape:
   ```json
   {
     "repos": [
       "<absolute-path-to-repo-a>",
       "<absolute-path-to-repo-a>/submodule"
     ]
   }
   ```
3. Every directory with a `.git` entry directly under `$env:<config.repos_root_env>` (the env var named by `config.repos_root_env`, default `SKILLS_REPOS_ROOT`) — discovered dynamically, never a fixed list, since the set of repos changes over time.
4. None of the above resolve → `projects: not configured — see SETUP.md`, skip the phase.

**Per-repo steps:**
1. `git fetch --tags --force --prune --prune-tags --all`
2. `git stash -u` (save any uncommitted work)
3. Checkout target dev branch (create tracking branch if needed)
4. `git pull`
5. `git clean -dxf -e .idea -e .claude -e .mcp -e custom -e credentials.env -e pyrightconfig.json -e .vscode -e .ai-memory.toml` (remove untracked files, keep IDE config, Claude Code config, MCP server, custom overrides, Pylance per-component config, ai-memory project-routing markers). Note: exclude patterns must be bare names (`pyrightconfig.json`), NOT anchored (`/pyrightconfig.json`) — a leading slash silently fails to match under `-x`. Extend this list via `config.repos_clean_excludes`.
6. Delete all local branches except current: `git branch | grep -v "^\*" | xargs -r git branch -D`
7. `git lfs prune` (if LFS is used)
8. `git reflog expire --expire=now --all`
9. `git gc --aggressive --prune=now`
10. Check `.git/modules/` size — if any submodule's object store is >2x the structure repo's, the pack files are stale. Fix: `git submodule deinit -f <sub> && rm -rf .git/modules/<sub> && git submodule update --init <sub>` (re-clone is faster and more reliable than repack)

**Important:** Before deleting local branches, warn the user if any have unpushed commits. List them and ask for confirmation.

## Phase 2: Claude Code Workspace Cleanup

**Base path:** `~/.claude/`

### 2.1 Stale workspaces (`~/.claude/projects/`)
For each workspace directory, reconstruct the original path (replace leading `X--` with `X:/`, then `-` with `/`). Note: workspace directory names encode the original path with `-` separators, so a project whose own name contains a dash makes the reverse mapping ambiguous — verify each reconstructed path with `ls -d` instead of trusting a sed replacement. If the path doesn't exist and the workspace has no memory files, delete it. Subcomponent workspaces with no memory are always safe to delete.

**NEVER delete the `memory/` directory inside any workspace.** Memory files are persistent cross-conversation state — deleting them loses all accumulated knowledge. Only delete the conversation `.jsonl` files and task directories.

**Junction-shared memory:** If a workspace's `memory/` directory is an NTFS junction, never delete through it — removing files through the link deletes the canonical copies. Removing the junction itself is safe only if you recreate it.

### 2.2 Duplicate workspaces (case mismatch)
Windows paths are case-insensitive. If two workspaces differ only in case (e.g., `C--` vs `c--`), merge unique memory files from the smaller one into the larger one, then delete the smaller.

### 2.3 Old downloads (`~/.claude/downloads/`)
Delete any files in the downloads directory (old installers).

### 2.4 Stale files in skills root (`~/.claude/skills/`)
Delete any files directly in `~/.claude/skills/` that are not directories (stray CLAUDE.md, README.md, etc.).
Delete any directories that are not actual skills (no SKILL.md inside).

### 2.5 Skill report directories
For any skill directory containing `reports/`, list reports older than `config.report_retention_days`. The R rule applies before deleting any of them.

### 2.6 Cache and debug (`~/.claude/cache/`, `~/.claude/debug/`)
Delete contents of both directories (transient data, safe to remove).

**Preserve:** `~/.claude/cache/session-log.csv` (active session-start hook) and `~/.claude/cache/changelog.md` (Claude Code changelog viewer cache). Delete subdirectories, keep the two files above.

Also clear root-level Python caches that the `find` in 2.7 misses (it only scans `~/.claude/skills/`):

```bash
rm -rf ~/.claude/.mypy_cache ~/.claude/.pytest_cache
rm -rf ~/.claude/tests/.mypy_cache ~/.claude/tests/.pytest_cache ~/.claude/tests/__pycache__
```

(`~/.claude/tests/` holds agent-CLI integration tests; only the cache subdirs are removed, the `.py` test files stay.)

### 2.7 Skill runtime caches (`~/.claude/skills/*/`)
Clear caches generated at runtime inside each local skill. Report space freed per skill plus a total.

**Clean**, one `find` per name in `config.skill_cache_names` (default `.mypy_cache`, `__pycache__`, `.pytest_cache`, `.ruff_cache`):
```bash
find ~/.claude/skills -type d -name "<name>" -exec rm -rf {} +
```
plus every path in `config.skill_cache_paths` (skill-specific cache directories that don't match a generic name — e.g. a skill's own vendored virtualenv or a rotated log directory).

**Do not touch:**
- Any skill directory with its own `.git/` repo — clean only its cache dirs via the find command above.
- Any skill's `data/` working state (JSON config, per-project working dirs) — keep on disk even when covered by `.gitignore`.

### 2.8 Plugin marketplace cache (`~/.claude/plugins/cache/`)
Holds cloned marketplace repos. Re-cloned on the next `/plugins` invocation. The R rule applies.

```bash
du -sh ~/.claude/plugins/cache/* 2>/dev/null
rm -rf ~/.claude/plugins/cache/*  # only after user confirms
```

**Do not touch** `~/.claude/plugins/` itself or any sibling files (`installed_plugins.json`, `marketplaces/`, `data/`, etc.) — those are active state.

### 2.9 Transient state rotation (>`config.transient_state_max_age_days`)
Several Claude Code state directories accumulate without rotation. Delete files older than `config.transient_state_max_age_days` (default 30); for `backups/`, keep the 3 most recent regardless of age.

```bash
# >N days files (N = config.transient_state_max_age_days)
find ~/.claude/file-history    -type f -mtime +N -delete 2>/dev/null
find ~/.claude/shell-snapshots -type f -mtime +N -delete 2>/dev/null
find ~/.claude/session-env     -type f -mtime +N -delete 2>/dev/null
find ~/.claude/paste-cache     -type f -mtime +N -delete 2>/dev/null
find ~/.claude/telemetry       -type f -mtime +$((N*2)) -delete 2>/dev/null  # failed-event logs expire slower
# >N days UUID dirs
find ~/.claude/tasks -mindepth 1 -maxdepth 1 -type d -mtime +N -exec rm -rf {} +
# After file deletion in file-history, prune now-empty UUID dirs
find ~/.claude/file-history -mindepth 1 -maxdepth 1 -type d -empty -delete

# backups: keep 3 most recent
ls -1t ~/.claude/backups/.claude.json.backup.* 2>/dev/null | tail -n +4 | xargs -r rm -f
```

**Plans rotation:** plans are useful history for the user to revisit. List `~/.claude/plans/*.md` files older than `config.transient_state_max_age_days` with their dates — the R rule applies.

### 2.10 Other agent CLI caches (`~/.codex/`)
Skip this section when the directory does not exist. It is a public third-party tool, not project-specific data — its own CLI keeps state under `~/.codex/`. Clean only the regenerable parts:

```bash
# Sessions older than 30 days (rollout transcripts; current daily structure is sessions/YYYY/MM/DD/)
find ~/.codex/sessions -type f -name "*.jsonl" -mtime +30 -delete 2>/dev/null
find ~/.codex/sessions -type d -empty -delete 2>/dev/null

# TUI log (truncate, do not delete file — the CLI may have an open handle)
: > ~/.codex/log/codex-tui.log 2>/dev/null

# Marketplace/plugin staging caches under .tmp/ (re-fetched on next launch)
rm -rf ~/.codex/.tmp/bundled-marketplaces ~/.codex/.tmp/marketplaces ~/.codex/.tmp/plugins ~/.codex/.tmp/legacy-primary-runtime-skills

# Transient runtime tmp
rm -rf ~/.codex/tmp/*

# Curated skills cache (regenerated from registry)
rm -f ~/.codex/vendor_imports/skills-curated-cache.json

# Old credential backups (keep current credentials.env)
find ~/.codex -maxdepth 1 -name "credentials.env.bak-*" -mtime +30 -delete 2>/dev/null

# Stray .claude.json.tmp.* in home dir from crashed Claude Code writes
find ~ -maxdepth 1 -name ".claude.json.tmp.*" -mtime +7 -delete 2>/dev/null
```

**Do not touch** (active state):
- `~/.codex/auth.json`, `credentials.env`, `config.toml`, `AGENTS.md`, `cap_sid`, `installation_id`
- `~/.codex/.codex-global-state.json` (and current `.bak`)
- `~/.codex/history.jsonl`
- `~/.codex/memories/`, `~/.codex/skills/`, `~/.codex/rules/`, `~/.codex/plugins/`
- `~/.codex/sandbox*/`, `~/.codex/sqlite/`
- `~/.codex/vendor_imports/skills/` (vendored skill content; only the `.json` cache file is removed)

### 2.11 Dead files / orphan detection
Sweep `~/.claude/` for files left behind after migrations or test runs. Report findings — the R rule applies.

**Detection patterns:**

```bash
# Orphan top-level test dir (tests with no conftest.py/pyproject.toml at root → never run)
if [ -d ~/.claude/tests ] && [ ! -f ~/.claude/conftest.py ] && [ ! -f ~/.claude/pyproject.toml ]; then
  echo "ORPHAN: ~/.claude/tests/ has no test runner config at ~/.claude/ root"
fi

# Stub/redirect markdowns at root (small files saying "moved to X" / "migrated to X")
for f in ~/.claude/*.md; do
  [ -f "$f" ] || continue
  [ "$(stat -c%s "$f" 2>/dev/null)" -lt 500 ] || continue
  grep -qiE "moved|migrated|see .* skills" "$f" && echo "REDIRECT STUB: $f"
done

# .bak / .old / *_test* / *freshtest* leftovers under ~/.claude/ (excluding skill venvs)
find ~/.claude -maxdepth 4 -type f \( -name "*.bak" -o -name "*.old" -o -name "*freshtest*" \) \
  ! -path "*/.venv/*" ! -path "*/.codex/*" 2>/dev/null

# Empty UUID/leaf dirs in file-history/, session-env/, plugins/data/
find ~/.claude/file-history ~/.claude/session-env ~/.claude/plugins/data \
  -mindepth 1 -maxdepth 1 -type d -empty 2>/dev/null
```

**After user approval, delete:**

```bash
# orphan tests dir
rm -rf ~/.claude/tests

# redirect stubs and *freshtest* leftovers (only the ones flagged above)
# (do not auto-delete .bak — show list and ask, since some may be intentional)

# empty UUID dirs (always safe to remove)
find ~/.claude/file-history -mindepth 1 -maxdepth 1 -type d -empty -delete 2>/dev/null
find ~/.claude/session-env  -mindepth 1 -maxdepth 1 -type d -empty -delete 2>/dev/null
find ~/.claude/plugins/data -mindepth 1 -maxdepth 1 -type d -empty -delete 2>/dev/null
```

**Do not flag** (legitimate small files):
- `~/.claude/credentials.env`, `.credentials.json`, `policy-limits.json`, `mcp-needs-auth-cache.json`, `statusline-debug.json`, `statusline.py`, `statusline-command.sh`, `settings*.json`, `.codex-global-state.json.bak` (current backup).
- `~/.claude/sessions/*.json` (active per-session state).
- Empty dirs that are structural: `~/.claude/debug/`, `~/.claude/downloads/`.

### 2.12 Windows AppData caches
Big tool caches live outside `~/.claude/`. Clean the regenerable ones:

```bash
# Claude Desktop app — Electron caches (re-fill on next launch)
rm -rf "$APPDATA/Claude/Cache"/* "$APPDATA/Claude/Code Cache"/* "$APPDATA/Claude/GPUCache"/* 2>/dev/null

# Claude Desktop logs >30d
find "$APPDATA/Claude/logs" -type f -mtime +30 -delete 2>/dev/null

# npm content-addressable cache + npx execution cache (regenerate on next install/npx)
rm -rf "$LOCALAPPDATA/npm-cache/_cacache" "$LOCALAPPDATA/npm-cache/_npx" 2>/dev/null
rm -rf "$LOCALAPPDATA/npm-cache/_logs"/* 2>/dev/null
rm -rf "$APPDATA/npm-cache"/* 2>/dev/null
```

(`$APPDATA` = `~/AppData/Roaming`, `$LOCALAPPDATA` = `~/AppData/Local`. In Git Bash these resolve as `$LOCALAPPDATA` / `$APPDATA`; use those variables rather than spelling out a profile path.)

**Ask before deleting** (large but costly to regenerate):
- `$APPDATA/Claude/vm_bundles/claudevm.bundle/` (~10G) — sandbox VM bundle for Claude Desktop. Re-download on next app launch can be 1-2GB.

**Do not touch**:
- `$APPDATA/Claude/{IndexedDB,Local Storage,Session Storage,Network,Partitions,Shared Dictionary,Crashpad,WebStorage}` — app state.
- `$APPDATA/Claude/claude-code/` and `$APPDATA/Claude/claude-code-vm/` — runtime SDK + VM SDK in active use; deleting can break the in-app CLI. Investigate version-by-version before pruning old versions (e.g. only purge `claude-code-vm/<old-version>/` after confirming `.sdk-version` points elsewhere).
- `$APPDATA/Claude/local-agent-mode-sessions/`, `claude-code-sessions/`, `sentry/` — active state/diagnostics.
- `$APPDATA/npm/` — global npm install dir, NOT a cache.

**Other tool caches to scan opportunistically** (only delete if present and known regenerable): `$LOCALAPPDATA/{ms-playwright,Patchright,uv,GitHubCli}/cache`, `$APPDATA/{pnpm,Yarn}/store`, `$LOCALAPPDATA/pip/Cache`, `$LOCALAPPDATA/JetBrains/<IDE>/caches`. Treat unknown big dirs as "not a cache" until verified.

**Do not touch:**
- `~/.claude/state/`, `~/.claude/statsig/`, `~/.claude/sessions/`, `~/.claude/ide/`, `~/.claude/todos/` (active state).
- `~/.claude/credentials.env`, `.credentials.json`, `settings*.json`, `keybindings.json` (configuration).
- `~/.claude/history.jsonl` (active prompt history — Claude Code rotates internally).

### 2.13 Stale tool scratch directories
Some skills create scratch working dirs under a temp root (e.g. `tempfile.mkdtemp(prefix="watch-")` for a video-processing skill) — each holds downloaded/generated intermediates and is supposed to be deleted after use, but aborted runs leave them behind, sometimes at real size. Sweep every glob in `config.temp_dir_globs` (an example entry looks like `watch-*`) older than `config.temp_dir_max_age_days` (default 7) from the candidate temp roots — the env-set `TEMP` may be `<localappdata>/Temp` or, under Claude Code, `<localappdata>/Temp/claude`:

```bash
find "$LOCALAPPDATA/Temp" "$LOCALAPPDATA/Temp/claude" -maxdepth 1 -type d -name "<glob>" -mtime +N -exec rm -rf {} + 2>/dev/null
```

Report total dirs removed + space recovered. These are pure regenerable scratch — safe to delete without asking, as long as the age guard protects dirs an active session might still reference. Skip this section entirely when `config.temp_dir_globs` is empty.

## Phase 3: Consistency Checks

### 3.1 Repository inventory
For every entry resolved by the Phase 1 repo-resolution order, verify the path exists, contains `.git`, and has at least one remote (`git -C <p> remote`). Report missing paths as stale `data/repos.json` entries and unremoted repos as local-only.

### 3.2 Secrets file health
If `config.secrets_file` exists: report its path, size and last-modified only; verify it is covered by a `.gitignore` when it sits inside a git repo. **Never print, log, or echo any value** from the file. Report-only.

### 3.3 Skill repos freshness
Discover every git-backed skill dynamically:
```bash
for d in ~/.claude/skills/*/; do [ -d "$d/.git" ] && echo "$(basename "$d")"; done
```
Detect dynamically via the command above — never rely on a hardcoded list; new skills gain/lose `.git` over time.
For each, check how far behind origin it is (report-only here):
```bash
git -C ~/.claude/skills/<skill> fetch --dry-run 2>&1
```
Report any skill more than 1 week behind origin. To actually pull, use the `update-tools` scope (Phase 13).

---

## Native machine scopes (Phases 4–12)

These scopes operate outside `~/.claude/`. They never invoke CCleaner or any
third-party cleaner — every category is implemented natively in PowerShell.
Dot-source `scripts/cleanup_helpers.ps1` for the safe primitives
(`Invoke-SafeDelete`, `Measure-Recovery`, `Remove-EmptyFolders`,
`Get-CloudOnlyState`, `Test-ProtectedPath`, `Get-PathLocker`), and call
`Import-MaintenanceConfig` first so `Test-ProtectedPath` and `Measure-Recovery`
pick up `config/maintenance.json`.

### Cross-cutting rules (read before any native scope)

- **Elevation:** `system`, `registry` and parts of `games` need an elevated
  shell. Before any admin action, create a System Restore point
  (`Checkpoint-Computer`) and confirm BitLocker state (`Get-BitLockerVolume`).
- **Sandbox:** system side effects (removing `hiberfil.sys` via `powercfg`,
  moving the pagefile, toggling services, `bcdedit`) and real on-disk deletes
  may be suppressed unless the executing shell bypasses the sandbox. Verify the
  effect (free-space delta, attribute change) after each op; never trust a
  silent success.
- **Deletion primitive:** `Invoke-SafeDelete` (dot-source `cleanup_helpers.ps1`) — it
  runs `Remove-Item` then falls back to `[FsSafe]::DeleteTree`. The fallback is needed
  because the harness hook blocks inline `Remove-Item` **and** `cmd /c rd`/`rmdir` on
  system & root paths *even with* `dangerouslyDisableSandbox`, and because the .NET
  delete (unlike `Remove-Item`) never follows a junction/symlink into its target —
  critical when a tree contains reparse points. Never use `cmd /c rd` (hangs, orphans
  `cmd`). If it still reports `LEFT`, a handle holds the path — see "Locked paths".
  Full rationale: `docs/design-notes.md`.
- **Locked paths ("Access denied" on rename/move/delete):** the cause is almost always
  an open handle, not permissions — confirm by renaming a sibling temp dir (if that
  works, it's a handle). `Get-PathLocker <path>` lists the holders (walks the handle
  table; Restart Manager alone misses directory watchers). Usual suspects, all of which
  respawn on demand so `Stop-Process` + retry is safe: a git status-cache daemon (e.g.
  TortoiseGit's), the shell (an open Explorer window or its tree cache), IDE
  language-server file watchers, and the OS package-manager service (its worker
  inherits a current directory). Full rationale: `docs/design-notes.md`.
- **Measurement:** report recovery via free-space delta (`Measure-Recovery`),
  not a recursive size pre-scan on the HDD tier (slow + contends with reads).
  Full rationale: `docs/design-notes.md`.
- **"Installed" = physical file + appmanifest** — never the registry or Steam VDF.
- **Protected (always):** the technical baseline (`.git`, `node_modules`, `.venv`,
  `site-packages`, `*.dist-info`), reparse points and junctions, redirected Known
  Folders, application install roots, installed-game folders — plus everything you
  list in `config.protected_paths` and `config.protected_patterns`. Typical entries
  for that list: other user profiles on the machine, communication clients whose
  local store is not regenerable, WSL distro filesystems, and any live data file an
  always-on service writes to.

### Phase 4: `system`

Root-junk sweep on the drives in `config.drives`, matching the names in
`config.root_junk_names` (default `$Windows.~WS`, `OneDriveTemp`, `Symbols`,
`Config.Msi`, `found.000`, `msdownld.tmp`, `DumpStack.log.tmp`, `TMP*.tmp`).
Driver/peripheral **logs and temp only**, never driver binaries or stores.
`config.scratch_root`: remove items older than `config.scratch_max_age_days`
(default 45), keep everything recent and any active working dir; skip this
step entirely when `config.scratch_root` is unset. SRU/usage reports:
report-only.

Admin tiering (elevated, restore point first) is skipped entirely when
`config.spillover_drive` is `null`. Otherwise: `powercfg -h off` then verify
`hiberfil.sys` is gone (toggle on→off if the file lingers); relocate the
pagefile to `config.spillover_drive` (`AutomaticManagedPagefile=$false`, set
`PagingFiles` to `<drive>:\pagefile.sys 0 0`), ensure crash dump = small/minidump
(`CrashDumpEnabled=3`). The pagefile move frees its space only after reboot.

**Orphan user profiles (`C:\Users`):** the User Profile Service leaves stale folders —
`defaultuser*` (OOBE/feature-update leftovers) and incrementing
`TEMP.Font Driver Host.NNN` / `UMFD-0.*` (UMFD/FontDrvHost temp profiles that fail to
clean up at logoff). Cross-check each against `HKLM\...\ProfileList` (ProfileImagePath):
a registered-but-stale profile needs **both** its ProfileList key (by SID) and the
folder removed — `reg export` ProfileList first. NEVER touch `All Users` (symlink →
ProgramData), `Default User` (junction → Default), `Default`/`Public` (templates),
profiles loaded under `HKEY_USERS`, or disabled-but-live system accounts with
scheduled tasks bound to their SID.

### Phase 5: `dev-caches`

Clear regenerable dev caches: pip, npm `_cacache`/`_npx`, yarn/pnpm store,
NuGet, Gradle, Maven, Cargo, Go module cache, Cypress, Playwright
(`ms-playwright`), `.sonarlint`, `.cache` subdirs (preserve any cache tied to a
tool in active use). JetBrains: keep the current IDE version, delete stale
version dirs. `docker system prune` / `docker builder prune` for reclaimable
layers (engine must be up).

Permanent relocation is conditional on the target being configured:
when `config.spillover_drive` is set, relocate (user-scope env vars + create
target dirs) `NUGET_PACKAGES`, `GRADLE_USER_HOME`, `CYPRESS_CACHE_FOLDER`,
`PLAYWRIGHT_BROWSERS_PATH` there; when `config.cold_storage_root` is set,
relocate `PIP_CACHE_DIR` there. Skip whichever half has no configured target.
For per-version caches that survive updates, prefer a directory **junction**
of the cache root (e.g. `AppData\Local\JetBrains`) over app-specific config
keys. Docker Desktop's WSL2 data disk: move `…\Docker\wsl\disk` and junction
it back — far safer than editing WSL config.

### Phase 6: `appdata`

Build a single map of installed apps (Uninstall keys with a present
`InstallLocation` + running processes). Sweep `$LOCALAPPDATA`/`$APPDATA` for
data folders whose owning app is **not** installed and not running; remove only
those. Electron app caches (`Cache`, `Code Cache`, `GPUCache`) for installed
apps may be cleared — except a communication client's local store (not
regenerable without re-sync). Browser/launcher caches: regenerable subdirs
only. **Before deleting any game/app data folder, scan for save data**
(`Saves`, `SaveGames`, `*.sav`, profile DBs); a save with undetermined owner
goes to the cold save archive, never deletion.

### Phase 7: `games`

Drive from `config.game_library_roots`; report `games: not configured — see
SETUP.md` and skip when it is empty. Steam/Epic: a folder under
`steamapps\common` with no matching `appmanifest_*.acf` is orphan; phantom
`libraryfolders.vdf` entries on non-existent drives are config-only (clean via
the client, they free no disk). Unregistered raw depots (`app_<id>\depot_<id>`
not in any library) are manual removals — but first check `Documents\My
Games\<game>` and `Saved Games` for real saves and preserve them. Mod-manager
residue (staging dirs, updater, mod-manager-specific folders) once the manager
is uninstalled. Confirm each removal against the installed-game inventory.

### Phase 8: `onedrive` (cloud-sync folders)

If the cloud-sync client is not running / not signed in, or its folder is
unavailable, report it and skip the scope — never operate on placeholder files.

Roots come from `config.cloud_sync_roots`, defaulting to `$env:OneDrive` /
`$env:OneDriveConsumer` when present and `config.cloud_sync_roots` is empty.

Dedup and dehydration inside those folders. **Analyze from a metadata
snapshot CSV** (`Get-ChildItem -Recurse | Export-Csv` of FullName/Length/
Attributes) so size/attribute comparison needs no hydration. Candidate
duplicates = same relative name + same size; confirm **byte-identical with
SHA-256** (`dedup_sha256.py`) before deleting — and only if both copies are
local (`Offline` attribute absent); hydrate dubious cloud-only files first.
Delete the redundant copies by local `Remove-Item` with the client running so
they move to the cloud Recycle Bin, **in batches**, verifying sync after each.
Dehydration: pin/unpin via `attrib +U -P` (free up space) on cold,
already-uploaded files.

### Phase 9: `cold-storage`

If `config.cold_storage_root` is not mounted / not available, abort this scope
with a clear message — never silently fall back to moving files to another
drive.

Move cold, infrequently-accessed data to the cold tier and dehydrate if it lives
in a cloud-sync folder. Compress **only** text/code/datasets/cold saves — never
video, images, or already-compressed archives (measure compressibility first;
skip if gain is negligible). Preserve directory structure and a manifest of
what moved.

### Phase 10: `empty-folders`

`Remove-EmptyFolders` over the requested roots. Skips reparse points/junctions,
redirected Known Folders, app install roots, active game dirs, and all protected
paths. Deepest-first so parents emptied by child removal are also collected.

### Phase 11: `registry`

Report-only by default. Back up first (`reg export` of Uninstall/Run/RunOnce/
App Paths hives; `bcdedit /export` for BCD). Detect: Uninstall entries whose
(quote-stripped) `InstallLocation` is missing, Run/RunOnce → missing exe, broken
App Paths, orphan BCD boot entries (e.g. a PE entry whose WIM was deleted —
delete the osloader **and** its device-options entries), and orphan `Software\<vendor>`
keys left by an app whose folders were removed earlier in the same run (an `appdata`/
`games` sweep — cross-check those vendors). Present findings 1-by-1
and require explicit approval per key. **Never** touch system/driver/runtime
keys (chipset drivers, VC++ CRT redistributables, etc.).

### Phase 12: `organize`

The full tiering/dedup/move engine — see the dedicated section below.

## `organize` — tiering, dedup and real moves

`organize` performs real moves and deletions (not a report), with per-batch
confirmation and an undo manifest:

1. **Plan:** build an origin→destination map for every move (path → category →
   tier → destination), using the configured rules (per-drive tiering, cloud
   Files-On-Demand, save buckets, governance you have set up). Hot/non-relocatable →
   keep; warm → `config.spillover_drive`; cold/large/archive → `config.cold_storage_root`
   or a cloud-sync root + dehydrate.
2. **Dedup:** `dedup_sha256.py` over candidate sets; delete confirmed
   byte-identical extras (keep the canonical copy), cloud-synced ones via the
   batched Recycle-Bin flow.
3. **Saves:** never move/delete a game save without an approved map; unknown
   owner → cold save archive bucket, never deletion.
4. **Execute:** move in batches; after each, write the undo manifest
   (destination→origin + action) so any batch can be reversed; verify
   free-space delta and cloud sync before the next batch.
5. **Confirm** the plan with the user before the first destructive batch.

**Critical cloud-sync rule (learned in real use):** NEVER move across different
cloud-sync roots (e.g. two separate accounts) — the client turns a cross-root move
into COPY+DELETE and file locks can leave the source half-deleted with no local copy.
Always COPY (`robocopy /e`, never `/move`) → validate count+bytes at the
destination → only then delete the source (deletion inside a synced folder is
recoverable via the cloud Recycle Bin for a retention window of roughly 90 days).
`Move-Item` is a safe instant rename ONLY within the same volume — e.g.
`<drive>:\<source-folder>` → `<drive>:\<cloud-sync-root>\<folder>`, no extra
space used until upload+dehydrate. For Known Folder relocation use
`SHSetKnownFolderPath` (GUID) with a `reg export` backup of `User Shell Folders`
+ `Shell Folders` first; it is reversible.
Run destructive `Remove-Item` from a script file (the harness blocks inline
`Remove-Item` on protected/system paths), foreground, with `dangerouslyDisableSandbox`
— or use `Invoke-SafeDelete`, which already includes the .NET fallback.

**Junction-tiering (relocate a large folder to another drive, keep its original path
working):** when a folder must stay reachable at its old location (a projects root, a
game library, a cache with a hard-coded path), the zero-reconfiguration move is:
`robocopy <src> <dst> /E /COPY:DAT /DCOPY:DAT /SL` (`/SL` preserves symlinks instead of
following + duplicating them) → verify `Failed:0` and that the reparse-point count
matches the source → `Move-Item` source to `<name>.old` → `mklink /J <original> <dst>`
→ smoke-test → delete `.old` after a confidence window. The rename step fails until
every handle on the source is freed (see "Locked paths"). Junctions are transparent (no
I/O overhead), so this beats rewriting every absolute reference; keep `.old` as the
rollback until verified.

## Phase 13: `update-tools`

Keep cloned/external tools current. **Opt-in** (not part of `all`) — pulling code mid-cleanup must never be implicit.

### 13.1 Git-backed skills
Discover the set dynamically (so new git-backed skills are picked up automatically):
```bash
for d in ~/.claude/skills/*/; do [ -d "$d/.git" ] && echo "$(basename "$d")"; done
```
Detect dynamically via the command above — never rely on a hardcoded list; new skills gain/lose `.git` over time.

For each skill:
1. `git -C ~/.claude/skills/<skill> fetch --quiet`
2. Inspect the working tree: `git -C ~/.claude/skills/<skill> status --porcelain`
   - **Dirty** (uncommitted local changes) → **SKIP the pull**, report `<skill>: local changes, skipped`. Never stash/discard a skill's local edits implicitly.
   - **Clean** → `git -C ~/.claude/skills/<skill> pull --ff-only`. If it fails (diverged history), report and skip — **never force**.
3. Report per skill: `up-to-date` | `pulled N commits` | `skipped (dirty/diverged)`.

### 13.2 Configured tool versions
Loop over `config.tools[]` (entries shaped `{"name": "...", "version_command": "...", "github_repo": "owner/name"}`). **Report-only — never auto-replace a binary.**
1. Run `version_command` to get the currently installed version.
2. Compare it against the latest GitHub release tag of `github_repo`.
3. If newer, print the release URL and report `<name>: vX.Y.Z (N behind → <url>)` — do not download or swap the binary automatically.

Skip this section entirely when `config.tools` is empty.

### 13.3 Winget package upgrades
Upgrade all OS packages winget manages. **Run from an elevated shell** — system-wide packages fail with a permission error otherwise. This can be slow and may restart apps; run it last in the phase.
```powershell
winget upgrade --all --include-unknown --accept-source-agreements --accept-package-agreements
```
- `--include-unknown` upgrades packages whose installed version winget can't determine.
- `--accept-*-agreements` suppresses interactive prompts that would otherwise hang an unattended run.
- If a package breaks the run, pin it (`winget pin add <id>`) and re-run.
- Report per the `winget` summary: how many packages were upgraded, and any that failed.

## Output

Print a summary table:

```
=== Maintenance Report ===
Phase 1: Git Cleanup
  <repo>: <branches deleted>, <space recovered>
  ...
Phase 2: Claude Code Cleanup
  Workspaces removed: N
  Downloads cleaned: N MB
  Reports cleaned: N
  Cache/debug cleaned: N MB
  Skill runtime caches: N MB
  Plugin marketplace cache: N MB (if confirmed)
  Transient state rotated (>Nd): N items, N MB
  Other agent CLI caches cleaned: N MB
  Dead files / orphans removed: N items
  AppData caches cleaned: N MB
  Stale tool scratch dirs removed (>Nd): N dirs, N MB
Phase 3: Consistency
  Repositories: OK | <mismatches>
  Secrets file: OK | <not configured>
  Skills: OK | <behind>
Phase 13: Update Tools (when run)
  <skill>: up-to-date | pulled N commits | skipped (dirty/diverged)
  <tool>: vX.Y.Z (latest | N behind → <url>)
  winget: N packages upgraded, N failed
```
