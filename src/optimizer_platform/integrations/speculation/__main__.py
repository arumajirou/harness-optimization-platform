"""Command line: check, run, progress, report, export."""

from __future__ import annotations

import argparse
import datetime
import signal
import sys
from collections.abc import Sequence
from pathlib import Path

from . import progress, report, server
from .config import ConfigError, Study, Variant, load
from .run import RunRefused, read_records, run
from .workload import GROUPS


def _problems(variant: Variant) -> list[str]:
    found = [f"{name} is not set" for name in variant.missing]
    if not found:
        found += [f"no folder {variant.home}"] if variant.home and not Path(variant.home).is_dir() else []
        found += [f"no file {variant.pack}"] if variant.pack and not Path(variant.pack).is_file() else []
    return found


def _chosen(study: Study, names: str | None, stage: str | None) -> list[Variant]:
    """The variants to run; the baseline is always among them."""

    known = {variant.id for variant in study.variants}
    wanted = set(names.split(",")) if names else None
    if wanted is not None and wanted - known:
        raise ConfigError(f"unknown variants: {sorted(wanted - known)}")
    chosen = [
        variant
        for variant in study.variants
        if variant is study.baseline
        or ((wanted is None or variant.id in wanted) and (stage is None or variant.group == stage))
    ]
    usable = []
    for variant in chosen:
        reasons = _problems(variant)
        if reasons:
            print(f"skip {variant.id}: {'; '.join(reasons)}")
        else:
            usable.append(variant)
    if study.baseline not in usable:
        raise ConfigError("the baseline cannot run, so nothing can be compared")
    return usable


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="speculation", description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("check", "run"):
        sub = commands.add_parser(name)
        sub.add_argument("--variants", help="comma-separated ids")
        sub.add_argument("--stage", help="only variants of this group, plus the baseline")
    sub.add_argument("--out", type=Path, required=True)
    sub.add_argument("--rounds", type=int, default=2, help="server starts per variant")
    sub.add_argument("--samples", type=int, default=2, help="repeats per server start")
    sub.add_argument("--minutes", type=float, help="stop after this time; run again to continue")
    sub.add_argument("--effort", default="low")
    sub.add_argument("--records", type=int, default=4000, help="length of the long context, 25 tokens each")
    sub.add_argument("--groups", default=",".join(GROUPS), help="comma-separated kinds of problems")
    sub.add_argument("--no-gpu-check", action="store_true", help="for tests without a GPU")
    sub = commands.add_parser("progress")
    sub.add_argument("--out", type=Path, required=True, help="the folder of the run")
    sub.add_argument("--watch", type=float, metavar="SECONDS", help="redraw until Ctrl+C; needs no GPU")
    for name in ("report", "export"):
        sub = commands.add_parser(name)
        sub.add_argument("--out", type=Path, required=True, help="the folder of the run")
    sub.add_argument("--to", type=Path, required=True, help="a new folder below results/")
    sub.add_argument("--date", default=datetime.datetime.now().astimezone().date().isoformat())
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "progress":
            if args.watch:
                progress.watch(args.out, args.watch)
            print(progress.render(args.out))
            return 0
        study = load(args.config)
        if args.command == "check":
            for variant in _chosen(study, args.variants, args.stage):
                print(f"ok   {variant.id}: {' '.join(variant.command)}")
            used = server.gpu_used_mib(study.gpu_index)
            print(f"gpu  {'unknown' if used is None else f'{used} MiB used'}, limit {study.gpu_max_used_mib} MiB")
            print(f"port {study.port} {'in use' if server.port_in_use(study.port) else 'free'}")
        elif args.command == "run":
            groups = args.groups.split(",")
            if set(groups) - set(GROUPS) or min(args.rounds, args.samples) < 1 or args.records < 10:
                raise ConfigError("unknown group, or rounds, samples or records too small")
            # A terminated run must still stop its server.
            signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
            run(
                study,
                args.out,
                _chosen(study, args.variants, args.stage),
                rounds=args.rounds,
                samples=args.samples,
                minutes=args.minutes,
                effort=args.effort,
                records=args.records,
                groups=groups,
                check_gpu=not args.no_gpu_check,
            )
        else:
            records = read_records(args.out / "trials.raw.jsonl")
            if not records:
                raise ConfigError("no records in that folder")
            if args.command == "report":
                print(report.markdown(study, records), end="")
            else:
                report.export(study, records, args.to, args.date)
                print(f"wrote {args.to}")
    except (ConfigError, RunRefused, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
