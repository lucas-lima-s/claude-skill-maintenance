# Scope `projects`: git repository cleanup

Read `SKILL.md` first; the R rule and the never-list there bind every step below.

This scope never discards work. It does not stash, does not delete untracked
files without confirmation, never deletes ignored files, never expires reflogs,
never touches a linked worktree, and only deletes local branches already merged
into the target branch.

## Repo resolution

The first source that yields a non-empty list wins:

1. `config.repos` (an explicit path list in `config/maintenance.json`).
2. `data/repos.json`, same shape:
   ```json
   {
     "repos": [
       "<absolute-path-to-repo-a>",
       "<absolute-path-to-repo-a>/submodule"
     ]
   }
   ```
3. Every directory with a `.git` **directory** directly under
   `$env:<config.repos_root_env>` (the env var named by `config.repos_root_env`,
   default `SKILLS_REPOS_ROOT`), discovered dynamically.
4. None of the above resolve: report `projects: not configured, see SETUP.md`
   and skip the scope.

**Linked worktrees are skipped.** An entry whose `.git` is a *file* (a linked
worktree or a submodule checkout) is never checked out, cleaned, pruned or
garbage collected by this scope. Report it as `<path>: worktree, skipped`.
Never run `git worktree remove` or `git worktree prune`.

## Target branch

`config.target_branch` selects the branch each repo is synced to:

- `null` (default): the remote default branch, from
  `git symbolic-ref --short refs/remotes/origin/HEAD` (strip `origin/`).
- A literal name (`main`): that branch.
- A glob (`release-*`): the matching remote branch with the most recent commit,
  from `git for-each-ref --sort=-committerdate --format='%(refname:short)' 'refs/remotes/origin/<glob>'`.

If no branch resolves, report `<repo>: no target branch, skipped`.

## Per-repo steps (safe by default)

Run sequentially, one repo at a time. Record the original branch first
(`git branch --show-current`).

1. **Inspect.** `git status --porcelain`. When the working tree is dirty, do
   not stash and do not switch branches: run only steps 2 and 7, and report
   `<repo>: uncommitted changes, branch sync skipped`.
2. **Fetch.** `git fetch --all --prune`. Do not add `--prune-tags` or `--force`
   (they delete or move local tags); mention them in the report as an opt-in
   only when the user asks for tag pruning.
3. **Sync.** Clean tree only: `git switch <target>` (create the tracking branch
   with `git switch --track origin/<target>` when missing), then
   `git pull --ff-only`. A failed fast-forward is reported, never forced.
4. **Untracked files (report, then R rule).** List with
   `git clean -nd -e <excludes>` (dry run; no `-x`, so ignored files such as
   `.env`, local IDE state and agent markers are never candidates). Delete with
   `git clean -fd -e <excludes>` only after the user confirms that exact list.
   Built-in excludes: `.idea`, `.vscode`, `.claude`, `.agents`, `.mcp`,
   `custom`, `.env*`, `*.local.*`, `pyrightconfig.json`, `pyright-envs.toml`,
   `.ai-memory.toml`; extend with `config.repos_clean_excludes`. Exclude
   patterns are bare names (`pyrightconfig.json`), not anchored
   (`/pyrightconfig.json`).
5. **Merged branches (report, then R rule).** Candidates are
   `git branch --merged <target> --format='%(refname:short)'` minus: the target,
   the original branch, every name in
   `config.protected_branches`, and every branch checked out in any worktree
   (`git worktree list --porcelain`, lines `branch refs/heads/<name>`). Show the
   list; after confirmation delete each with `git branch -d <name>` (lowercase:
   git refuses unmerged branches). Branches that are
   pushed but not merged stay; list them as `unmerged, kept`.
6. **Return.** `git switch <original>`.
7. **Housekeeping.** `git lfs prune` when the repo uses LFS, then `git gc`
   (default settings). Never run `git reflog expire`, `git gc --prune=now` or
   `git stash clear`: reflogs keep stash entries and recently reset work
   recoverable.
8. **Submodule object stores (report-only).** Compare each `.git/modules/<sub>`
   size with the parent's object store. When it is more than twice as large,
   report it with the re-clone recipe below; run the recipe only after the R
   rule and only when the submodule has a clean tree and no unpushed commits
   (`git -C <sub> status --porcelain` empty and `git -C <sub> log --branches --not --remotes` empty):
   `git submodule deinit -f <sub>`, remove `.git/modules/<sub>`,
   `git submodule update --init <sub>`.

## Report lines

Per repo: target branch, `synced | skipped (<reason>)`, untracked files
removed (count) or `kept`, merged branches deleted, unmerged branches kept,
worktrees skipped.
