# Changelog

## [1.3.0]

Not yet tagged; builds on the untagged 1.2.0 content below.

### Added

- `scripts/host_health.ps1` and nine read-only `scripts/hh_*.ps1` checks under
  the `checks` scope (`references/checks.md`, 3.4): scratch and `TEMP` wiring,
  scheduled-task health (failing result, missing executable, orphan SID),
  ai-memory WAL, listener and excluded port range, `pwsh` profile exit time,
  startup entries and `Image File Execution Options` redirections, Store
  background policy, orphan OneDrive work-account residue, references to a
  missing drive letter, temp growth by name pattern and extra cache roots.
  Twenty-one config keys in `SETUP.md`, section 2. Nothing is changed by them.
- Cross-cutting rule "Done means the real trigger ran" in `references/machine.md`.
- `scripts/run_batch.ps1`, a sharded runner for a large list of owner-decided
  deletions. `Invoke-ShardedBatch` checks the decided file against `-Frozen`
  (its SHA-256), refuses rows that are not exactly `approved` or lack
  `decided_by`, `decided_utc`, an `ok` evidence state, a path action or, for
  `irrecoverable`, the `irrecoverable-accepted` token and
  `-IrrecoverableConfirmedBy`; sorts the rest by `bytes` and deals them
  round-robin to `-Workers` processes (`Get-BatchShards`). Each
  `Invoke-BatchWorker` has its own run id `<run-id>-w<k>` and execution log,
  builds plans of at most `-ChunkSize` (500) items with the live provenance
  hashes, drops an item the builder rejects and rebuilds the plan, runs
  `Invoke-SafeDelete -Stage5` per item, writes a results file and a done list,
  stops its remaining chunks after a failure and refuses to start on a log with
  a failure or an open attempt. A restart skips every id in any done list. The
  work and cold storage folders may not be inside the skill folder.
- `scripts/batch_monitor.ps1`: `Invoke-BatchMonitor` prints one line per
  interval with the free space of `config.drives` and, per shard, its state,
  removed, planned, refused and failed counts and CPU time, flags a shard whose
  counters and CPU did not move as `STALLED`, and exits when every shard ended.
- `neverTouch` catalog entries for live agent tool state that the in-use guard
  cannot see: `agent-cli-plugins`, `agent-cli-settings`,
  `agent-cli-live-sessions`, `codex-auth`, `codex-config`,
  `codex-state-database` and `codex-global-state`. Transcripts keep no entry and
  stay plan items under the R rule.
- `SETUP.md`, section 13: throughput figures, the tuning keys and their price,
  the sharding recipe, resuming, and a list of lessons and pitfalls from a real
  run.

### Changed

- The program-owner check memoizes the normalised location of every uninstall,
  service and process entry (`ConvertTo-OwnerLocation`), and resets the memo
  whenever the owner sources are rebuilt; a delete costs about a quarter of the
  time it did.
- `run_batch.ps1` and `batch_monitor.ps1` are part of the plan's code hash.
- The plugin marketplace cache of the `claude` scope is report-only, since the
  whole `.claude\plugins` tree is `neverTouch`.
- `references/docker.md`: the plan hash is required in apply mode, and an
  anonymous volume with data needs an explicit owner decision.
  `references/projects.md`: `--confirmed-closed` names one repository per
  command, and the cold storage root needs a restricted access list.

## [1.2.0]

Not yet tagged; builds on the untagged 1.1.0 content below.

### Added

- Owner acceptance bound to the tree. `Get-TreeProfile` collects the relative
  paths of every secret-shaped descendant and of every descendant protected
  only by the baseline dev-environment patterns (`node_modules`, `.venv`,
  `site-packages`, `*.dist-info`), and exposes `SecretSetSha256`,
  `DevTreeSetSha256`, `DevTreeCount` and `ProtectedHardCount`;
  `Get-PathSnapshot` carries them. The `rule` tokens
  `secrets-accepted:<sha256>` and `devtree-accepted:<sha256>` lift
  `secret-named-descendants` and `protected-descendants` only while the hash
  equals the live set; otherwise the item is refused as `secrets-set-changed` or
  `devtree-set-changed` by the builder, `Test-PlanItemExecutable` and
  `Invoke-SafeDelete`. A nested `.git` (unless its own token below), deny-core paths, configured protections
  (even one that repeats a baseline pattern), unsafe names, unreadable
  descendants and links are never accepted this way, also under a
  secret-shaped folder. The acceptance binds names (relative paths) plus the
  item's total size and newest last-write time, not file contents, and a token
  is generic for a name set. Each set hash is computed incrementally over
  length-prefixed UTF-8 names; a name with a character below `0x20` makes the
  tree unverifiable.
- Token `gitdirs-accepted:<sha256>`: nested `.git` entries (directories or
  worktree pointer files), directories with the git directory layout (bare
  repositories, `--separate-git-dir` targets) and what is protected only by
  living under them form a
  third bound set (`GitDirSetSha256`, `GitDirCount`, `GitDirPaths`); a mismatch
  is `gitdirs-set-changed`. A `.git` matched by a configured pattern stays hard.
  An item whose root is a repository also needs a meaningful `backup` text (a
  string of 3 to 200 visible characters that is not `none`, `null`, `n/a`, `-`,
  `no`, `nil`, `false` or `0`), else `repository-needs-backup`; the skill records it and never makes or verifies
  the backup, which is the owner's and the coordinator's responsibility. It
  binds names only.
- `Get-OwnerAcceptanceEvidence -Path` returns the lists, the hashes,
  `RootIsRepository` and the tokens to show the owner before they accept.
- The directory delete scans the tree again and walks it with the accepted
  sets: a secret-shaped name, a `.git` entry, a hard-protected path, a
  dev-environment path or a link that the last check did not see stops it as
  `tree-changed`.
- `irrecoverable` items run as `delete` or `empty-dir-delete` when the `rule`
  holds `irrecoverable-accepted` and the caller passes
  `-IrrecoverableConfirmedBy <text>` (new parameter of `Invoke-SafeDelete`,
  `Invoke-SafeDeleteCore`, `Test-PlanItemExecutable` and
  `Assert-PlanItemUnchanged`). Otherwise `irrecoverable-not-confirmed`; other
  actions keep `irrecoverable-not-supported`. The confirmation is a free caller
  string, not checked against `decided_by`: control and format characters are
  removed and it must keep 3 to 120 characters (`irrecoverable-confirmer-invalid`).
  Such an item always needs an execution log, and the cleaned confirmation is
  written to the reason of its `attempt` and `result` lines only when it runs.
- Config key `snapshot_max_entries` (default `200000`, accepted range
  `1000`..`1000000`) for the descendant walk of `Get-PathSnapshot`; the in-use
  probe now walks up to the larger of 200,000 entries and this value.
- Config key `snapshot_budget_seconds` (default `600`, accepted range
  `10`..`7200`): a walk that runs past it leaves the tree unverifiable.

- Rule 5, owner order, for `git_predicates.py delete`. A `git-update-ref-delete` or `git-push-delete` plan item whose `rule` carries the token `owner-order` may delete a branch that rules 1 to 4 cannot prove merged (exclusive commits, archived work). The classification still runs and is kept as `evidence`; only the merge proof is waived. The never-list (protected names, base branch, case variants, checked-out branches, head or base of an open PR, dependabot with an open PR), the remote's default branch, a branch under rebase or bisect in any worktree, `config.protected_branches` (now read by `delete` from `config/maintenance.json`), a missing ref, a moved OID, a failed or unreadable ref, worktree, base or ancestry check, contradictory PR data and a shallow repository (`shallow-repository`) still refuse the item. On an owner-ordered item any `rule` word outside the known tokens refuses the plan (`rule-token-unknown:<id>`).
- Token `no-pr-lookup`, honoured only next to `owner-order`: the owner accepts a deletion when the PR lookup is unavailable (a Bitbucket remote, `gh` failing). Without it such an item is refused with `PR lookup unavailable`. It is honoured only when the lookup is unavailable while the plan is prepared; if the lookup answers, the waiver is dropped and a later lookup failure aborts the item. A lookup with only one of its two halves answering counts as unavailable, and an open PR in the answering half still refuses. With the waiver in force no PR check runs, so an open PR the forge cannot report is not seen. When the lookup does answer at run time, an open or new PR still stops the item.
- Manifest entries record `rule`, `owner_order`, `no_pr_lookup` and the classification `evidence`. `classify_branch_staged` exposes the stage a classification ended in; `classify_branch` output is unchanged.

### Changed

- `plan_branch_deletion` and `execute_deletion_plan` accept rule 5 only when the approval entry for the ref carries the owner order (and the `no_pr_lookup` waiver when used); rule 5 needs no `headRefOid`. `delete_remote_branch` gained `pr_lookup_waived`. Bundle, verify, list-heads, a new restore test for every rule (each bundled ref is fetched into a throwaway bare repository under the cold storage root and must match its OID; on failure the bundle stays and nothing is deleted), manifest re-read, live-session guard, OID-pinned `update-ref -d`, lease-pinned push, execution journal and stop-on-first-failure are unchanged.


- The bare `secrets-accepted` token is ignored: a tree with secret-shaped
  descendants now needs the hashed token at plan build too.
- The report's `irrecoverable` blocker names the acceptance it needs.

## [Unreleased]

Content of the 1.1.0 release, not yet tagged.

### Added

- A fixed denial core (`scripts/denycore.ps1`, `scripts/denycore.json`): other
  accounts' profiles, the profile root, system roots, `Windows\Installer`,
  `Package Cache`, `WindowsApps`, secret-shaped names, live links on the path,
  network paths (unless a share root is listed in `allow_unc` of
  `denycore.json`) and names with a trailing dot or space are refused. The
  config only adds. Access denied or unverifiable is `unknown` (doubt), never
  "absent".
- Hashed cleanup plans, schema 2 (`scripts/plan.ps1`): required hashes of the
  code, the config and the catalog, an optional `frozen_list_sha256`, and per
  item a `decision` (`approved`, `rejected`, `pending`) with `decided_by` and
  `decided_utc`, an `evidence_state` (`ok` or `unknown`) and an
  `approved_identity` checked by shape for every action without a path. Eleven
  action ids: `delete`, `move`, `empty-dir-delete`, `git-branch-delete`,
  `git-update-ref-delete`, `git-push-delete`, `docker-rmi`, `docker-volume-rm`,
  `docker-builder-prune`, `registry-delete` and `task-delete`. The plan signs
  integrity, not the owner's approval: only `approved` items execute, a plan with
  any `pending` item is refused whole (`plan-has-pending`), and the helpers take
  the plan's hash as `-ExpectedPlanSha256`, the owner's confirmation of the final
  list. `-Stage5` marks the final stage (a plan that is 100% approved, with the
  frozen list and the provenance hashes required).
- Guards on `Invoke-SafeDelete`: it needs an approved plan item or `-Exempt` with
  a verified catalog entry (`-CatalogId`), refuses a program-owned path (uninstall
  entry, service or running process, applying the entry's `ownerCheck`) unless
  the catalog marks it regenerable, re-applies the entry's `minAgeDays`, and runs
  a handle guard that refuses a path a process holds open (`in-use`) or that it
  could not scan (`in-use-unknown`). `Move-ToQuarantine` applies the same denial
  core, owner check and handle guard.
- Executors for the actions without a path (`scripts/executors.ps1`):
  `Invoke-PlannedDockerRmi`, `Invoke-PlannedDockerVolumeRm`,
  `Invoke-PlannedDockerBuilderPrune`, `Invoke-PlannedRegistryDelete` and
  `Invoke-PlannedTaskDelete`. Each requires the log and the plan's hash, compares
  the approved identity with the live state, writes the attempt and result lines,
  runs one fixed command as an argument array and verifies the outcome. Registry
  keys and task XML are exported into the run's log folder before removal.
- A per-item, write-ahead execution log (`scripts/execution_log.ps1`,
  `references/execution-log.md`): append-only JSONL with an `attempt` line before
  each action and a `result` line after it, secret-shaped paths recorded only as
  a count and a short hash, repair of a truncated last line,
  `Test-BatchShouldStop`, `Test-ExecutionLogComplete` and
  `Resolve-ExecutionLogAttempt` to settle an open attempt. `New-ExecutionLog`
  refuses a root under a cloud-sync root. `Invoke-SafeDelete`,
  `Move-ToQuarantine`, `Invoke-QuarantineBatch` and `Remove-Quarantine` take
  `-ExecutionLog` and `-Lot`, refuse further items of a lot after a failure or an
  open attempt, and refuse to run without a log unless `require_execution_log` is
  `false`.
- Cross-volume quarantine with a JSONL receipt, `Restore-Quarantine` and
  `Remove-Quarantine` (`scripts/quarantine.ps1`), driven by an approved `move`
  plan item, and allocated-size and free-space measurement with a contamination
  alert (`scripts/measure.ps1`).
- A catalog of recurring cache and log locations (`config/catalog.json`,
  gitignored `config/catalog.local.json`, `references/catalog.md`,
  `scripts/catalog.py`) and the `app-residue` scope that reads it. Entries that
  share a parent with data that is not regenerable (Poetry, Gradle, the Claude
  desktop app) name the safe children and mark the dangerous sibling
  `neverTouch`.
- A discovery methodology (`references/discovery.md`) and a pure residue
  classifier (`scripts/owner.py`): a program with an uninstall entry, a service
  or a running process is never a candidate, and "installed owner, idle" is
  information only (`stale_owner_days`). The discovery reference also defines the
  simulation protocol: only a fetch without prune, a throwaway clone outside
  every target and sync root, and the files in the report folder are written, and
  free space is measured before and after.
- `scripts/git_predicates.py`: branch classification (merged, squash-merged,
  remote), plan-gated bundle-first deletion (`delete` needs `--plan`,
  `--expected-plan-sha256`, `--execution-log` and `--cold-storage-root`, has no
  `--branch`, and refuses an item whose ref moved), orphan worktrees,
  unpublished commits and a live-session guard, plus a cold-storage gate (outside
  git, outside cloud-sync roots, no broad read grant). New scopes `branches` and
  `worktrees`.
- New scopes `docker` (images, volumes and build cache by identifier; never a
  collective prune) and `optimize` (trim or defragment only the volumes that
  changed), both outside `all`; and `report`, a dry run of every scope with an
  auditable line per candidate, rendered by `scripts/report.py`.
- A rule that doubt becomes a question: every `review`, `unknown` or user
  decision candidate is asked, and a plan with an undecided item is refused.
- New config keys with explicit defaults: `worktree_roots`,
  `live_session_guard`, `docker_keep_images`, `registry_delete_allow`,
  `stale_owner_days`, `catalog_path`, `catalog_local_path`,
  `defrag_threshold_percent`, `require_execution_log`, `in_use_guard`,
  `in_use_max_pending`, `in_use_budget_seconds` and `in_use_cache_seconds`.
- `SETUP.md`: guidance on least privilege (simulate in a normal session, elevate
  only the steps that need it, in separate batches), an optional `PreToolUse`
  hook that blocks the forbidden commands (not installed by the skill), the
  executors by action, the approval token, and section 12, a walk-through from
  `report` to a first batch (the formats of the three report inputs, building the
  plan after the owner's answers, delete, move, the executors, branches, logs and
  resuming). `docs/design-notes.md` lists the known limitations and residual
  risks.
- Consistency tests: every plan action id appears in the closed action list of
  `SKILL.md` and has an executor or a documented manual path, no forbidden command
  appears in a reference, a script or a code example, the key phrase on forced
  branch deletion is identical in three files, and every PowerShell function,
  parameter and Python option that a documentation example shows exists in the
  scripts.

### Changed

- `SKILL.md` no longer pre-authorizes `Bash` and `PowerShell` in
  `allowed-tools`; it lists `Read`, `Write` and `AskUserQuestion`, and says that
  `Write` is for the work folder only.
- A closed list of actions applies to every scope and names the real commands
  and the function that runs each one: the delete helper, the quarantine move,
  `empty-dir-delete` for an empty folder, the OID-pinned `git update-ref -d` and
  the lease-pinned `git push <remote> --delete` through `git_predicates.py
  delete`, `docker rmi` and `docker volume rm` by identifier, an age-filtered
  `docker builder prune`, single-key registry removal after its own export and
  one scheduled task whose executable is gone. A typed `git branch -d` is a
  manual action of the user that no helper runs. `git clean`, `git gc`,
  `git reflog expire`, `git remote prune`, worktree changes, `takeown`, `icacls`,
  `cipher`, a collective Docker prune and `wsl` unregister or shutdown are never
  run, and a test checks every reference, script and code example.
- The forced form of branch deletion is allowed in exactly one place: the squash-merge section of
  `references/projects.md`, after a verified `git bundle`, rules 1 to 3 and the
  R rule, and only as a manual action of the user: the skill and its helper never
  type it. `SKILL.md`, `SETUP.md` and `README.md` repeat the same sentence, and a
  test pins it. Every other scope and reference still forbids it.
- `-Exempt` needs a verified catalog entry (`-CatalogId`) and deletes exactly the
  folder the entry names; the catalog defaults to `config.catalog_path`. A step
  without an entry runs as a plan item. The R rule's only exemption is that
  delete.
- `Remove-EmptyFolders` only lists candidates; each folder goes through its own
  `empty-dir-delete` item and is refused if it is no longer empty.
- The registry scope removes a key, or a scheduled task whose executable is gone,
  under the R rule, one item at a time, through its executor and after its own
  export; it never asks for elevation or takes ownership. BCD entries and orphan
  profile keys are report-only.
- `all` is destructive and needs its list confirmed: it includes `claude`,
  `agents`, `checks`, `dev-caches`, `appdata`, `app-residue`, `games`,
  `cold-storage` and `empty-folders`, and excludes `projects`, `branches`,
  `worktrees`, `docker`, `system`, `onedrive`, `registry`, `organize`,
  `update-tools`, `optimize` and `report`.
- Dehydration, compression, junctions, relocation of caches, the removal of
  plaintext secret files and the truncation of logs are no longer steps of the
  skill: it reports them and the user acts. Advice to end processes that hold a
  path is gone; the holder is reported instead.
- `SKILL.md` is now a router (safety rules, scope table, agent portability);
  each scope's procedure moved to `references/<scope>.md`, and the final
  summary template (`references/output-template.md`) is in Brazilian
  Portuguese. A bare `/maintenance` runs nothing: it lists the scopes and asks.
- `projects` is safe by default: no `git clean`, no stash, no `git reflog expire`,
  no `git gc`, linked worktrees skipped, only branches proven merged deleted from
  an approved plan, `git fetch` without prune, original branch restored.
  `file-history` is no longer exempt, and the `claude`, `agents` and `machine`
  references use the helper instead of raw `rm -rf`, `find -delete` and
  `Remove-Item`.
- The target branch is configurable (`target_branch`, default the remote default
  branch) and `protected_branches` is never deleted.
- Section 2.4 is a report built on the workbench `skills_sync.py` preview;
  `synced/` and links are protected, and a broken link is removed only with
  `[IO.Directory]::Delete(path, $false)`. `Invoke-SafeDelete` removes a link
  without recursing into its target.
- `winget` upgrades list first and upgrade only approved packages.
- New `agents` scope for `~/.codex`, `~/.agents`, `~/.gemini`, `~/.cursor`;
  `secrets_file` replaced by `secrets_check_command`, and plaintext
  `credentials.env*` files are reported as residue.
- `Import-MaintenanceConfig` no longer falls back to the example config; it
  returns `$null` and scopes report `not configured`. `Test-ProtectedPath` uses the
  denial core, and `protected_paths` match on path boundaries and accept `*` and
  `?`.
- The example config lists `drives` as `["C", "D"]`, and `scratch_max_age_days`
  drops from 45 to 30. `.gitignore` keeps `data/` ignored except
  `data/repos.example.json`. The repository hygiene test reads its deny-list from
  a local, gitignored file or environment variable and skips when none is present.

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
