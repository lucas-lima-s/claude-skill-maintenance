# Contributing

## Setup

```bash
uv sync --group dev
uv run pytest -q
uv run ruff check . && uv run ruff format .
pwsh -NoProfile -Command "$PSVersionTable.PSVersion.ToString()"  # 7.x required for the PS tests
```

## Project shape

- `SKILL.md` is the router: safety rules, the scope table and agent portability.
  Each scope's procedure lives in `references/<scope>.md`, which the agent reads
  only for the scope being run. Every scope that touches a
  machine-specific location reads `config/maintenance.json`; never hardcode a drive
  letter, a username, or a product name back into a phase; add a key to
  `config/maintenance.example.json` instead and read it from there.
- `scripts/cleanup_helpers.ps1` holds the destructive primitives
  (`Invoke-SafeDelete`, `Measure-Recovery`, `Remove-EmptyFolders`,
  `Get-CloudOnlyState`, `Test-ProtectedPath`, `Get-PathLocker`) plus config loading
  (`Import-MaintenanceConfig`, `Get-MaintenanceConfig`, `Test-MaintenanceConfigured`).
  Keep function names stable: `SKILL.md` and `references/` use them by name.
- `scripts/dedup_sha256.py` is the only runtime code that touches file content; it
  must never delete anything itself; that stays the caller's job, gated by the "R"
  rule (confirm before destroying).
- `docs/design-notes.md` is where non-obvious engineering rationale lives, since the
  project convention (see below) forbids inline comments.

## Adding or changing a scope/phase

1. Add any new machine-specific value as a key in
   `config/maintenance.example.json` with a neutral default: `null`/`[]` for
   "not configured", never a real path.
2. Update `SKILL.md`'s scope table and the scope's file under `references/`
   together; they must stay consistent (scope name, aliases, reference file,
   whether it is part of `all`). Destructive scopes stay out of `all`.
3. State explicitly what happens when the new config key is unset: report
   `<scope>: not configured, see SETUP.md` and skip; never guess a default, never
   create a directory.
4. Update `SETUP.md`'s key-by-key configuration table.
5. Add or extend a test in `tests/test_config_example.py` so the new key is asserted
   to exist, be documented, and carry no machine-specific default.
6. Add a `## [Unreleased]` entry to `CHANGELOG.md`.

## Code style

- No inline comments in `.ps1`, embedded C#, or `.py` — design rationale goes in
  `docs/design-notes.md`, not next to the code.
- `from __future__ import annotations` at the top of every Python module.
- Python stays stdlib-only (`argparse`, `hashlib`, `json`, `sys`, `pathlib`) — no new
  runtime dependency without discussing it first.
- Formatting and linting via `ruff format` / `ruff check`, both run in CI.
- PowerShell must parse clean under
  `[System.Management.Automation.Language.Parser]::ParseFile` (see
  `tests/test_powershell_parses.py`) and keep `#Requires` as the only allowed
  leading-`#` line.

## The no-machine-specifics rule

**No real drive letter beyond `C`, no username, no product filename may ever be
committed to `SKILL.md`, `SETUP.md`, or the example config.** Every path a phase
needs comes from `config/maintenance.json` (gitignored, user-owned) or an
environment variable named in `SETUP.md`. If you are tempted to paste a path from
your own machine into an example, replace it with a placeholder
(`<absolute-path-to-...>`) or a config key instead.

## Tests

- `uv run pytest -q` must pass, including the PowerShell tests when `pwsh` is on
  PATH (they are skipped otherwise, not failed).
- If you touch `dedup_sha256.py`, keep its JSON contract
  (`duplicate_groups`, `keep`, `delete`, `reclaim_gb`, `groups[].sha256`,
  `groups[].members[].path|size`) byte-for-byte identical unless you also update
  every caller in `references/`.

## Commit style

Conventional commits (`feat:`, `fix:`, `docs:`, `test:`, `chore:`, `ci:`), one
logical change per commit, English subjects.
