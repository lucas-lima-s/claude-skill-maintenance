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
  (`Import-MaintenanceConfig`, `Get-MaintenanceConfig`, `Test-MaintenanceConfigured`),
  and dot-sources `denycore.ps1` (the fixed denial core and `Get-PathState`),
  `plan.ps1` (hashed plans), `measure.ps1` and `quarantine.ps1`. Keep function
  names stable: `SKILL.md` and `references/` use them by name. Every new `.ps1`
  goes into the parse test and the CI parse gate.
- The Python helpers (`dedup_sha256.py`, `git_predicates.py`, `owner.py`,
  `catalog.py`, `report.py`) are stdlib only. The predicates behind a destructive
  step live in code with tests, never only in prose, so that the step cannot ship
  untested. `dedup_sha256.py`, `owner.py`, `catalog.py` and `report.py` never delete
  or touch a candidate path; `git_predicates.py` deletes only a branch ref, after a
  verified bundle, and only with `--apply`. Deleting stays the caller's job, gated
  by the "R" rule (confirm before destroying).
- The denial core is data in `scripts/denycore.json` read by PowerShell and by the
  catalog validator. A change that removes or weakens an entry needs its own test
  and a changelog line: the config may only add protections.
- `docs/design-notes.md` is where non-obvious engineering rationale lives, since the
  project convention (see below) forbids inline comments.

## Adding or changing a scope/phase

1. Add any new machine-specific value as a key in
   `config/maintenance.example.json` with a neutral default: `null`/`[]` for
   "not configured", never a real path.
2. Update `SKILL.md`'s scope table and the scope's file under `references/`
   together; they must stay consistent (scope name, aliases, reference file,
   whether it is part of `all`). Destructive scopes stay out of `all`. Names and
   aliases are closed and unique; `scripts/report.py` (`SCOPES`, `SCOPE_ALIASES`)
   and the coverage matrix test must agree with the table. Keep every new
   reference free of the commands on the closed action list (see
   `tests/test_skill_safety.py`).
3. State explicitly what happens when the new config key is unset: report
   `<scope>: not configured, see SETUP.md` and skip; never guess a default, never
   create a directory.
4. Update `SETUP.md`'s key-by-key configuration table.
5. Add or extend a test in `tests/test_config_example.py` so the new key is asserted
   to exist, be documented, and carry no machine-specific default.
6. Add a `## [Unreleased]` entry to `CHANGELOG.md`.

## Code style

- No inline comments in `.ps1`, embedded C#, or `.py`: design rationale goes in
  `docs/design-notes.md`, not next to the code.
- `from __future__ import annotations` at the top of every Python module.
- Python stays stdlib-only (`argparse`, `hashlib`, `json`, `sys`, `pathlib`), no new
  runtime dependency without discussing it first.
- Formatting and linting via `ruff format` / `ruff check`, both run in CI.
- PowerShell must parse clean under
  `[System.Management.Automation.Language.Parser]::ParseFile` (see
  `tests/test_powershell_parses.py`) and keep `#Requires` as the only allowed
  leading-`#` line.

## The no-machine-specifics rule

**No real drive letter beyond `C` and `D`, no username, no repository, client,
account or game name, no product filename may ever be committed to `SKILL.md`,
`SETUP.md`, the example config, a reference, the catalog or a test (synthetic
letters such as `Z` in test fixtures are fine).** Every path a phase
needs comes from `config/maintenance.json` (gitignored, user-owned) or an
environment variable named in `SETUP.md`. Machine-specific catalog entries live
in `config/catalog.local.json`, and the repository list in `data/repos.json`
(both gitignored; only `data/repos.example.json` is tracked). If you are tempted to paste a path from
your own machine into an example, replace it with a placeholder
(`<absolute-path-to-...>`) or a config key instead.

## Tests

- `uv run pytest -q` must pass, including the PowerShell tests when `pwsh` is on
  PATH (they are skipped otherwise, not failed).
- Run `ruff check`, `ruff format --check` and, when you have it, `pyright`; the
  hygiene test reads the gitignored `hygiene.local.toml` and is skipped without
  it, so make sure it ran before you publish.
- If you touch `dedup_sha256.py`, keep its JSON contract
  (`duplicate_groups`, `keep`, `delete`, `reclaim_gb`, `groups[].sha256`,
  `groups[].members[].path|size`) byte-for-byte identical unless you also update
  every caller in `references/`.

## Commit style

Conventional commits (`feat:`, `fix:`, `docs:`, `test:`, `chore:`, `ci:`), one
logical change per commit, English subjects.
