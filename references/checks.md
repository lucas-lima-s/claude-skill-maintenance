# Scope `checks`: consistency checks (report-only)

Nothing in this scope changes state.

## 3.1 Repository inventory

For every entry resolved by the repo-resolution order of
`references/projects.md`, verify the path exists, contains `.git`, and has at
least one remote (`git -C <p> remote`). Report missing paths as stale
`data/repos.json` entries, unremoted repos as local-only, and entries whose
`.git` is a file as worktrees.

## 3.2 Secrets health

- When `config.secrets_check_command` is set, run it and report its exit code
  and the names it prints. The command must print entry names only (a vault
  `list` subcommand, for example); if its output looks like values
  (`KEY=...`), stop and report that the command is unsafe instead of showing it.
- Report as `residue` every plaintext secrets file still present:
  `~/.claude/credentials.env*`, `~/.codex/credentials.env*`,
  `~/.agents/credentials.env*`. Show path, size, date and whether it is a link;
  never open, print or hash the content. Removal belongs to the `claude` or
  `agents` scope under the R rule.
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
