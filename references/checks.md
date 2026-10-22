# Scope `checks`: consistency checks (report-only)

Nothing in this scope changes state.

## 3.1 Repository inventory

For every entry resolved by the repo-resolution order of
`references/projects.md`, verify the path exists, contains `.git`, and has at
least one remote (`git -C <p> remote`). Report missing paths as stale
`data/repos.json` entries, unremoted repos as local-only, and entries whose
`.git` is a file as worktrees.

## 3.2 Secrets health

- When `config.secrets_check_command` is set, it comes from a local file, so it
  is data until the user vouches for it: show the exact command and run it only
  after the user confirms it for this session. It must be one executable with an
  argument list, with no shell operators or redirections. This is a rule of this
  document, not something the code enforces. Then report its exit code and the
  names it prints. The command must print entry names only (a vault `list`
  subcommand, for example); if its output looks like values (`KEY=...`), stop
  and report that the command is unsafe instead of showing it. It never runs
  under `report`.
- Report as `residue` every plaintext secrets file still present:
  `~/.claude/credentials.env*`, `~/.codex/credentials.env*`,
  `~/.agents/credentials.env*`. Show path, size, date and whether it is a link;
  never open, print or hash the content. Report only: the denial core refuses to
  plan or delete a secret-shaped name, so the user moves the values into the
  vault and removes the file themselves.
- When a residue file sits inside a git working tree, also report whether
  `git check-ignore` covers it.

## 3.3 Skill repos freshness

Skill entries are links, so discover the git-backed skills from their real
directories:

```bash
for d in ~/.claude/skills/* ~/.agents/skills/*; do
  [ -e "$d" ] || continue
  r=$(realpath "$d"); [ -d "$r/.git" ] && echo "$r"
done | sort -u
```

Also include `$AGENT_WORKBENCH_ROOT` when set. For each, run
`git -C <dir> fetch --dry-run` and `git -C <dir> status -sb`, and report any
repo more than one week behind origin or with local changes. Pulling belongs to
the `update-tools` scope.

## 3.4 Host health (Windows, read-only)

Run `pwsh -NoProfile -File scripts/host_health.ps1 -ConfigPath config/maintenance.json`
(add `-Bisect` to also name the profile line that slows `pwsh`). It runs the nine
`scripts/hh_*.ps1` checks and prints one JSON array of
`{check, verdict, subject, detail, evidence}` sorted from `candidate` to `keep`;
a check that fails or prints unreadable output becomes an `unknown` finding, never
an empty result. Nothing is enabled, disabled, edited or deleted: the user acts on
a finding by hand, and a deletion goes through the R rule and a plan item like any
other. Keys are in `SETUP.md`, section 2.

- `hh_tasks.ps1`: `TEMP`/`TMP` point to `<scratch_root>\tmp`; the scratch purge
  task exists, is enabled, last exited `0`, ran recently and every absolute
  `.exe`/`.ps1` it names exists (an interpreter that moved, such as a PowerShell
  that became a Store package, silently stops the purge); every scheduled task
  with a failing last result, a missing executable or a path with an orphan
  `S-1-5-21` SID. Without elevation protected tasks are invisible, so the task
  sweep is `not covered`, never "nothing found".
- `hh_aimemory.ps1`: WAL size, server listener, a Windows dynamic excluded port
  range that covers the server port (bind error 10013; the fix is a one-port
  `netsh int ipv4 add excludedportrange`, which the check suggests and never
  runs), server task result and the age of `hook-spool`.
- `hh_profile.ps1`: start-and-exit time of `pwsh` with the profile against
  `-NoProfile`; modules that block process exit make the prompt look fast and the
  window slow to close.
- `hh_startup.ps1`: `Run` entries against `StartupApproved`, Startup folders,
  enabled Store package tasks and `Image File Execution Options` `Debugger`
  redirections (a cleaner that leaves one for a stopped service makes the
  redirected program exit without opening).
- `hh_storebg.ps1`: `LetAppsRunInBackground`, its allow list and
  `GlobalUserDisabled` against the installed Store apps that need background
  execution.
- `hh_onedrive.ps1`: orphan work-account keys, sync mount points on a missing
  path and credentials of an account that no longer exists.
- `hh_driveletters.ps1`: references to a volume letter that does not exist in
  environment variables, `Path`, `User Shell Folders`, scheduled tasks, Startup
  shortcuts and `Run`/`RunOnce`; history keys are out of scope.
- `hh_tempgrowth.ps1`: counts of `temp_growth_patterns` in the effective `TEMP`
  and `%LOCALAPPDATA%\Temp`, with the probable origin (for example `cdk.out*` is
  an aws-cdk-lib test that builds an `App` without `outdir`).
- `hh_extracaches.ps1`: size and age of `extra_cache_roots`, always `review`.
