# Changelog

## [Unreleased]

### Added

- A per-item execution log (`scripts/execution_log.ps1`,
  `references/execution-log.md`): append-only JSONL with lot, action, path,
  bytes, backup and status per item, secret-shaped paths recorded only as a
  count and a short hash, repair of a truncated last line, and
  `Test-BatchShouldStop` / `Test-ExecutionLogComplete`. `Invoke-SafeDelete`,
  `Move-ToQuarantine` and `Invoke-QuarantineBatch` take an optional
  `-ExecutionLog` and `-Lot`, record every outcome and refuse further items of a
  lot after a failure; without them nothing changes.

## [1.1.0] - 2026-10-20

### Added

- A fixed denial core (`scripts/denycore.ps1`, `scripts/denycore.json`): other
  accounts' profiles, the profile root, system roots, `Windows\Installer`,
  `Package Cache`, `WindowsApps`, secret-shaped names, live links on the path
  and names with a trailing dot or space are refused. The config only adds.
- Hashed cleanup plans (`scripts/plan.ps1`): `Invoke-SafeDelete` now needs a
  plan item, or `-Exempt` for regenerable caches, and refuses a plan or an item
  that changed since approval. Access denied or unverifiable is `unknown`
  (doubt), never "absent".
- Cross-volume quarantine with a JSONL receipt and `Restore-Quarantine`
  (`scripts/quarantine.ps1`), and allocated-size and free-space measurement
  with a contamination alert (`scripts/measure.ps1`).
- A catalog of recurring cache and log locations (`config/catalog.json`,
  gitignored `config/catalog.local.json`, `references/catalog.md`,
  `scripts/catalog.py`) and the `app-residue` scope that reads it.
- A discovery methodology (`references/discovery.md`) and a pure residue
  classifier (`scripts/owner.py`): a program with an uninstall entry, a service
  or a running process is never a candidate, and "installed owner, idle" is
  information only (`stale_owner_days`).
- `scripts/git_predicates.py`: branch classification (merged, squash-merged,
  remote), bundle-first deletion, orphan worktrees, unpublished commits and a
  live-session guard. New scopes `branches` and `worktrees`.
- New scopes `docker` (images, volumes and build cache by identifier; never a
  collective prune) and `optimize` (trim or defragment only the volumes that
  changed), both outside `all`; and `report`, a dry run of every scope with an
  auditable line per candidate, rendered by `scripts/report.py`.
- A rule that doubt becomes a question: every `review`, `unknown` or user
  decision candidate is asked, and the skill refuses to execute while one has no
  decision.
- New config keys with explicit defaults: `worktree_roots`,
  `live_session_guard`, `docker_keep_images`, `stale_owner_days`,
  `catalog_path`, `catalog_local_path`, `defrag_threshold_percent`.

### Changed

- `git branch -D` is now allowed in exactly one place: the squash-merge section
  of `references/projects.md`, after a verified `git bundle`, rules 1 to 3 and
  the R rule. `SKILL.md`, `SETUP.md` and `README.md` repeat the same sentence,
  and a test pins it. Every other scope and reference still forbids it.
- A closed list of actions applies to every scope: the delete helper, the
  quarantine move, `git branch -d`, `docker rmi` and `docker volume rm` by
  identifier, an age-filtered `docker builder prune` and single-key registry
  removal. `git clean`, `git gc`, `git reflog expire`, `git remote prune`,
  `takeown`, `icacls`, `cipher`, a collective Docker prune and `wsl`
  unregister or shutdown are never run, and a test checks every reference.
  The `claude`, `agents` and `machine` references use the helper instead of
  raw `rm -rf`, `find -delete` and `Remove-Item`; `git fetch` no longer prunes;
  `file-history` is no longer exempt.
- The registry scope may remove a key, under the R rule, one key at a time,
  after its own export; it never asks for elevation or takes ownership.
- The example config lists `drives` as `["C", "D"]`, and `scratch_max_age_days`
  drops from 45 to 30. `.gitignore` keeps `data/` ignored except
  `data/repos.example.json`.
- `Remove-EmptyFolders` and `Test-ProtectedPath` use the denial core;
  `protected_paths` match on path boundaries and accept `*` and `?`.

### Changed (earlier, never released)

- `SKILL.md` is now a router (safety rules, scope table, agent portability);
  each scope's procedure moved to `references/<scope>.md`, and the final
  summary template (`references/output-template.md`) is in Brazilian
  Portuguese.
- A bare `/maintenance` runs nothing: it lists the scopes and asks. `all`
  needs confirmation and excludes `projects`, `system`, `onedrive`,
  `registry`, `organize` and `update-tools`.
- `projects` is safe by default: no `git clean -x` (dry-run list, then
  confirmed `git clean -fd`), no stash, no `git reflog expire`, no
  `git gc --prune=now`, linked worktrees skipped, only branches merged into
  the target deleted with `git branch -d`, original branch restored.
- The target branch is configurable (`target_branch`, default the remote
  default branch) and `protected_branches` is never deleted.
- Section 2.4 is a report built on the workbench `skills_sync.py` preview;
  `synced/` and links are protected, and a broken link is removed only with
  `[IO.Directory]::Delete(path, $false)`.
- The R rule lists its exempt categories explicitly; every other deletion
  needs confirmation.
- New `agents` scope for `~/.codex`, `~/.agents`, `~/.gemini`, `~/.cursor`.
- `secrets_file` replaced by `secrets_check_command`; plaintext
  `credentials.env*` files are reported as residue.
- `winget` upgrades list first and upgrade only approved packages.
- `Import-MaintenanceConfig` no longer falls back to the example config; it
  returns `$null` and scopes report `not configured`.
- `Invoke-SafeDelete` removes a link without recursing into its target.
- The repository hygiene test reads its deny-list from a local, gitignored
  file or environment variable and skips when none is present.

## [1.0.0] - 2026-08-25

Initial public release.

- Config-driven protected paths and tiering targets: every machine-specific
  path (drives, spillover, cold storage, scratch root, game libraries,
  cloud-sync roots, protected paths, tracked tools) moved into
  `config/maintenance.json`, with `config/maintenance.example.json` shipping
  neutral defaults only.
- Size-prefiltered SHA-256 dedup (`scripts/dedup_sha256.py`): candidates are
  grouped by file size before hashing, keeping the tool usable on large trees;
  the JSON output contract is unchanged.
- Thirteen scoped maintenance phases (git repos, Claude Code workspace,
  consistency checks, Windows system cleanup, dev caches, AppData, games,
  cloud-sync dedup, cold storage, empty folders, registry, tiering/organize,
  tool updates), each gated on its own configuration and safe to skip when
  unconfigured.
