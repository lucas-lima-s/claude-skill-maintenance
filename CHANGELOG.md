# Changelog

## [Unreleased]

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
