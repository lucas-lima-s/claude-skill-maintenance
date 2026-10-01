# Scope `update-tools`

Opt-in only, never part of `all`: pulling code mid-cleanup must never be
implicit.

## 13.1 Git-backed skills

Discover the real skill repositories as in 3.3 of `references/checks.md`
(resolve link targets; never assume copies under `~/.claude/skills`). For each:

1. `git -C <dir> fetch --quiet`
2. `git -C <dir> status --porcelain`
   - Dirty: skip the pull, report `<skill>: local changes, skipped`. Never
     stash or discard local edits.
   - Clean: `git -C <dir> pull --ff-only`. If it fails (diverged history),
     report and skip; never force.
3. Report `up-to-date`, `pulled N commits` or `skipped (dirty/diverged)`.

## 13.2 Configured tool versions

Loop over `config.tools[]` (`{"name": "...", "version_command": "...",
"github_repo": "owner/name"}`). Report-only, never replace a binary:

1. Run `version_command` for the installed version.
2. Compare with the latest GitHub release tag of `github_repo`.
3. If newer, report `<name>: vX.Y.Z (N behind, <url>)`.

Skip when `config.tools` is empty.

## 13.3 Winget package upgrades

1. List first: `winget upgrade --include-unknown`. Show the table.
2. Ask which packages to upgrade (all, a subset, or none). Agreements are
   accepted only for the packages the user approved.
3. Upgrade each approved package from an elevated shell:
   `winget upgrade --id <id> --exact --accept-source-agreements --accept-package-agreements`.
   Run this step last; it can restart apps.
4. If a package breaks the run, propose `winget pin add <id>` and continue.
5. Report upgraded and failed counts.
