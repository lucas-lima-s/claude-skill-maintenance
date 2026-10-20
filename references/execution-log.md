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
profile root, secret-shaped names, links) or that does not exist. The file is
kept when the same run id is opened again.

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

## When to stop

`Test-BatchShouldStop -Log <log> -Lot <lot>` is true after any `failed` or
`unknown` entry in that lot, and for every lot when the log has an unreadable
line. `Invoke-SafeDelete`, `Move-ToQuarantine` and `Invoke-QuarantineBatch`
accept `-ExecutionLog <log>` and `-Lot <lot>`; with a log they check this before
acting, refuse with `batch-stopped` once the lot stopped, and record every
outcome. The result gains `Logged`, `LogError` and `BatchStopped`. A write
failure sets `Logged` to false and `BatchStopped` to true: stop the batch.
Without `-ExecutionLog` nothing changes. Verify the effect of each batch before
opening the next lot, and open a new lot only after the cause of a stop is
understood.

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
