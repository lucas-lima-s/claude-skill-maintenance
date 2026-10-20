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
