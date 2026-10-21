# Recurring cache and log catalog

A versioned list of locations that regenerate or rot on their own: caches, logs, crash dumps, updater leftovers, applied installers and build artifacts. Each cleanup run reads it instead of rediscovering the same folders. The catalog only nominates paths; the owner check, the age rule, the plan and the deletion helper still decide what happens to them.

Files:

- `config/catalog.json`: tracked, public, generic entries only (`config.catalog_path`).
- `config/catalog.local.json`: gitignored, entries specific to one machine (`config.catalog_local_path`).
- `scripts/catalog.py`: `load_catalog(path, local_path, forbidden_terms, today)`, `validate_catalog`, `match_entries(paths, catalog, today, now, env)`. It is a library with no command line: the coordinator imports it from Python.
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
| `ownerCheck` | `process`, `uninstall`, `none` | Applied by `Invoke-SafeDelete -Exempt`, which refuses with `program-owned`. `process`: refuses when a running process image sits under the path, or when the owner scan failed or could not be verified. `uninstall`: refuses for any owner (an uninstall entry whose install location contains or is inside the path, a service or a running process). `none`: never refuses. |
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

Re-verifying means repeating the evidence for that entry on a real machine, then updating `lastVerified`. Promoting a draft means the same evidence plus changing `status`. Never change either field without the check. Every `lastVerified` in the tracked file records a review pass of the entry, not a live scan on your machine: repeat the evidence on a real machine before you trust an entry.

`match_entries` returns one result per matched folder with a decision:

- `never-touch`: the entry is `neverTouch`, or a `neverTouch` entry matches an ancestor or a descendant of the path. Always wins. The delete helper applies the same rule (`never-touch:<entry id>`).
- `denied`: the path has a secret shape or is a placeholder root.
- `vetoed`: a file is newer than `minAgeDays` (the newest one is named in the reason), a link or reparse point is inside, or something could not be read. Failure to read is doubt, never a candidate.
- `candidate`: verified, fully aged, nothing vetoed. The delete helper still applies `ownerCheck` and, for a non-exempt item, the deletion plan.
- `report-only`: draft or stale.

When several entries match the same folder, the strictest decision is returned and every entry id is listed.

## Adding an entry

1. Find the location on a real machine and record the evidence: size, last write, owning program, and how it regenerates.
2. Write a generic pattern with a placeholder. A tracked entry may name a widely used developer tool or an operating-system or hardware vendor component, meaning a generic cache that every user of that tool has. If the folder name identifies a person, an employer, a client, a repository, an account, a game or a drive, the entry is machine-specific: put it in the local file instead.
3. Pick the smallest `type`, the longest honest `minAgeDays`, and the strictest `ownerCheck` that applies. Use `neverTouch` for things that look like caches but are not (application data, repair caches, tool environments).
4. Start as `draft` unless you completed the evidence in step 1 today. Set `lastVerified` to the check date.
5. Run the tests. The DELETE and KEEP fixtures for the new entry are generated from its pattern; the scan of the tracked file rejects drive letters, `Users` paths and the deny-list terms from `hygiene.local.toml`.

## What `-Exempt` requires

`Invoke-SafeDelete -Path <path> -Exempt -CatalogId <id> -ExecutionLog <log> -Lot <lot>` is the only exempt delete (the log arguments are required unless `config.require_execution_log` is `false`). It is accepted only when all of this holds, otherwise it answers `REFUSED` with the reason:

- the catalog named by `config.catalog_path` has exactly one entry with that id, with `exempt: true`, `neverTouch: false`, `status: verified`, a pattern and a type (`exempt-not-in-catalog`, `exempt-entry-invalid`). `-CatalogPath` is optional, defaults to `config.catalog_path` and must equal it (`catalog-path-mismatch`);
- `lastVerified` is a valid date at most 180 days old (`exempt-stale`);
- the resolved path matches the entry's pattern, anchored to the whole path (`exempt-not-in-catalog`): the helper deletes exactly the folder the entry names, never a child of it;
- every file under the path is older than the entry's `minAgeDays` (`exempt-age`), and nothing inside is unverifiable, a secret shape, a live link or protected (`unverifiable-descendants`, `secret-named-descendants`, `links-not-unlinked`, `protected-descendants`);
- the entry's `ownerCheck` does not refuse (`program-owned`, see the table above), and no process holds the path open (`in-use`, `in-use-unknown`): the handle scan is backed by an exclusive-open probe of a bounded sample of the files (`in_use_probe_max_files`).

What the helper does not see: any entry in `config.catalog_local_path`, which `scripts/catalog.py` alone reads. Every `neverTouch` entry of `config.catalog_path` is enforced by the helper itself: a path that one of them matches, or whose ancestor or descendant one matches, is refused as `never-touch:<entry id>` for `-Exempt`, plan items and quarantine moves, and a catalog that cannot be read or has an entry without a boolean `neverTouch` is refused as `catalog-invalid`. Pass `-Exempt` only for a path that `match_entries` returned as `candidate`; a path it returned as `never-touch` is never passed, even when a broader exempt entry also matches it. A machine-specific exempt entry therefore needs `config.catalog_path` pointed at a catalog you own, and changing that key changes the config hash recorded in every plan.

A step that has no entry in the catalog is not exempt: its items go through a plan, the R rule and the owner's `decision` like any other. A plan item that sits under a program-owned path proceeds only when its `catalog_id`, or an `artifact-of:<id>` token in its `rule`, names a verified catalog entry whose type is `cache`, `log`, `dump`, `updater`, `installer` or `build-artifact`.

## Entries that only nominate

- `vscode-obsolete-extensions` matches every installed extension folder and is a `draft`, so it only reports. The editor records superseded extensions as keys of the `.obsolete` file in `%USERPROFILE%\.vscode\extensions`. Read that file first: a folder is a nomination only when its name is listed there, and an unlisted match is never a candidate. A draft cannot become a candidate without that listing check, so do not promote it.
- `vscode-interrupted-extension-install` matches the dot-prefixed UUID folders of an interrupted install. Installed extensions never start with a dot, and a folder with a file newer than 30 days is vetoed (a live install).
- `gradle-caches` is a `draft` until it is checked on a live scan.

## Never-touch siblings of a cache

Some caches share a parent with data that is not regenerable. The pattern then names the safe children and a `neverTouch` entry names the dangerous one, so the parent is never a target.

- Poetry: `pypoetry\Cache\cache` and `pypoetry\Cache\artifacts` are caches; `pypoetry\Cache\virtualenvs` holds the project virtual environments and is `neverTouch`. Nothing matches `pypoetry\Cache` itself.
- Gradle: `.gradle\wrapper\dists`, `.gradle\daemon` and `.gradle\caches` are caches; `gradle.properties`, `init.d` and `scripts` are `neverTouch`. Nothing matches `.gradle` itself or `.gradle\wrapper`.

## Live agent tool state

The in-use guard only sees files a process holds open. An agent CLI loads its plugins, settings and session state and then closes the files, so a deletion passes the guard and breaks every running session. Such trees are `neverTouch`, which also refuses every folder above them:

- `agent-cli-plugins` (`.claude\plugins`, including its cache), `agent-cli-settings` (`.claude\settings*.json`) and `agent-cli-live-sessions` (`.claude\sessions`, the registry of running sessions).
- `codex-auth` (`.codex\auth.json`), `codex-config` (`.codex\config.toml`), `codex-state-database` (`.codex\sqlite`) and `codex-global-state` (`.codex\.codex-global-state.json`).

Transcripts are not live state: `.claude\projects` and `.codex\sessions` have no entry, so their old files stay plan items under the R rule (an owner-accepted `irrecoverable` item). Add an entry here for any other tool whose deletion breaks a live session.

## Command items are not catalog entries

The catalog only matches paths. Cleanup actions that have no path, such as `nvm uninstall <version>` or `poetry cache clear`, are recorded as plan items with `kind: command` and the measured target size. They never match a glob, the catalog does not nominate them, and the cross-check against a candidate list treats them as a manual authorized action (R20), not as a catalog gap. Do not add path patterns to imitate them.

## Local findings stay in a gitignored file

The tracked catalog is published. Anything that names a person, an employer, a company tool, a repository, a client, an account, a game or a drive belongs in `config/catalog.local.json` (gitignored; add it to `.gitignore` before creating it). It uses the same format and the same validator, so a secret shape or a path outside the placeholders still fails to load. Pass it as the second argument of `load_catalog`; ids must not collide with tracked ids, and the forbidden-term scan covers the tracked file only. Local entries nominate candidates through `match_entries` and reports, but they never enable `-Exempt`, because no PowerShell script reads `config.catalog_local_path`.
