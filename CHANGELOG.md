# Changelog

## [Unreleased]

### Changed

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

- Config-driven protected paths and tiering targets — every machine-specific
  path (drives, spillover, cold storage, scratch root, game libraries,
  cloud-sync roots, protected paths, tracked tools) moved into
  `config/maintenance.json`, with `config/maintenance.example.json` shipping
  neutral defaults only.
- Size-prefiltered SHA-256 dedup (`scripts/dedup_sha256.py`) — candidates are
  grouped by file size before hashing, keeping the tool usable on large trees;
  the JSON output contract is unchanged.
- Thirteen scoped maintenance phases (git repos, Claude Code workspace,
  consistency checks, Windows system cleanup, dev caches, AppData, games,
  cloud-sync dedup, cold storage, empty folders, registry, tiering/organize,
  tool updates), each gated on its own configuration and safe to skip when
  unconfigured.
