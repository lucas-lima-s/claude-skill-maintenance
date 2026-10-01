# claude-skill-maintenance

An agent skill (Claude Code, Codex, Gemini/agy, Cursor) for config-driven
Windows cleanup and storage tiering: scoped procedures across git
repositories, agent CLI folders, dev caches, application data, game
libraries, cloud-sync folders and the registry, with safe-delete primitives
and per-batch confirmation.

## Why

Disk cleanup advice on Windows is usually one of two things: a third-party
"cleaner" you cannot audit, or a pile of one-off commands copied from a forum
post. Neither scales to a machine an agent is trusted to operate on. This
skill is a third option: an auditable, scoped, confirm-per-batch procedure,
written once as a set of safe primitives and reused across every cleanup
category, that an agent executes on your behalf and that you can read start
to finish before you ever run it.

Nothing here calls a third-party cleaner. Every native operation is plain
PowerShell (or Python, for the one hashing utility) that you can read in full
in this repository.

## Scopes

`/maintenance <scope>` runs one scope. With no scope it runs nothing: it lists
the scopes and asks. `all` runs only the non-destructive-by-default set and
asks for confirmation first; `projects`, `system`, `onedrive`, `registry`,
`organize` and `update-tools` must be named explicitly.

| Scope | Aliases | What it does |
|---|---|---|
| `claude` | `cc`, `workspace` | Cleanup under `~/.claude/` (workspaces, downloads, caches, reports); skill roots are report-only |
| `agents` | `other-agents`, `codex`, `cursor` | Regenerable caches of other agent CLIs (`~/.codex`, `~/.agents`, `~/.gemini`, `~/.cursor`) |
| `projects` | `projetos`, `repos`, `git` | Git sync and cleanup across configured repositories: skips worktrees, no `git clean -x`, deletes only merged branches |
| `checks` | `consistency`, `health` | Consistency checks (repository inventory, secrets health and plaintext residue, skill freshness) |
| `system` | `sys`, `windows` | Windows root-junk sweep + admin tiering (hiberfil/pagefile/minidump) |
| `dev-caches` | `dev`, `caches` | Relocatable dev tool caches + relocation env vars |
| `appdata` | `app` | Orphan AppData of uninstalled apps/games |
| `games` | `game`, `steam` | Orphan game depots, mod-manager residue, unregistered installs |
| `onedrive` | `od`, `cloud` | Intra-cloud-sync dedup (SHA-256, batched recycle) + dehydration |
| `cold-storage` | `cold`, `archive` | Archive/dehydrate/compress cold compressible data only |
| `empty-folders` | `empty` | Remove empty dirs (reparse/Known-Folder/app-root safe) |
| `registry` | `reg`, `bcd` | Orphan registry/BCD keys (backup-first, report-only, one-by-one) |
| `organize` | `organizar`, `tiering`, `dedup` | Dedup + reorganize + tier moves, batch-confirmed, with undo |
| `update-tools` | `update`, `tools`, `atualizar` | `git pull --ff-only` on git-backed skills + configured tool version checks |

`SKILL.md` holds the safety rules and the router; each scope's procedure
lives in `references/<scope>.md`.

## Safety model

- **Confirm per batch.** Every destructive operation (delete, move to cold
  storage, dehydrate, branch deletion) shows what will be affected and its
  total size, and requires explicit confirmation before it runs. The only
  exemptions are regenerable caches and age-guarded transient state, listed
  explicitly in `SKILL.md`.
- **Git work is never discarded.** No `git clean -x`, no reflog expiry, no
  forced branch deletion, no worktree changes.
- **Links are removed as links.** Skill roots full of symlinks are reported,
  not swept; a broken link is removed with a non-recursive delete.
- **Missing directory means skip, never create.** A scope never manufactures
  the directory structure it expects; if it isn't there, that's a no-op, not
  an error.
- **Recovery is measured, not estimated.** Freed space is reported from a
  free-space delta after the fact, never from a recursive pre-scan (slow, and
  it competes with the deletion for I/O on a spinning disk).
- **Unconfigured means skip, never guessed.** A scope whose required
  configuration keys are unset reports `<scope>: not configured, see
  SETUP.md` and stops. The example config is never loaded as a live one. It never falls back to "every drive" or "every folder
  under this root" for anything destructive.

## Configuration

Every machine-specific fact (which drives to scan, where the spillover and
cold-storage tiers are, which repositories to clean, which paths are
off-limits, which external tools to version-check) lives in one JSON file
you create yourself:

```bash
cp config/maintenance.example.json config/maintenance.json
```

```json
{
  "drives": ["C"],
  "spillover_drive": null,
  "cold_storage_root": null,
  "scratch_root": null,
  "scratch_max_age_days": 45,
  "repos": [],
  "repos_root_env": "SKILLS_REPOS_ROOT",
  "repos_clean_excludes": [],
  "target_branch": null,
  "protected_branches": ["main", "master"],
  "protected_paths": [],
  "protected_patterns": [],
  "root_junk_names": ["$Windows.~WS", "OneDriveTemp", "Symbols", "Config.Msi", "found.000", "msdownld.tmp", "DumpStack.log.tmp", "TMP*.tmp"],
  "temp_dir_globs": [],
  "temp_dir_max_age_days": 7,
  "transient_state_max_age_days": 30,
  "report_retention_days": 30,
  "skill_cache_names": [".mypy_cache", "__pycache__", ".pytest_cache", ".ruff_cache"],
  "skill_cache_paths": [],
  "game_library_roots": [],
  "cloud_sync_roots": [],
  "secrets_check_command": null,
  "tools": []
}
```

Every one of drives, spillover, cold storage, scratch root, game libraries,
cloud-sync roots and protected paths is yours to fill in; none of them ships
with a default that points at any real machine. See `SETUP.md` for a
key-by-key table of what each one controls and what happens when it is left
unset.

## The primitives

Everything destructive routes through a handful of PowerShell functions in
`scripts/cleanup_helpers.ps1`:

| Function | Purpose |
|---|---|
| `Import-MaintenanceConfig` / `Get-MaintenanceConfig` | Load `config/maintenance.json` (returns `$null`, meaning not configured, when it is missing) and merge its protections into the active pattern set |
| `Test-ProtectedPath` | Check a path against the technical baseline plus your configured protections |
| `Invoke-SafeDelete` | Removes a link as a link (`[IO.Directory]::Delete(path, $false)`); otherwise `Remove-Item`, falling back to a reparse-point-safe .NET delete |
| `Measure-Recovery` | Report free-space delta across drives around a scriptblock |
| `Remove-EmptyFolders` | Deepest-first empty-directory sweep, skipping protected/reparse paths |
| `Get-CloudOnlyState` | Count cloud-only vs. local files under a path (by the `Offline` attribute) |
| `Get-PathLocker` | Find which process holds a path open, when a delete/rename reports it's still there |

See `docs/design-notes.md` for why the trickier two (`Invoke-SafeDelete`'s
fallback and `Get-PathLocker`'s handle-table walk) exist and why the obvious
simpler approach for each doesn't work.

## `dedup_sha256.py`

Hashes files under one or more roots, groups byte-identical duplicates by a
size prefilter + SHA-256, and emits a keep/delete plan. It never deletes
anything itself; deletion is always a separate, confirmed step.

```console
$ "$SKILLS_PYTHON" scripts/dedup_sha256.py ./sample-tree
duplicate groups: 1
reclaimable: 0.0 GB across 1 files
  DELETE sample-tree/copy/notes.txt

$ "$SKILLS_PYTHON" scripts/dedup_sha256.py ./sample-tree --json
{
  "duplicate_groups": 1,
  "keep": ["sample-tree/original/notes.txt"],
  "delete": ["sample-tree/copy/notes.txt"],
  "reclaim_gb": 0.0,
  "groups": [
    {
      "sha256": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
      "members": [
        {"path": "sample-tree/copy/notes.txt", "size": 4},
        {"path": "sample-tree/original/notes.txt", "size": 4}
      ]
    }
  ]
}
```

## Install

1. Clone this repository and link it into each agent's skill directory
   (`~/.claude/skills/maintenance`, `~/.agents/skills/maintenance`, ...), or
   let your skill-sync tool create the links.
2. `cp config/maintenance.example.json config/maintenance.json` and fill in
   your own drives, roots, and protected paths.
3. Set `SKILLS_PYTHON` (and, for the `projects` scope, `SKILLS_REPOS_ROOT` or
   whatever env var name you put in `config.repos_root_env`); see
   `SETUP.md`.
4. Run `/maintenance checks` first (it is report-only) before running any
   destructive scope.

## Requirements

- Windows 10/11
- PowerShell 7+ (`pwsh`)
- Python 3.11+, only for the `dedup_sha256.py` report

## License

MIT, see `LICENSE`.
