# Scope `agents`: other agent CLI folders

Read `SKILL.md` first. Skip any directory that does not exist. Only a folder
that a verified catalog entry names may be deleted with `-Exempt` (the entry id
is written in the step); everything else needs the R rule through a plan item.
Skill roots in these folders get the same report-only treatment as section 2.4
of `references/claude.md`.

## Codex (`~/.codex/`)

Every removal goes through `Invoke-SafeDelete` (`scripts/cleanup_helpers.ps1`;
see `references/machine.md`, cross-cutting rules), with
`-ExecutionLog <log> -Lot <lot>` unless `config.require_execution_log` is
`false`:

- A plan item, `-Path <path> -Plan <plan> -ItemId <id>`, for the R rule.
- `-Path <folder> -Exempt -CatalogId <id>` only for the folder a verified
  `exempt` entry names (`references/catalog.md`, "What `-Exempt` requires"),
  never for its children, and only when `match_entries` returned the path as
  `candidate`. Without an entry the helper answers `exempt-not-in-catalog` and
  the step is a plan item. The helper re-applies the entry's `minAgeDays`
  (`exempt-age`) and its `ownerCheck`.

The `~/.codex/.tmp` folder has the entry `agent-tool-temp` (the whole folder,
every file past `minAgeDays`, Codex not running):

```powershell
. "<skill-dir>/scripts/cleanup_helpers.ps1"
Import-MaintenanceConfig | Out-Null
Invoke-SafeDelete -Path "$HOME/.codex/.tmp" -Exempt -CatalogId agent-tool-temp -ExecutionLog '<log>' -Lot '<lot>'
```

No entry covers `~/.codex/tmp` or `~/.codex/vendor_imports/skills-curated-cache.json`:
list them with sizes and dates and remove them through plan items after the R
rule. The TUI log `~/.codex/log/codex-tui.log` is report-only: show its size and
date, and leave any truncation to the user, because the CLI may hold it open and
truncating is not an action of this skill.

R rule (user history): session transcripts older than 30 days. List them:

```powershell
$cutoff = (Get-Date).AddDays(-30)
Get-ChildItem -LiteralPath "$HOME/.codex/sessions" -Recurse -File -Filter '*.jsonl' -Force -ErrorAction SilentlyContinue |
    Where-Object { $_.LastWriteTime -lt $cutoff } | Select-Object FullName, Length, LastWriteTime
```

then delete the confirmed list with `Invoke-SafeDelete` through plan items, and
list the emptied folders with `Remove-EmptyFolders -Root "$HOME/.codex/sessions"`;
each goes through its own `empty-dir-delete` plan item.

Residue (report only, never read content): `~/.codex/credentials.env*`. Report
path, size and date; the denial core refuses to plan or delete secret-shaped
names, so tell the user to move the values into the vault and remove the file
themselves.

Never touch: `auth.json`, `config.toml`, `AGENTS.md`, `cap_sid`,
`installation_id`, `.codex-global-state.json` and its current `.bak`,
`history.jsonl`, `memories/`, `skills/`, `rules/`, `plugins/`, `sandbox*/`,
`sqlite/`, `vendor_imports/skills/`.

A running CLI reads its state without holding the files open, so the in-use
guard does not protect them. `auth.json`, `config.toml`, `sqlite/` and
`.codex-global-state.json` are therefore `neverTouch` catalog entries
(`codex-auth`, `codex-config`, `codex-state-database`, `codex-global-state`),
and the helper refuses them, and every folder above them, as
`never-touch:<entry id>`. `sessions/` has no such entry on purpose: it holds the
transcripts, which stay plan items under the R rule above (the 30-day filter
keeps the files of a live session out of the list).

## Shared skill root (`~/.agents/skills/`)

Report-only, as 2.4. Runtime caches inside the resolved skill directories are
handled by 2.7 of the `claude` scope.

## Gemini and agy (`~/.gemini/`)

Report sizes of `~/.gemini/tmp/*` and `~/.gemini/history/` entries older than
`config.transient_state_max_age_days`; they can hold chat checkpoints, so they
need the R rule. Report-only: `~/.gemini/config/skills/` (as 2.4). Never touch
`settings.json`, `oauth_creds.json`, `google_accounts.json`, `GEMINI.md`,
`AGENTS.md`, `installation_id`, `trustedFolders.json`, `antigravity*/` or the
rest of `config/`.

## Cursor (`~/.cursor/`)

Report sizes only for `~/.cursor/` and the Cursor application caches under
`$APPDATA/Cursor/{Cache,Code Cache,GPUCache}`. Those three application caches
match `chromium-cache-roaming`, `chromium-code-cache-roaming` and
`chromium-gpucache-roaming`, and may be removed with `-Exempt -CatalogId <id>`
(folder itself, `match_entries` returned `candidate`, Cursor not running:
`ownerCheck` refuses otherwise). Stale `*.tmp` files directly under `~/.cursor/`
older than 7 days have no entry: list them, and remove them only through plan
items after the R rule.
Never touch `mcp.json`, `cli-config.json`, `hooks.json` and its backups,
`agents/`, `chats/`, `extensions/`, `managed/`, `plugins/`, `rules/`,
`skills/`, `skills-cursor/`, `plans/` or `projects/`.
