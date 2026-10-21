# Scope `claude`: Claude Code workspace cleanup

Read `SKILL.md` first. Every deletion here needs the R rule through a plan
item, except the few steps that name a verified catalog entry (the entry id is
written in the step): those folders may be deleted with `-Exempt`. Base path:
`~/.claude/`.

**Deleting.** Every removal in this scope goes through `Invoke-SafeDelete`
(`scripts/cleanup_helpers.ps1`, see `references/machine.md`, cross-cutting
rules):

- A plan item, `Invoke-SafeDelete -Path <path> -Plan <plan> -ItemId <id>
  -ExecutionLog <log> -Lot <lot>`, for every step under the R rule.
- `Invoke-SafeDelete -Path <folder> -Exempt -CatalogId <id> -ExecutionLog <log>
  -Lot <lot>` only for the folder that a verified `exempt` catalog entry names
  (`references/catalog.md`, "What `-Exempt` requires"). The pattern match is
  anchored to the whole resolved path, so `-Exempt` removes exactly that folder,
  never its children. Pass it only for a path that `match_entries`
  (`scripts/catalog.py`) returned as `candidate`. The helper repeats the
  `neverTouch` rule as a backstop: any `neverTouch` entry of the catalog that
  matches the path, an ancestor or a descendant refuses the delete as
  `never-touch:<entry id>`, for `-Exempt`, plan items and quarantine moves.
- A step without an entry is not exempt: the helper answers
  `exempt-not-in-catalog`, so the step is a plan item after the R rule.
  `config.catalog_local_path` is read by Python only, so a local entry never
  enables `-Exempt`.
- The log arguments are required unless `config.require_execution_log` is
  `false`. The helper re-applies the entry's `minAgeDays` and refuses a younger
  tree (`exempt-age`); the listing filters below only decide what is shown.

Listing stays read-only. The snippets below assume this preamble:

```powershell
. "<skill-dir>/scripts/cleanup_helpers.ps1"
$config = Import-MaintenanceConfig
function Get-AgedItems {
    param([string]$Root, [int]$Days, [switch]$TopLevelFolders)
    if ((Get-PathState -Path $Root) -ne 'present') { return }
    $cutoff = (Get-Date).AddDays(-$Days)
    $found = if ($TopLevelFolders) { Get-ChildItem -LiteralPath $Root -Directory -Force -ErrorAction SilentlyContinue }
             else { Get-ChildItem -LiteralPath $Root -Recurse -File -Force -ErrorAction SilentlyContinue }
    $found | Where-Object { $_.LastWriteTime -lt $cutoff } | Select-Object FullName, Length, LastWriteTime
}
```

## 2.1 Stale workspaces (`~/.claude/projects/`)

For each workspace directory, reconstruct the original path (replace leading
`X--` with `X:/`, then `-` with `/`). A project whose own name contains a dash
makes the reverse mapping ambiguous, so verify each reconstructed path with
`ls -d` instead of trusting the replacement. Candidates: the path no longer
exists and the workspace has no memory files. List them; R rule.

Never delete the `memory/` directory inside any workspace; only conversation
`.jsonl` files and task directories are candidates. If a workspace's `memory/`
is a junction or symlink, never delete through it.

## 2.2 Duplicate workspaces (case mismatch)

Windows paths are case-insensitive. If two workspaces differ only in case
(`C--` vs `c--`), propose merging unique memory files from the smaller into the
larger and deleting the smaller. R rule.

## 2.3 Old downloads (`~/.claude/downloads/`)

List files with size and date. R rule.

## 2.4 Skills root (report-only)

`~/.claude/skills/` (and the other agents' skill roots) hold one symbolic link
per skill, plus tool-managed folders such as `synced/` (skills of the
claude.ai account, owned by Claude Code). This step never deletes anything by
itself.

1. If `AGENT_WORKBENCH_ROOT` is set and
   `$AGENT_WORKBENCH_ROOT/scripts/skills_sync.py` exists, run it in its default
   preview mode (never with `--apply` or `--adopt`):
   ```bash
   "$SKILLS_PYTHON" "$AGENT_WORKBENCH_ROOT/scripts/skills_sync.py"
   ```
   Report its `broken`, `divergent`, `shadowed` and `unadopted` lines as they
   are. A non-zero exit only means it found something to report.
2. Otherwise list entries with their link type, without following links:
   ```powershell
   Get-ChildItem -Force "$HOME/.claude/skills" | Select-Object Name, LinkType, Target
   ```
   and report links whose target is missing.
3. Protected, never candidates: `synced/`, any name starting with `.`, and any
   entry that is a reparse point with an existing target.
4. A broken link is removed only after the R rule, and only with
   `[IO.Directory]::Delete("<path>", $false)` from PowerShell. Never a recursive
   delete or Explorer on a link: those can recurse into the target repository.

## 2.5 Skill report directories

For each real skill directory (link targets resolved as in 2.7) containing
`reports/`, list reports older than `config.report_retention_days`. R rule.

## 2.6 Cache and debug (plan items, R rule)

No catalog entry covers these folders, so nothing here is exempt. List the
contents of `~/.claude/cache/` and `~/.claude/debug/`, keeping
`~/.claude/cache/session-log.csv` and `~/.claude/cache/changelog.md`, and the
tool caches next to the configuration, with sizes and dates:

```powershell
$keep = 'session-log.csv', 'changelog.md'
foreach ($root in "$HOME/.claude/cache", "$HOME/.claude/debug") {
    if ((Get-PathState -Path $root) -ne 'present') { continue }
    Get-ChildItem -LiteralPath $root -Force -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -notin $keep } | Select-Object FullName, Length, LastWriteTime
}
foreach ($path in "$HOME/.claude/.mypy_cache", "$HOME/.claude/.pytest_cache",
    "$HOME/.claude/tests/.mypy_cache", "$HOME/.claude/tests/.pytest_cache", "$HOME/.claude/tests/__pycache__") {
    if ((Get-PathState -Path $path) -eq 'present') { $path }
}
```

After the owner confirms the list, each entry is removed through its own plan
item with `Invoke-SafeDelete -Plan <plan> -ItemId <id>`.

## 2.7 Skill runtime caches (plan items, R rule)

Skill entries are links, and `find` does not follow them, so resolve the real
directories first and look there:

```bash
for d in ~/.claude/skills/* ~/.agents/skills/*; do
  [ -e "$d" ] && realpath "$d"
done | sort -u
```

For each resolved directory, list every directory named in
`config.skill_cache_names` (default `.mypy_cache`, `__pycache__`,
`.pytest_cache`, `.ruff_cache`):

```powershell
$names = if ($config.skill_cache_names) { @($config.skill_cache_names) }
         else { '.mypy_cache', '__pycache__', '.pytest_cache', '.ruff_cache' }
Get-ChildItem -LiteralPath "<resolved-dir>" -Recurse -Directory -Force -ErrorAction SilentlyContinue |
    Where-Object { $_.Name -in $names -and $_.FullName -notmatch '[\\/]\.git[\\/]' } |
    Select-Object FullName, LastWriteTime
```

plus every path in `config.skill_cache_paths`. A match inside the repositories
root (`SKILLS_REPOS_ROOT`) that `match_entries` returns as `candidate` for
`build-pycache`, `build-mypy-cache`, `build-ruff-cache` or `build-pytest-cache`
may be removed with `-Exempt -CatalogId <that id>`; every other match is a plan
item under the R rule. Never touch a skill's `.git/`, `.venv/` or `data/`
working state. Report space freed per skill and in total.

## 2.8 Plugin marketplace cache (`~/.claude/plugins/cache/`, report-only)

Report the size only:

```bash
du -sh ~/.claude/plugins/cache/* 2>/dev/null
```

Running sessions load plugin code from this tree without holding its files
open, so the in-use guard cannot see them and a deletion breaks every live
session. The whole `~/.claude/plugins/` tree (cache, `installed_plugins.json`,
`marketplaces/`, `data/`) is the `neverTouch` catalog entry
`agent-cli-plugins`: the helper refuses any path inside it, or above it, as
`never-touch:agent-cli-plugins`. To reclaim the cache, the user closes every
session and runs the CLI's own plugin commands. The same holds for
`~/.claude/settings*.json` (`agent-cli-settings`) and the live session registry
`~/.claude/sessions/` (`agent-cli-live-sessions`). Transcripts under
`~/.claude/projects/` are not covered by these entries: they stay plan items
under the R rule (2.1), deleted only as owner-accepted `irrecoverable` items.

## 2.9 Transient state rotation (plan items, R rule)

N = `config.transient_state_max_age_days` (default 30). No catalog entry covers
these folders, so the lists below are shown to the owner and removed only
through plan items.

```powershell
$n = if ($config.transient_state_max_age_days) { [int]$config.transient_state_max_age_days } else { 30 }
foreach ($name in 'shell-snapshots', 'session-env', 'paste-cache') {
    Get-AgedItems -Root "$HOME/.claude/$name" -Days $n
}
Get-AgedItems -Root "$HOME/.claude/telemetry" -Days (2 * $n)
Get-AgedItems -Root "$HOME/.claude/tasks" -Days $n -TopLevelFolders
Get-ChildItem -LiteralPath "$HOME/.claude/backups" -Filter '.claude.json.backup.*' -File -Force -ErrorAction SilentlyContinue |
    Sort-Object LastWriteTime -Descending | Select-Object -Skip 3 | Select-Object FullName, Length, LastWriteTime
Get-ChildItem -LiteralPath $HOME -Filter '.claude.json.tmp.*' -File -Force -ErrorAction SilentlyContinue |
    Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-7) } | Select-Object FullName, Length, LastWriteTime
Remove-EmptyFolders -Root "$HOME/.claude/session-env"
```

`Remove-EmptyFolders` only lists the emptied folders; each one is removed
through its own `empty-dir-delete` plan item after the R rule.

`~/.claude/file-history` holds the edit history of past sessions: list the files
older than N days with sizes and dates, and delete them only through a plan
item after the R rule. Plans are user history: list `~/.claude/plans/*.md` older
than N days with dates. R rule.

## 2.10 Dead files and orphans (report, then R rule)

```bash
if [ -d ~/.claude/tests ] && [ ! -f ~/.claude/conftest.py ] && [ ! -f ~/.claude/pyproject.toml ]; then
  echo "ORPHAN: ~/.claude/tests/ has no test runner config"
fi
for f in ~/.claude/*.md; do
  [ -f "$f" ] || continue
  [ "$(stat -c%s "$f" 2>/dev/null)" -lt 500 ] || continue
  grep -qiE "moved|migrated|see .* skills" "$f" && echo "REDIRECT STUB: $f"
done
find ~/.claude -maxdepth 4 -type f \( -name "*.bak" -o -name "*.old" -o -name "*freshtest*" \) \
  ! -path "*/.venv/*" 2>/dev/null
find ~/.claude/file-history ~/.claude/session-env \
  -mindepth 1 -maxdepth 1 -type d -empty 2>/dev/null
```

Empty UUID directories are removed only through `empty-dir-delete` plan items;
everything else above is listed and needs the R rule. Never flag `.credentials.json`, `policy-limits.json`,
`mcp-needs-auth-cache.json`, `statusline*`, `settings*.json`,
`keybindings.json`, `history.jsonl`, `sessions/*.json`, or the structural
empty `debug/` and `downloads/`.

Plaintext secret files (`credentials.env`, `*.env.bak-*`) are residue from an
older layout when the machine keeps secrets in a vault. This scope only
reports them: path, size and date as `residue`, never their content. Their
names have the shape of a secret, so the denial core refuses to plan or delete
them and they are counted and left alone. Tell the user the manual step (move
the values into the vault, then remove the file themselves); the skill does
not remove them.

## 2.11 Windows AppData caches

Folders that a verified catalog entry names, removed with
`Invoke-SafeDelete -Path <folder> -Exempt -CatalogId <id> -ExecutionLog <log>
-Lot <lot>` only when `match_entries` returns the folder as `candidate`
(owner not running, every file past the entry's `minAgeDays`):

| Folder | Catalog id |
|---|---|
| `$env:APPDATA/Claude/Cache` | `chromium-cache-roaming` |
| `$env:APPDATA/Claude/Code Cache` | `chromium-code-cache-roaming` |
| `$env:APPDATA/Claude/GPUCache` | `chromium-gpucache-roaming` |
| `$env:APPDATA/Claude/logs` | `electron-logs` |
| `$env:LOCALAPPDATA/npm-cache/_cacache` | `npm-cacache` |
| `$env:LOCALAPPDATA/npm-cache/_npx` | `npm-npx-cache` |
| `$env:LOCALAPPDATA/npm-cache/_logs` | `npm-logs` |

`$env:APPDATA/npm-cache` has no entry: list it and remove it only through a
plan item (R rule), as for `$APPDATA/Claude/vm_bundles/` (large, costly to
regenerate).

Never touch: `$APPDATA/Claude/{IndexedDB,Local Storage,Session Storage,Network,Partitions,Shared Dictionary,Crashpad,WebStorage}`
(each has a `neverTouch` catalog entry, and `match_entries` reports them as
`never-touch` even where a broader entry such as a generic crashpad pattern also
matches; the helper refuses such a path as `never-touch:<entry id>`, and you
never pass it to `-Exempt` anyway),
`$APPDATA/Claude/claude-code/`, `$APPDATA/Claude/claude-code-vm/` (prune an old
version only after confirming `.sdk-version` points elsewhere, R rule),
`local-agent-mode-sessions/`, `claude-code-sessions/`, `sentry/`, and
`$APPDATA/npm/` (global install dir, not a cache).

Other caches to scan opportunistically (report, then R rule unless clearly a
cache): `$LOCALAPPDATA/{ms-playwright,Patchright,uv,GitHubCli}/cache`,
`$APPDATA/{pnpm,Yarn}/store`, `$LOCALAPPDATA/pip/Cache`,
`$LOCALAPPDATA/JetBrains/<IDE>/caches`. Treat unknown big directories as not a
cache until verified.

## 2.12 Stale tool scratch directories (plan items, R rule)

Skip when `config.temp_dir_globs` is empty. For every glob, list matching
directories older than `config.temp_dir_max_age_days` (default 7) in the
candidate temp roots (`$LOCALAPPDATA/Temp`, and `$LOCALAPPDATA/Temp/claude`
under Claude Code). No catalog entry covers them, so each one is removed
through a plan item after the R rule:

```powershell
$n = if ($config.temp_dir_max_age_days) { [int]$config.temp_dir_max_age_days } else { 7 }
$cutoff = (Get-Date).AddDays(-$n)
foreach ($root in "$env:LOCALAPPDATA/Temp", "$env:LOCALAPPDATA/Temp/claude") {
    foreach ($glob in @($config.temp_dir_globs)) {
        Get-ChildItem -LiteralPath $root -Directory -Filter $glob -Force -ErrorAction SilentlyContinue |
            Where-Object { $_.LastWriteTime -lt $cutoff } | Select-Object FullName, LastWriteTime
    }
}
```

The age filter protects directories an active session may still use.
