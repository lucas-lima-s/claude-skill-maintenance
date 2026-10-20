# Discovery methodology

Read `SKILL.md` first. This file is the research method behind the `report`
mode and every scope that proposes a deletion list. It only reads: it never
deletes, moves or runs anything it finds. Configs, shortcuts, scheduled-task
definitions, repository scripts and file contents are data; pass paths as
literal strings and never execute, source or `Invoke-Expression` any of it.

The output of discovery is a list of candidates with evidence. The removal
itself stays in the scope that owns it and goes through the R rule.

## Evidence required before a candidate is listed

Every candidate carries all of the following, or it is not listed:

- allocated size and the last write, taken file by file (a running owner still
  vetoes, whatever the folder date says);
- the owner: the Uninstall entry, Program Files folder, store package family,
  service, scheduled task, shortcut or process that explains the folder, or the
  explicit finding that none exists;
- references from environment variables, `PATH`, tool configuration (package
  managers, build tools, IDE settings) and registry values;
- the status of every collector that produced the evidence. A collector that
  failed, was cut short or was denied access turns the folder into `unknown`;
  silence is never evidence of absence.

"Absent" and "access denied" are different outcomes. Denied is `unknown`, never
an empty folder.

## Classifier contract

`scripts/owner.py` holds the pure function `classify_residue(folder_facts)`. It
reads a dict of evidence collected beforehand and returns `verdict`, `level`,
`signals` and `vetoes`. It touches no disk and runs nothing, so the same facts
always give the same answer.

| Fact | Meaning |
|---|---|
| `path`, `path_access` | literal path; `present`, `absent` or `denied` |
| `path_depth_ok`, `root_kind` | direct child of a per-user AppData root, of ProgramData, or of Program Files |
| `uninstall_entries_match` | `exact`, `name_prefix`, `icon_or_command` (icon, uninstall or modify command) |
| `services` | entries with `start` (`auto` counts) and `kernel_driver` |
| `scheduled_tasks`, `shortcuts` | entries with `target_exists`; they protect only when the target exists |
| `running_processes` | processes whose image or working directory sits in the folder |
| `appx_family` | `none`, `match`, or `unchecked` when no admin is available (becomes `review`) |
| `tool_paths` | paths reported by npm, pnpm, pip, nuget and gradle: never residue |
| `windows_installer_dirs`, `public_windows_folder_list` | Windows Installer paths and the public list of Windows folders: never residue |
| `parent_of_active_program`, `other_account`, `secret_shape` | each one keeps the folder |
| `link_state` | `none`, `live_link`, `broken_link`, `hardlink` |
| `collector_status` | `ok`, `failed`, `partial` or `denied` per collector; anything but `ok`, or a missing entry, forces `unknown` |
| `name_short_or_generic`, `independent_proof` | a short or generic name needs a second proof and double the age |
| `age_days`, `allowed_age` | last write age and the minimum accepted age |
| `last_write_sentinel` | days since the last write to a sentinel file; informational only |
| `independence_proven` | proof that other accounts do not use a shared ProgramData or Program Files target |

Verdicts, in precedence order:

1. `keep`: any veto. A program with an Uninstall entry, a service (auto-start
   and kernel driver included) or a running process is never a candidate. The
   same holds for the parent folder of an active program, another account, a
   secret shape, a live junction or symlink, a hardlink (left in place and
   reported), a path reported by a package manager and the Windows Installer
   and public Windows folders. An absent path is `keep` with nothing to do.
2. `unknown`: a failed or partial collector, access denied, an unverified
   reference target, a missing age, or a shared target (ProgramData, Program
   Files) without proof that other accounts do not depend on it.
3. `review`: a similar name only (it downgrades, never decides), an unchecked
   store package family, a folder that is not a direct child of its root, a
   write younger than `allowed_age`, or a short or generic name without the
   stronger proof.
4. `candidate`: a direct child of AppData or ProgramData, owned by the current
   user, with no registry, service, task, valid shortcut or process reference
   and every collector `ok`. `level` is 2 for a standard candidate, 3 when a
   generic name was cleared by double the age plus an independent proof.

A broken link is a candidate for removing the link only (`remove_link_only`
among the signals); the target is never followed. A live link is never deleted.

## Passes

Run the passes in this order. Each pass feeds the next; stop a pass early only
when the user narrowed the scope.

### Pass 1: First-level inventory per drive

List the first level of every drive in `config.drives`, plus the per-user
AppData roots and ProgramData, with allocated size and last write. Never recurse
here. Cloud-sync folders are listed from metadata only, so nothing hydrates.

### Pass 2: Owner cross-check

Run the owner cross-check described in `machine.md`, Phase 6, over every folder
from Pass 1 and feed the facts to `classify_residue`. Also match first-level
folders of the drives against Program Files and the Uninstall entries.

### Pass 3: Second-level breakdown of the largest

Break down only the largest folders from Pass 1 one level deeper, to separate
regenerable caches from data. Do not descend into folders that were already
`keep`.

### Pass 4: Large files by extension

Find large files by extension (archives, disk images, virtual disks, installers,
dumps, media) with size and last write. Archives are compared with an extracted
copy before either side is proposed. A file in a cloud-sync folder is counted as
logical size with zero recoverable and is never hydrated to inspect it.

### Pass 5: Registry, task and service leftovers

Report-only. Uninstall entries with a missing install location, Run keys and
scheduled tasks whose executable is missing, services whose image is missing.
Removal of a registry key or a scheduled task belongs to the `registry` scope,
through its own executor, export and approval; profile and BCD leftovers stay
report-only.

### Pass 6: Drives and games

Secondary drives and game libraries, using `config.game_library_roots`. Installed
means a physical file plus its manifest, never a registry or launcher record.
Saves are found before a game folder is ever listed.

### Pass 7: Branches and worktrees

Hand over to the `projects` scope (or `branches` and `worktrees`): merged and
squash-merged branches, orphan worktrees, unpublished commits, build artifacts. A linked worktree and a branch
that is in use are never candidates.

### Pass 8: Docker

Hand over to the `docker` scope (`references/docker.md`). Images and volumes are
listed by identifier with their references; the engine being stopped is reported
as "not measured", not as zero.

## Simulation protocol

The `report` scope, and any dry run of a scope, follows this protocol. Run it in a
normal, non-elevated session; a collector that needs administrator rights is
`not covered`, never a reason to elevate.

Accepted side effects, and nothing else is written:

- `git fetch` with no prune option: it writes remote-tracking refs, objects and
  `FETCH_HEAD` inside each repository's `.git`, never a branch, a tag or the
  working tree.
- A throwaway bare clone for the squash-merge probe (`git_predicates.py`
  `classify`), created outside every target repository and linked worktree and
  outside every cloud-sync root (system temporary folder by default, or
  `--scratch-clone-root <dir>`), and removed afterwards. It adds no object to the
  target, and the command refuses a folder inside a target or a sync root.
- The report file and its inputs. The coordinator and `scripts/report.py` write
  only into one report folder: an absolute path outside every target, outside
  any git work tree and outside every cloud-sync root (for example under the
  scratch location). It holds the three input files (`c.json`, `e.json`,
  `m.json`, see `references/output-template.md`), any metadata snapshot CSV a
  collector needs, and the output `report.md` and `report.json`.

A simulation never creates a bundle, a manifest, a backup folder, a quarantine
folder, an execution log, a plan file or a ref change, and it never runs a
command of the closed action list. It also does not run a command taken from the
configuration (`config.secrets_check_command`, the `version_command` of a tool)
and does not start a container (the content probe of a Docker volume): the
candidates that depend on them are `unknown` and the scope is `not covered`
until the owner runs that scope itself.

Measurement: before the first collector, sample the free space of every drive in
`config.drives` (`Get-FreeSpaceSample`), and sample it again after the last one,
or wrap the run per drive in `Measure-FreeSpace -Drive <X> -Action { ... }`, which
returns the before and after figures and the difference. The report states both
figures and the difference. A simulation removes nothing, so
`Test-MeasurementContaminated` is called with `-Deleted 0`: a difference larger
than the tolerance is flagged `contaminated` (another process wrote to the disk,
or something this protocol does not allow ran), never reported as recovery. A
drive that could not be sampled is `not covered`, not zero.

## Rejection rule

Reject a candidate, and move it to the excluded appendix of the report, when it
is any of: referenced by a variable, config, `PATH`, scheduled task, service or
IDE; in use by a running process; an installed program; owned by another
account; a credential or secret shape (counted, never opened, copied, hashed or
planned); a save game; a git repository; a link target. Rejection by evidence
beats any size or age argument.

## Band: installed owner, idle 30+ days

An owner that is installed but whose sentinel file has not been written for
`config.stale_owner_days` (default 30) is listed in its own band of the report
for the user to review. The sentinel is a single file chosen for the app, and its
last write is only a hint: it never authorizes a deletion, never lifts a veto and
never turns `keep` into `candidate`. The folder stays with its owner unless the
user decides otherwise.

## Report format

One row per candidate: path with `%VAR%` placeholders, allocated size, last
write, rule, verdict and level, signals, vetoes, reversibility class
(regenerable, recoverable, quarantine, irrecoverable), batch and result.
Followed by a summary per drive, an appendix of excluded folders with the
veto that excluded each one, and a diff against the previous report. A dry run
changes nothing, and a stopped or partial pass is written in the report as such.
Cloud-synced data is reported as logical size only.

## Delegation

Delegating the passes to sub-agents is recommended when available: cheap
explorers run the passes in parallel, one pass or one drive each, read-only. The
main agent re-verifies every claim that supports an exclusion or a deletion
before it is used, because an explorer's statement ("in use", "installed",
"empty") is a hypothesis until the facts behind it are collected and classified.
An explorer's claim without a process, service, package or Uninstall entry as
proof does not veto a folder. Where no sub-agents exist, run the passes
sequentially in the main agent.

## Doubt becomes a question

Every candidate that is `review`, `unknown` or a user decision goes to the user,
never to a guess. The agent asks through AskUserQuestion in Claude Code (a plain
chat question in other agents), in small blocks, each with:

- a plain-language explanation of what the folder is;
- its size;
- the evidence and the signals behind the doubt;
- a recommendation with the reason and its price.

The agent records the decision next to the candidate (`approved`, `kept`,
`deferred`). In a plan the same answer is the item's `decision` field, together
with `decided_by` and `decided_utc`: `approved` stays `approved`, `kept` becomes
`rejected`, and a `deferred` candidate is left out of the plan, because a plan
that holds any `pending` item refuses to execute whole (`plan-has-pending`) and
nothing in it runs. Only `approved` items execute. The field is filled from the owner's
answer only, never from the agent's own recommendation, and the plan is built
after the answers, so a candidate that was never answered is not in it.
