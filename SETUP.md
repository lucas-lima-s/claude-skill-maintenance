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
| `cold_storage_root` | Phase 5 cache relocation, Phase 9 `cold-storage`, `organize` | `cold-storage` aborts with a clear message; the Phase 5 half that targets cold storage is skipped. |
| `scratch_root` | Phase 4 scratch sweep | The scratch-root cleanup step is skipped entirely. |
| `scratch_max_age_days` | Phase 4 scratch sweep | Defaults to `45`. |
| `repos` | Phase 1, Phase 3.1 | Falls through to `data/repos.json`, then dynamic discovery under `repos_root_env`; if all three are empty, `projects: not configured`. |
| `repos_root_env` | Phase 1, Phase 3.1 | Defaults to the literal name `SKILLS_REPOS_ROOT`. |
| `repos_clean_excludes` | `projects` step 4 (`git clean -nd` / `-fd` exclusions) | No extra excludes beyond the built-in list. |
| `target_branch` | `projects` sync target | `null` uses each repo's remote default branch (`origin/HEAD`). A literal name or a glob such as `release-*` (newest matching remote branch) also works. |
| `protected_branches` | `projects` merged-branch deletion | Defaults to `main`, `master`; these are never deleted even when merged. |
| `protected_paths` | `Test-ProtectedPath` (all destructive scopes) | No literal-path protections beyond the technical baseline. |
| `protected_patterns` | `Test-ProtectedPath` (all destructive scopes) | No regex protections beyond the technical baseline. |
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

`protected_paths` are literal path prefixes (escaped and anchored with `^`
before use); `protected_patterns` are regexes used verbatim. Both are merged
with the built-in technical baseline (`.git`, `node_modules`, `.venv`,
`site-packages`, `*.dist-info`); you don't need to repeat those.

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

- **Windows PowerShell / pwsh**: all native scopes (Phases 4-12) run PowerShell.
- **`$SKILLS_PYTHON`**: `dedup_sha256.py` (SHA-256 dedup report) and, when `AGENT_WORKBENCH_ROOT` is set, the skill-root report.
- **Cloud-sync client running**: required for the `onedrive` scope (deletions of
  synced files must propagate to the cloud Recycle Bin while the client runs).
- No third-party cleaners. CCleaner and similar are **never** invoked or driven.

## 5. Scripts

| Script | Runtime | Purpose |
|---|---|---|
| `scripts/cleanup_helpers.ps1` | PowerShell | Safe-delete primitives, free-space delta report, root-junk sweep, empty-folder sweep, config loading. Dot-source it, then call its functions. |
| `scripts/dedup_sha256.py` | `$SKILLS_PYTHON` | Hash a set of files, group byte-identical duplicates, emit a keep/delete plan as JSON. Never deletes. |

## 6. Hard safety rules (baked into every scope)

1. **"Installed" = physical file + appmanifest**: never infer install state from
   the registry or Steam VDF.
2. **Never `cmd /c rd` as a fallback**: it hangs on protected/locked paths.
   Use `Remove-Item` (and its `Invoke-SafeDelete` fallback) only; if it fails,
   report and move on.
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
   `Remove-Item` (the client moves them to the cloud Recycle Bin) **in batches**,
   verifying sync after each batch.
6. **Every protection is config-driven**: nothing is exempt from deletion by a
   hardcoded exclusion list baked into the script. `config.protected_paths` and
   `config.protected_patterns` are the only way to add exclusions beyond the
   technical baseline; an unconfigured install has no protections beyond that
   baseline and no destructive scope guesses its way around that.
7. **Registry/BCD**: back up first (`reg export` / `bcdedit /export`),
   report-only, one-by-one approval. Never system/driver/runtime keys.
8. **Git is never destructive by default**: no `git clean -x`, no
   `git reflog expire`, no `git branch -D`, no worktree changes; only branches
   merged into the target branch are deleted, after confirmation.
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
