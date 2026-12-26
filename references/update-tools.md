# Scope `update-tools`

Opt-in only, never part of `all`: pulling code or upgrading binaries mid-cleanup
must never be implicit.

## 13.1 Headless parallel routine (`scripts/update_machine.py`)

Run the stdlib-only Python orchestrator in two steps, honoring the R rule:

1. **Dry-run discovery (default `--check`, read-only, parallel across 4 threads):**

```powershell
& "$env:SKILLS_PYTHON" "<skill-dir>/scripts/update_machine.py" --check --workers 4
```

   Every child process launches headless (`CREATE_NO_WINDOW` and `DEVNULL` stdin)
   with logs saved under `<scratch_root>/maintenance-updates/<timestamp>/`.
   Show the consolidated table (pending upgrades, pinned items, active host
   exclusions, elevation requirements, and any configured `local_targets` or
   `post_hooks` commands as data) and ask the user to confirm before applying.

2. **Apply approved providers (`--apply`):**

```powershell
& "$env:SKILLS_PYTHON" "<skill-dir>/scripts/update_machine.py" --apply --workers 4
```

   Filter providers with `--only <list>` or `--exclude <list>`. Valid providers:
   `winget`, `choco`, `git-skills`, `agent-clis`, `claude-plugins`,
   `cli-managers`, `npm-global`, `ide-extensions`, `local-targets`,
   `github-releases`, `agy-plugins`, `pip-outdated`, `nvm`, and opt-in `wsl`.

## 13.2 Concurrency lanes and safety guarantees

- **Lane 1 (serial Windows Installer lock):** `winget` (per-ID with `--source`
  and `--exact`, per-package timeout, respecting `winget pin`, skipping
  `Unknown` versions by default), followed by `choco` (requires an elevated
  session; legacy KB dependency conflicts are reported with a suggested command
  by default), and any `local_targets` item marked `uses_msi: true`. Bounded
  retries handle Windows Installer busy (`1618`) before marking `msi-busy`.
- **Lane 2 (parallel pool):** git-backed skill repositories discovered from
  resolved skill symlinks and deduplicated by canonical repository root
  (`git fetch --quiet`, clean check, `git pull --ff-only --no-autostash`,
  refusing dirty trees or external `.git/index.lock`), plus standalone agent
  CLIs (`claude`, `agy`, `cursor-agent`, `ai-memory`).
- **Lane 3 (parallel pool):** Claude marketplaces and enabled user plugins
  (serialized internally, refusing when a live `claude` process is running
  unless opted in), CLI managers (`bun`, `dotnet` global tools, `uv tool`,
  `gh extension`), global `npm` packages (checking global prefix writability
  first), IDE extensions (`code`, `cursor`), configured `local_targets`,
  parallel `config.tools[]` GitHub release checks, and report-only checks
  (`agy-plugins`, `pip-outdated`, `nvm`).
- **Self-host protection:** ancestor processes of the running session are
  detected via Win32 Toolhelp32 (`skipped-self-host`), preventing a session
  from upgrading its own host binary mid-run.
- **In-use apps:** locked files or running services are reported as
  `blocked-in-use` without killing processes.
- **Elevation contract:** never requests UAC elevation automatically. In a
  non-elevated session, machine-scope installers are reported as
  `requires-elevation` with exact follow-up commands. In an elevated session,
  user-scope `winget` packages refused by the administrator context can
  optionally delegate through a temporary `RunLevel Limited` task when
  `config.update_tools.delegate_user_scope` is `true`, invoking the static
  Python worker with validated IDs and cleaning up the task in `finally`.

## 13.3 Exit codes and reporting

- `0`: all selected items are `updated`, `up-to-date`, `available`, or
  intentionally `skipped-*`.
- `2`: partial completion (at least one `requires-elevation`, `blocked-in-use`,
  `msi-busy`, `partial`, `timeout`, `parse-error`, `parse-warning`, `failed`,
  `failed-lock`, `not-covered`, or failed post-hook).
- `1`: fatal error (invalid arguments, invalid configuration, or zero selected
  providers).

Every run writes `run.json` (schema v1) and per-item logs under the run log
folder. Finish with a concise pt-BR summary of updated, skipped, blocked, and
failed items plus any suggested elevated commands.
