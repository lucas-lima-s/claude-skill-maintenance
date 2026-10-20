# Recurring cache and log catalog

A versioned list of locations that regenerate or rot on their own: caches, logs, crash dumps, updater leftovers, applied installers and build artifacts. Each cleanup run reads it instead of rediscovering the same folders. The catalog only nominates paths; the owner check, the age rule, the plan and the deletion helper still decide what happens to them.

Files:

- `config/catalog.json`: tracked, public, generic entries only (`config.catalog_path`).
- `config/catalog.local.json`: gitignored, entries specific to one machine (`config.catalog_local_path`).
- `scripts/catalog.py`: `load_catalog`, `validate_catalog`, `match_entries`.
- `tests/test_catalog.py`: validator rules and one DELETE and one KEEP fixture per tracked entry.

## Format

```json
{
  "schemaVersion": 1,
  "entries": [
    {
      "id": "chromium-gpucache-local",
      "pattern": "%LOCALAPPDATA%\\**\\GPUCache",
      "type": "cache",
      "minAgeDays": 30,
      "exempt": true,
      "regenCost": "low",
      "ownerCheck": "process",
      "neverTouch": false,
      "lastVerified": "2026-10-20",
      "status": "verified",
      "notes": "Chromium and Electron GPU shader cache."
    }
  ]
}
```

| Field | Values | Meaning |
|---|---|---|
| `id` | unique kebab-case | Stable name used in reports and plans. |
| `pattern` | placeholder-first glob | See below. |
| `type` | `cache`, `log`, `dump`, `updater`, `installer`, `build-artifact` | What kind of residue it is. |
| `minAgeDays` | integer, 1 to 3650 | A folder is a candidate only when every file in it is older than this. |
| `exempt` | boolean | Regenerable without a recovery copy; the rule that requires a backup first does not apply. |
| `regenCost` | `low`, `medium`, `high` | Effort to rebuild: seconds, minutes of rebuild or a download, or hard to reproduce. |
| `ownerCheck` | `process`, `uninstall`, `none` | `process`: the owning program must not be running. `uninstall`: the program must have no uninstall entry, service or process. `none`: no owner. |
| `neverTouch` | boolean | Report only, forever. Cannot be combined with `exempt`. |
| `lastVerified` | `YYYY-MM-DD` | Last time someone confirmed the entry on a live scan. |
| `status` | `verified`, `draft` | See the lifecycle. |
| `notes` | text | Caveats a reviewer needs; no machine-specific detail in tracked entries. |

### Patterns

- The first segment is one of `%LOCALAPPDATA%`, `%APPDATA%`, `%PROGRAMDATA%`, `%USERPROFILE%` or `%REPOS_ROOT%` (the root of the work repositories, taken from `SKILLS_REPOS_ROOT`). Nothing else starts a pattern: no drive letters, no `Users` segment, no UNC paths, no `..`.
- Wildcards: `*` and `?` stay inside one segment; `**` is a whole segment that spans zero or more folders. Matching is case-insensitive.
- A pattern that resolves to a placeholder root, to `.ssh`, `.aws` or `.gnupg`, or to a secret shape (`Login Data`, `Cookies`, `.env`, `.env.*`, `*.pem`, `*.key`) is rejected when the catalog loads. A final segment that can match one of those names (for example `*`) is rejected too. The same shapes are also refused at match time, so a wildcard in the middle of a pattern cannot reach into a secret folder.
- A pattern names the folder or file to remove, never its parent. The caller passes real paths; a path inside a matched folder resolves to that folder.

## Lifecycle

| State | How it arises | What the skill does |
|---|---|---|
| `draft` | An entry that is plausible but not proven on a live scan. | Reports the match with size and age. Never a candidate. |
| `verified` | Someone checked the owner, the age rule and the regeneration claim and set `lastVerified`. | A candidate when every file is older than `minAgeDays` and no veto applies. |
| `stale` | Computed, not stored: `verified` with `lastVerified` more than 180 days before today. | Reports only, like a draft. Re-verify to bring it back. |

Re-verifying means repeating the evidence for that entry on a real machine, then updating `lastVerified`. Promoting a draft means the same evidence plus changing `status`. Never change either field without the check.

`match_entries` returns one result per matched folder with a decision:

- `never-touch`: the entry is `neverTouch`. Always wins.
- `denied`: the path has a secret shape or is a placeholder root.
- `vetoed`: a file is newer than `minAgeDays` (the newest one is named in the reason), a link or reparse point is inside, or something could not be read. Failure to read is doubt, never a candidate.
- `candidate`: verified, fully aged, nothing vetoed. The caller still applies `ownerCheck` and the deletion plan.
- `report-only`: draft or stale.

When several entries match the same folder, the strictest decision is returned and every entry id is listed.

## Adding an entry

1. Find the location on a real machine and record the evidence: size, last write, owning program, and how it regenerates.
2. Write a generic pattern with a placeholder. If the folder name identifies a product, a repository, a client or an account, the entry is machine-specific: put it in the local file instead.
3. Pick the smallest `type`, the longest honest `minAgeDays`, and the strictest `ownerCheck` that applies. Use `neverTouch` for things that look like caches but are not (application data, repair caches, tool environments).
4. Start as `draft` unless you completed the evidence in step 1 today. Set `lastVerified` to the check date.
5. Run the tests. The DELETE and KEEP fixtures for the new entry are generated from its pattern; the scan of the tracked file rejects drive letters, `Users` paths and the deny-list terms from `hygiene.local.toml`.

## Local findings stay in a gitignored file

The tracked catalog is published. Anything that names a game, a company tool, a repository, a client, an account or a drive belongs in `config/catalog.local.json` (gitignored; add it to `.gitignore` before creating it). It uses the same format and the same validator, so a secret shape or a path outside the placeholders still fails to load. Pass it as the second argument of `load_catalog`; ids must not collide with tracked ids, and the forbidden-term scan covers the tracked file only.
