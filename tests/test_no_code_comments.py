from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

PY_ALLOWED_LINE = re.compile(r"^\s*#\s*(!|-\*-|type:|noqa)")
PS1_ALLOWED_LINE = re.compile(r"^\s*#Requires", re.IGNORECASE)


def test_scripts_py_has_no_prose_comments():
    for path in (ROOT / "scripts").glob("*.py"):
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            stripped = line.strip()
            if not stripped.startswith("#"):
                continue
            assert PY_ALLOWED_LINE.match(line), f"{path}:{lineno} has a prose comment: {line!r}"


def test_scripts_ps1_has_no_prose_comments():
    for path in (ROOT / "scripts").glob("*.ps1"):
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            stripped = line.strip()
            if not stripped.startswith("#"):
                continue
            assert PS1_ALLOWED_LINE.match(line), f"{path}:{lineno} has a prose comment: {line!r}"
