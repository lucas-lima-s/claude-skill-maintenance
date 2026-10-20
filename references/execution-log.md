# Execution log

Read `SKILL.md` first. Every destructive batch records one line per item in an
append-only JSONL file, so a run can be audited, resumed and stopped on the
first failure. Helpers live in `scripts/execution_log.ps1` (dot-sourced by
`scripts/cleanup_helpers.ps1`).

## Where it lives

`<cold_storage_root>\maintenance\<run id>\execution-log.jsonl`, for example
`<cold_storage_root>\maintenance\2026-10-20\execution-log.jsonl`. Keep it on the
cold-storage volume, never inside a cloud-sync folder, and never in the
repository. `New-ExecutionLog -Root <cold_storage_root> -RunId <run id>` creates
it and refuses a root that the deny core denies (drive root, system roots,
profile root, secret-shaped names, links), that sits under a cloud-sync root
(`root-synced`; `-SyncRoots` overrides the default roots from the environment)
or that does not exist. The file is kept when the same run id is opened again.
Registry exports and scheduled-task XML written by the executors land in the
same run folder, next to the log. Use a separate run id for the git branch
deletions (see "When to stop").

## Format

One JSON object per line, UTF-8 without a byte order mark, LF line ends, ASCII
only (non-ASCII is escaped). Written with `FileMode.Append` and flushed to disk
on close. Fields:

| Field | Meaning |
|---|---|
| `schema` | Always `1`. |
| `utc` | UTC time of the entry. |
| `run_id` | The run folder name. |
| `lot` | The batch name (letters, digits, `.`, `_`, `-`). |
| `action` | `delete`, `move`, `quarantine`, `branch-delete`, `docker-rm`, `registry-remove`, `task-remove` or `skip`. |
| `status` | `ok`, `skipped`, `failed`, `refused` or `unknown`. |
| `plan_item_id` | The plan item this entry settles, or `null`. |
| `bytes` | Size of the item when known, else `null`. Only `ok` entries count as recovered. |
| `path`, `backup` | The target and the backup that makes it recoverable, or `null`. |
| `path_redacted`, `backup_redacted` | `true` when the value had a secret shape. The literal is then never written; the entry carries `path_segments` and `path_sha256_12` (or the `backup_` equivalents) instead. |
| `reason` | Short code or message, control characters removed, at most 240 characters. A redacted path inside it becomes `<path>`. |
| `attempt_id`, `phase` | Only on the lines of a write-ahead attempt: the id (8 to 64 letters, digits or `-`) shared by its lines, and `attempt`, `result` or `reconciled`. |

The `action` names are a closed, coarser set than the plan action ids:

| Plan action | Log `action` | Written by |
|---|---|---|
| `delete`, `empty-dir-delete` | `delete` | `Invoke-SafeDelete`, `Remove-Quarantine` |
| `move` | `quarantine` | `Move-ToQuarantine`, `Invoke-QuarantineBatch` |
| `git-update-ref-delete`, `git-push-delete`, `git-branch-delete` | `branch-delete` | `git_predicates.py delete` |
| `docker-rmi`, `docker-volume-rm`, `docker-builder-prune` | `docker-rm` | `Invoke-PlannedDockerRmi`, `Invoke-PlannedDockerVolumeRm`, `Invoke-PlannedDockerBuilderPrune` |
| `registry-delete` | `registry-remove` | `Invoke-PlannedRegistryDelete` |
| `task-delete` | `task-remove` | `Invoke-PlannedTaskDelete` |

`git-branch-delete` appears for completeness only: no helper runs it, because a
typed `git branch -d` is a manual action of the user.

## Write-ahead attempts

Before it acts, `Invoke-SafeDelete`, `Move-ToQuarantine`, `Remove-Quarantine`
and every `Invoke-Planned*` executor append an `attempt` line (status `unknown`,
reason `attempt`, or the cutoff and size summary for a build-cache removal, or
`attempt; irrecoverable-confirmed-by: <text>` for an `irrecoverable` delete) with a new
`attempt_id`, and only then act. If that line cannot be written, the item is refused as `intent-not-logged`
and nothing is touched. After the action the same id gets a `result` line with
the real outcome. A crash between the two leaves an open attempt, which stops its
lot. Settle it only after checking the real state of the path:
`Resolve-ExecutionLogAttempt -Log <log> -AttemptId <id> -Outcome <ok|skipped|failed> -Reason <text>`
appends a `reconciled` line that closes it. A reason is required.

## Required by default

`config.require_execution_log` defaults to `true` (also without a config, or
with an unreadable one). Without `-ExecutionLog`, `Invoke-SafeDelete` and
`Move-ToQuarantine` answer `log-required` and do nothing. Only a literal `false`
in the config lets them run unlogged, which is for tests and throwaway runs.
The executors (`Invoke-Planned*`) and `git_predicates.py delete` ignore that
switch: they always need a log.

## When to stop

`Test-BatchShouldStop -Log <log> -Lot <lot> [-PlanSha256 <hash>]` is true after
any `failed` or `unknown` entry in that lot or in any lot that recorded the same
`plan_sha256`, while one of those attempts is still open, and for every lot when
the log has an unreadable line. `Invoke-SafeDelete`, `Move-ToQuarantine`,
`Invoke-QuarantineBatch`, `Remove-Quarantine` and the executors accept
`-ExecutionLog <log>` and `-Lot <lot>`; with a log they check this before
acting, refuse with `batch-stopped` once the lot stopped, and record every
outcome. The result gains `Logged`, `LogError` and `BatchStopped`. A write
failure sets `Logged` to false and `BatchStopped` to true: stop the batch.
Verify the effect of each batch before opening the next lot, and open a new lot
only after the cause of a stop is understood.

## Resuming after a failure

`Resolve-ExecutionLogAttempt` closes only an open attempt (a crash left an
`attempt` line without a result): check the real state of the target first.
A `failed` or `unknown` result line is never erased, so it keeps blocking the
lot and every lot of the same plan hash. To retry, the coordinator rebuilds the
plan (a new `plan_sha256`), the owner approves the new hash as the token, and
the retry runs in a new lot. A corrupt line in the middle of the log stops every
lot of that log: start a new run id. `git_predicates.py delete` uses its own
journal check, `ExecutionJournal.should_stop`, which ignores lots: any failure
or open attempt anywhere in the file stops it, so give the branch deletions
their own run log instead of the one the other batches use.
`Restore-Quarantine` writes nothing to the log; its receipt is the record.

## Reading it

- `Get-ExecutionLogSummary` counts entries by lot and status and sums recovered
  bytes.
- `Test-ExecutionLogComplete -Log <log> -Plan <plan>` is complete only when every
  plan item has a final entry (`ok`, `skipped`, `failed` or `refused`) as its
  last entry. A missing item or a last entry of `unknown` is `incomplete`.

## Crash safety

A crash can leave a last line without its newline. The next write completes it
when it is a whole entry, otherwise discards the fragment and first writes an
`unknown` entry with reason `truncated-tail-discarded`, so the lot still stops.
Earlier lines are never rewritten.
