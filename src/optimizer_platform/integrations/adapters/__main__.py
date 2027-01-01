"""adapters list|check|downloads|choose. See docs/operations/ADAPTERS.md"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path

from . import catalog, choose, files
from .basalt import MODELS


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="adapters", description=__doc__)
    parser.add_argument("--catalog", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="the inventory with its verdicts")
    check = commands.add_parser("check", help="check adapter files; loads no model")
    check.add_argument("model", choices=sorted(MODELS))
    check.add_argument("files", nargs="+", type=Path)
    check.add_argument("--mode", choices=("add", "project"), help="for a control vector")
    check.add_argument("--skip-values", action="store_true", help="do not look for NaN and infinity")
    needed = commands.add_parser("downloads", help="what is missing, and its size; downloads nothing")
    needed.add_argument("--have", nargs="*", type=Path, default=[], help="adapter files that are already here")
    pick = commands.add_parser("choose", help="the profile for one task")
    pick.add_argument("--profiles", type=Path, required=True)
    pick.add_argument("--trials", type=Path)
    pick.add_argument("--task-class", required=True)
    pick.add_argument("--language", default="ja")
    pick.add_argument("--difficulty", default="normal")
    pick.add_argument("--context-tokens", type=int, default=0)
    pick.add_argument("--tools", action="store_true")
    pick.add_argument("--vram-free-mib", type=int)
    pick.add_argument("--failed", nargs="*", default=[])
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        return _run(args)
    except (catalog.CatalogError, choose.ChoiceError, OSError) as exc:
        print(f"adapters: {exc}", file=sys.stderr)
        return 2


def _run(args: argparse.Namespace) -> int:
    if args.command == "choose":
        profiles = choose.load_profiles(args.profiles)
        trials = choose.load_trials(args.trials) if args.trials else ()
        task = choose.Task(
            args.task_class,
            args.language,
            args.difficulty,
            args.context_tokens,
            args.tools,
            args.vram_free_mib,
            tuple(args.failed),
        )
        _show(asdict(choose.choose(task, profiles, trials)))
        return 0
    if args.command == "check":
        results = [catalog.inspect(path, args.model, args.mode, not args.skip_values) for path in args.files]
        _show({"results": results, "duplicates": catalog.duplicates(results)})
        return 0 if all(result["ok"] for result in results) else 1
    entries = catalog.load(args.catalog)
    if args.command == "list":
        for entry in entries:
            print(f"{entry.model}\t{entry.verdict}\t{entry.id}\t{entry.repo}\t{entry.reason}")
        return 0
    present = [files.sha256(path) for path in args.have]
    wanted, total = catalog.downloads(entries, present)
    _show({"files": [{"id": e.id, "repo": e.repo, "file": e.file, "bytes": e.size} for e in wanted], "total_bytes": total})
    return 0


def _show(value: object) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    raise SystemExit(main())
