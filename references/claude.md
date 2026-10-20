# Scope `claude`: Claude Code workspace cleanup

Read `SKILL.md` first. Steps marked **(exempt)** delete regenerable data
without asking, as listed in the R rule exemptions; every other deletion here
needs the R rule. Base path: `~/.claude/`.

**Deleting.** Every removal in this scope goes through `Invoke-SafeDelete`
(`scripts/cleanup_helpers.ps1`, see `references/machine.md`, cross-cutting
rules): `-Exempt` for the steps marked **(exempt)**, a plan item
(`-Plan <plan> -ItemId <id>`) for every step under the R rule. Listing stays
read-only, and the age guard is applied to the listing, never to the delete.
The snippets below assume this preamble:

```powershell
. "<skill-dir>/scripts/cleanup_helpers.ps1"
$config = Import-MaintenanceConfig
function Remove-Aged {
    param([string]$Root, [int]$Days, [switch]$TopLevelFolders)
    if ((Get-PathState -Path $Root) -ne 'present') { return }
    $cutoff = (Get-Date).AddDays(-$Days)
    $found = if ($TopLevelFolders) { Get-ChildItem -LiteralPath $Root -Directory -Force -ErrorAction SilentlyContinue }
             else { Get-ChildItem -LiteralPath $Root -Recurse -File -Force -ErrorAction SilentlyContinue }
    $found | Where-Object { $_.LastWriteTime -lt $cutoff } |
        ForEach-Object { Invoke-SafeDelete -Path $_.FullName -Exempt }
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

## 2.6 Cache and debug (exempt)

Delete the contents of `~/.claude/cache/` and `~/.claude/debug/`, keeping
`~/.claude/cache/session-log.csv` and `~/.claude/cache/changelog.md`. Also the
tool caches next to the configuration:

```powershell
$keep = 'session-log.csv', 'changelog.md'
foreach ($root in "$HOME/.claude/cache", "$HOME/.claude/debug") {
    if ((Get-PathState -Path $root) -ne 'present') { continue }
    Get-ChildItem -LiteralPath $root -Force -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -notin $keep } |
        ForEach-Object { Invoke-SafeDelete -Path $_.FullName -Exempt }
}
foreach ($path in "$HOME/.claude/.mypy_cache", "$HOME/.claude/.pytest_cache",
    "$HOME/.claude/tests/.mypy_cache", "$HOME/.claude/tests/.pytest_cache", "$HOME/.claude/tests/__pycache__") {
    Invoke-SafeDelete -Path $path -Exempt
}
```

## 2.7 Skill runtime caches (exempt)

Skill entries are links, and `find` does not follow them, so resolve the real
directories first and clean there:

```bash
for d in ~/.claude/skills/* ~/.agents/skills/*; do
  [ -e "$d" ] && realpath "$d"
done | sort -u
```

For each resolved directory, remove every directory named in
`config.skill_cache_names` (default `.mypy_cache`, `__pycache__`,
`.pytest_cache`, `.ruff_cache`), listing first and deleting each match:

```powershell
$names = if ($config.skill_cache_names) { @($config.skill_cache_names) }
         else { '.mypy_cache', '__pycache__', '.pytest_cache', '.ruff_cache' }
Get-ChildItem -LiteralPath "<resolved-dir>" -Recurse -Directory -Force -ErrorAction SilentlyContinue |
    Where-Object { $_.Name -in $names -and $_.FullName -notmatch '[\\/]\.git[\\/]' } |
    ForEach-Object { Invoke-SafeDelete -Path $_.FullName -Exempt }
```

plus every path in `config.skill_cache_paths`. Never touch a skill's `.git/`,
`.venv/` or `data/` working state. Report space freed per skill and in total.

## 2.8 Plugin marketplace cache (`~/.claude/plugins/cache/`)

Re-cloned on the next plugin command. R rule.

```bash
du -sh ~/.claude/plugins/cache/* 2>/dev/null
```

Never touch `~/.claude/plugins/` itself or its siblings (`installed_plugins.json`,
`marketplaces/`, `data/`).

## 2.9 Transient state rotation (exempt)

N = `config.transient_state_max_age_days` (default 30).

```powershell
$n = if ($config.transient_state_max_age_days) { [int]$config.transient_state_max_age_days } else { 30 }
foreach ($name in 'shell-snapshots', 'session-env', 'paste-cache') {
    Remove-Aged -Root "$HOME/.claude/$name" -Days $n
}
Remove-Aged -Root "$HOME/.claude/telemetry" -Days (2 * $n)
Remove-Aged -Root "$HOME/.claude/tasks" -Days $n -TopLevelFolders
Get-ChildItem -LiteralPath "$HOME/.claude/backups" -Filter '.claude.json.backup.*' -File -Force -ErrorAction SilentlyContinue |
    Sort-Object LastWriteTime -Descending | Select-Object -Skip 3 |
    ForEach-Object { Invoke-SafeDelete -Path $_.FullName -Exempt }
Get-ChildItem -LiteralPath $HOME -Filter '.claude.json.tmp.*' -File -Force -ErrorAction SilentlyContinue |
    Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-7) } |
    ForEach-Object { Invoke-SafeDelete -Path $_.FullName -Exempt }
Remove-EmptyFolders -Root "$HOME/.claude/session-env"
```

`~/.claude/file-history` holds the edit history of past sessions, so it is not
exempt: list the files older than N days with sizes and dates, and delete them
only through a plan item after the R rule. Plans are user history: list
`~/.claude/plans/*.md` older than N days with dates. R rule.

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
find ~/.claude/file-history ~/.claude/session-env ~/.claude/plugins/data \
  -mindepth 1 -maxdepth 1 -type d -empty 2>/dev/null
```

Empty UUID directories are exempt; everything else above is listed and needs
the R rule. Never flag `.credentials.json`, `policy-limits.json`,
`mcp-needs-auth-cache.json`, `statusline*`, `settings*.json`,
`keybindings.json`, `history.jsonl`, `sessions/*.json`, or the structural
empty `debug/` and `downloads/`.

Plaintext secret files (`credentials.env`, `*.env.bak-*`) are residue from an
older layout when the machine keeps secrets in a vault: report their path,
size and date as `residue`, never read or print their content, and remove only
after the R rule. If a path is a link, remove the link only, with
`[IO.Directory]::Delete` for directories or `[IO.File]::Delete` for file links.

## 2.11 Windows AppData caches

Exempt (regenerable):

```powershell
$contents = "$env:APPDATA/Claude/Cache", "$env:APPDATA/Claude/Code Cache", "$env:APPDATA/Claude/GPUCache",
    "$env:LOCALAPPDATA/npm-cache/_logs", "$env:APPDATA/npm-cache"
foreach ($root in $contents) {
    if ((Get-PathState -Path $root) -ne 'present') { continue }
    Get-ChildItem -LiteralPath $root -Force -ErrorAction SilentlyContinue |
        ForEach-Object { Invoke-SafeDelete -Path $_.FullName -Exempt }
}
foreach ($path in "$env:LOCALAPPDATA/npm-cache/_cacache", "$env:LOCALAPPDATA/npm-cache/_npx") {
    Invoke-SafeDelete -Path $path -Exempt
}
Remove-Aged -Root "$env:APPDATA/Claude/logs" -Days 30
```

R rule (large, costly to regenerate): `$APPDATA/Claude/vm_bundles/`.

Never touch: `$APPDATA/Claude/{IndexedDB,Local Storage,Session Storage,Network,Partitions,Shared Dictionary,Crashpad,WebStorage}`,
`$APPDATA/Claude/claude-code/`, `$APPDATA/Claude/claude-code-vm/` (prune an old
version only after confirming `.sdk-version` points elsewhere, R rule),
`local-agent-mode-sessions/`, `claude-code-sessions/`, `sentry/`, and
`$APPDATA/npm/` (global install dir, not a cache).

Other caches to scan opportunistically (report, then R rule unless clearly a
cache): `$LOCALAPPDATA/{ms-playwright,Patchright,uv,GitHubCli}/cache`,
`$APPDATA/{pnpm,Yarn}/store`, `$LOCALAPPDATA/pip/Cache`,
`$LOCALAPPDATA/JetBrains/<IDE>/caches`. Treat unknown big directories as not a
cache until verified.

## 2.12 Stale tool scratch directories (exempt)

Skip when `config.temp_dir_globs` is empty. For every glob, remove matching
directories older than `config.temp_dir_max_age_days` (default 7) from the
candidate temp roots (`$LOCALAPPDATA/Temp`, and `$LOCALAPPDATA/Temp/claude`
under Claude Code):

```powershell
$n = if ($config.temp_dir_max_age_days) { [int]$config.temp_dir_max_age_days } else { 7 }
$cutoff = (Get-Date).AddDays(-$n)
foreach ($root in "$env:LOCALAPPDATA/Temp", "$env:LOCALAPPDATA/Temp/claude") {
    foreach ($glob in @($config.temp_dir_globs)) {
        Get-ChildItem -LiteralPath $root -Directory -Filter $glob -Force -ErrorAction SilentlyContinue |
            Where-Object { $_.LastWriteTime -lt $cutoff } |
            ForEach-Object { Invoke-SafeDelete -Path $_.FullName -Exempt }
    }
}
```

The age guard protects directories an active session may still use.
