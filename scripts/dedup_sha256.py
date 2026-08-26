"""Hash files, group byte-identical duplicates, and emit a keep/delete plan. Never deletes."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import defaultdict
from pathlib import Path


def sha256(path: Path, chunk: int = 8 << 20) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def iter_files(roots):
    for root in roots:
        p = Path(root)
        if p.is_file():
            yield p
        elif p.is_dir():
            yield from (f for f in p.rglob("*") if f.is_file())


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Hash files under given roots, group byte-identical duplicates, "
        "and emit a keep/delete plan. Never deletes anything."
    )
    ap.add_argument("roots", nargs="+", help="files or directories to scan")
    ap.add_argument(
        "--keep-prefix",
        default=None,
        help="when a duplicate group spans paths, keep the file whose "
        "path starts with this prefix; the rest are marked for deletion",
    )
    ap.add_argument("--json", dest="as_json", action="store_true", help="emit JSON")
    args = ap.parse_args()

    by_size: dict[int, list[Path]] = defaultdict(list)
    for f in iter_files(args.roots):
        try:
            size = f.stat().st_size
        except OSError as exc:
            print(f"SKIP {f}: {exc}", file=sys.stderr)
            continue
        by_size[size].append(f)

    by_hash: dict[str, list[dict]] = {}
    for size, candidates in by_size.items():
        if len(candidates) < 2:
            continue
        for f in candidates:
            try:
                digest = sha256(f)
            except OSError as exc:
                print(f"SKIP {f}: {exc}", file=sys.stderr)
                continue
            by_hash.setdefault(digest, []).append({"path": str(f), "size": size})

    groups, keep, delete, reclaim = [], [], [], 0
    for digest, members in by_hash.items():
        if len(members) < 2:
            continue
        members.sort(key=lambda m: m["path"])
        kept = next(
            (m for m in members if args.keep_prefix and m["path"].startswith(args.keep_prefix)),
            members[0],
        )
        groups.append({"sha256": digest, "members": members})
        keep.append(kept["path"])
        for m in members:
            if m["path"] != kept["path"]:
                delete.append(m["path"])
                reclaim += m["size"]

    plan = {
        "duplicate_groups": len(groups),
        "keep": keep,
        "delete": delete,
        "reclaim_gb": round(reclaim / (1 << 30), 2),
        "groups": groups,
    }
    if args.as_json:
        print(json.dumps(plan, indent=2, ensure_ascii=False))
    else:
        print(f"duplicate groups: {plan['duplicate_groups']}")
        print(f"reclaimable: {plan['reclaim_gb']} GB across {len(delete)} files")
        for d in delete:
            print(f"  DELETE {d}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
