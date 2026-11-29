"""marquee-templates check | generate [--check]"""

from __future__ import annotations

import argparse
import filecmp
import shutil
import sys
import tempfile
from pathlib import Path

from . import gen_cpp, gen_json
from .check import check
from .load import find_root, load_repo

GENERATORS = [gen_json.generate, gen_cpp.generate]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="marquee-templates")
    parser.add_argument("--root", type=Path, help="the marquee-templates checkout (default: find it from here)")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check", help="check every definition file")
    gen = sub.add_parser("generate", help="write generated/ (after checking)")
    gen.add_argument("--out", type=Path, help="where to write (default: <root>/generated)")
    gen.add_argument("--check", action="store_true", help="fail if generated/ isn't up to date; write nothing")
    args = parser.parse_args(argv)

    root = (args.root or find_root()).resolve()
    repo = load_repo(root)

    problems = check(repo)
    if problems:
        for p in problems:
            print(p, file=sys.stderr)
        print(f"\n{len(problems)} problem(s).", file=sys.stderr)
        return 1

    if args.command == "check":
        print(f"OK: {len(repo.contracts)} templates, {len(repo.catalog['components'])} components, "
              f"{len(repo.themes)} theme(s).")
        return 0

    target = (args.out or root / "generated").resolve()

    if args.check:
        with tempfile.TemporaryDirectory() as tmp:
            fresh = Path(tmp)
            for generate in GENERATORS:
                generate(repo, fresh)
            stale = _differences(fresh, target)
        if stale:
            print("generated/ is out of date. Run `marquee-templates generate` and commit the result:", file=sys.stderr)
            for path in stale:
                print(f"  {path}", file=sys.stderr)
            return 1
        print("generated/ is up to date.")
        return 0

    if target.exists():
        shutil.rmtree(target)
    written = []
    for generate in GENERATORS:
        written += generate(repo, target)
    print(f"Wrote {len(written)} files to {target}.")
    return 0


def _differences(fresh: Path, existing: Path) -> list[str]:
    fresh_files = {p.relative_to(fresh) for p in fresh.rglob("*") if p.is_file()}
    existing_files = {p.relative_to(existing) for p in existing.rglob("*") if p.is_file()} if existing.exists() else set()
    out = []
    for rel in sorted(fresh_files | existing_files):
        a, b = fresh / rel, existing / rel
        if not (a.exists() and b.exists() and filecmp.cmp(a, b, shallow=False)):
            out.append(str(rel))
    return out


if __name__ == "__main__":
    sys.exit(main())
