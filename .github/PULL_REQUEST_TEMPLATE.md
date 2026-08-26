## Summary

<!-- What does this change do, and why? -->

## Checks

- [ ] `uv run ruff check .` passes
- [ ] `uv run ruff format --check .` passes
- [ ] `uv run pytest -q` passes
- [ ] `pwsh -NoProfile -Command "..."` parse gate passes (if `scripts/cleanup_helpers.ps1` changed)
- [ ] No real drive letter beyond `C`, username, or product filename introduced in `SKILL.md`, `SETUP.md`, or `config/maintenance.example.json`
- [ ] `SKILL.md` and `SETUP.md` updated together if a config key was added/changed
- [ ] `CHANGELOG.md` has an `## [Unreleased]` entry
