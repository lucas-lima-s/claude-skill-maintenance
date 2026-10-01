# Scope `agents`: other agent CLI folders

Read `SKILL.md` first. Skip any directory that does not exist. Steps marked
**(exempt)** delete regenerable data without asking; everything else needs the
R rule. Skill roots in these folders get the same report-only treatment as
section 2.4 of `references/claude.md`.

## Codex (`~/.codex/`)

Exempt:

```bash
: > ~/.codex/log/codex-tui.log 2>/dev/null
rm -rf ~/.codex/.tmp/bundled-marketplaces ~/.codex/.tmp/marketplaces ~/.codex/.tmp/plugins ~/.codex/.tmp/legacy-primary-runtime-skills
rm -rf ~/.codex/tmp/*
rm -f ~/.codex/vendor_imports/skills-curated-cache.json
```

The TUI log is truncated, not deleted, because the CLI may hold it open.

R rule (user history): session transcripts older than 30 days,

```bash
find ~/.codex/sessions -type f -name "*.jsonl" -mtime +30 2>/dev/null
```

then `-delete` on the confirmed list and
`find ~/.codex/sessions -type d -empty -delete`.

Residue (report, R rule, never read content): `~/.codex/credentials.env*`.

Never touch: `auth.json`, `config.toml`, `AGENTS.md`, `cap_sid`,
`installation_id`, `.codex-global-state.json` and its current `.bak`,
`history.jsonl`, `memories/`, `skills/`, `rules/`, `plugins/`, `sandbox*/`,
`sqlite/`, `vendor_imports/skills/`.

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
`$APPDATA/Cursor/{Cache,Code Cache,GPUCache}`; the application caches are
exempt only while Cursor is not running (`Get-Process Cursor` returns nothing).
Stale `*.tmp` files directly under `~/.cursor/` older than 7 days are exempt.
Never touch `mcp.json`, `cli-config.json`, `hooks.json` and its backups,
`agents/`, `chats/`, `extensions/`, `managed/`, `plugins/`, `rules/`,
`skills/`, `skills-cursor/`, `plans/` or `projects/`.
