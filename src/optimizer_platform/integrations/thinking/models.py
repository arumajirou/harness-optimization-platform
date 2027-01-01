"""Compare models instead of thinking modes: the same problems, one server at a time.

The comparison file is the one of the speculation tool: each variant is one model file.
"""

from __future__ import annotations

import argparse
import json
import signal
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from optimizer_platform.integrations.speculation import server
from optimizer_platform.integrations.speculation.config import ConfigError, Study, load

from . import __main__ as cli
from .client import RawClient
from .client import ServerError as AnswerError
from .export import export
from .modes import DEFAULT_CONFIG, Mode, ModeSet
from .report import markdown, summarize

EFFORTS = ("low", "high", "xhigh")
MODE = "r00"  # no instruction: the model thinks as it was trained to
Say = Callable[[str], None]


class RunFailed(RuntimeError):
    """The comparison cannot start or go on."""


def _missing(study: Study) -> list[str]:
    found = []
    for variant in study.variants:
        found += [f"{variant.id}: {name} is not set" for name in variant.missing]
        if not variant.missing:
            if not Path(variant.home).is_dir():
                found.append(f"{variant.id}: no Basalt folder")
            if not Path(variant.pack).is_file():
                found.append(f"{variant.id}: no model file")
    return found


def _folder(out: Path, variant: str, effort: str, seed: int) -> Path:
    return out / f"{variant}-{effort}-{seed}"


def run(
    study: Study,
    out: Path,
    *,
    efforts: Sequence[str],
    seeds: Sequence[int],
    per_category: int,
    public: Sequence[str],
    minutes: float,
    check_gpu: bool = True,
    say: Say = print,
) -> bool:
    """Each seed is a new set of problems. Every other seed runs the models in reverse, so that
    slow drift such as heat hits both alike. A later call with the same folder continues.
    Returns False when the time was up first."""
    if missing := _missing(study):
        raise RunFailed("; ".join(missing))
    deadline = time.monotonic() + minutes * 60
    url = f"http://127.0.0.1:{study.port}"
    for number, seed in enumerate(seeds):
        order = study.variants if number % 2 == 0 else tuple(reversed(study.variants))
        for variant in order:
            todo = [e for e in efforts if not (_folder(out, variant.id, e, seed) / "done").exists()]
            if not todo:
                continue
            if time.monotonic() > deadline:
                return False
            if check_gpu and not server.wait_for_gpu(study.gpu_index, study.gpu_max_used_mib):
                raise RunFailed("the GPU is in use or cannot be read; stop the other server first")
            out.mkdir(parents=True, exist_ok=True)
            say(f"== {variant.id}, seed {seed}: starting the server")
            log = out / f"server-{variant.id}.log"
            with server.running(variant, study.port, log, study.startup_timeout):
                # The first tokens after a start are slow: Basalt still moves experts to the GPU.
                RawClient(url, variant.id).complete("Count from 1 to 200: 1, 2, 3,", 1024, 1)
                for effort in todo:
                    folder = _folder(out, variant.id, effort, seed)
                    # The digest stands in the model's name, so a resume with other flags stops.
                    words = ["run", "--base-url", url, "--model", f"{variant.id}-{variant.digest}"]
                    words += ["--modes", MODE, "--effort", effort, "--seed", str(seed)]
                    words += ["--per-category", str(per_category), "--out", str(folder)]
                    words += [word for item in public for word in ("--public", item)]
                    left = (deadline - time.monotonic()) / 60
                    code = cli.main([*words, "--minutes", str(left)])
                    if code == 3 and time.monotonic() > deadline:
                        return False
                    if code:
                        raise RunFailed(f"{folder.name} stopped with code {code}")
                    (folder / "done").touch()
    return True


def collect(study: Study, out: Path, effort: str) -> tuple[list[dict[str, Any]], int, dict[str, Any]]:
    """The graded attempts of one effort with the model in place of the mode, the number of
    server errors, and the settings of the runs."""
    records: list[dict[str, Any]] = []
    errors, meta = 0, {}
    known = {variant.id for variant in study.variants}
    rounds: dict[str, int] = {}
    for path in sorted(out.glob(f"*-{effort}-*/run.json")):
        variant, _, seed = path.parent.name.rsplit("-", 2)
        if variant not in known:
            continue
        repeat = rounds.setdefault(seed, len(rounds))
        found, failed = cli.graded(path.parent, DEFAULT_CONFIG)
        records += [{**r, "mode": variant, "repeat": repeat} for r in found]
        errors += failed
        meta = json.loads(path.read_text(encoding="utf-8"))
    facts = {"effort": effort, "think_tokens": meta.get("think_tokens"), "seed": "、".join(rounds)}
    return records, errors, facts


def _as_modes(study: Study) -> ModeSet:
    modes = {v.id: Mode(v.id, v.title, v.description) for v in study.variants}
    return ModeSet(modes, {}, study.baseline.id)


def write_report(study: Study, out: Path) -> str:
    parts = []
    for effort in EFFORTS:
        records, errors, meta = collect(study, out, effort)
        if records:
            summary = summarize(records, study.baseline.id)
            titles = {v.id: v.title for v in study.variants}
            parts.append(markdown(summary, titles, {**meta, "model": study.title}))
            if errors:
                parts.append(f"サーバーのエラーで終わった{errors}回は、表に入れていない。\n")
    text = "\n".join(parts) or "まだ結果がありません。\n"
    (out / "report.md").write_text(text, encoding="utf-8")
    return text


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="models", description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check")
    sub = commands.add_parser("run")
    sub.add_argument("--out", type=Path, required=True)
    sub.add_argument("--efforts", default="low,xhigh")
    sub.add_argument("--seeds", default="88001,88002", help="each seed is a new set of problems")
    sub.add_argument("--per-category", type=int, default=10)
    sub.add_argument("--public", action="append", default=[], metavar="NAME=COUNT")
    sub.add_argument("--minutes", type=float, default=90.0)
    sub = commands.add_parser("report")
    sub.add_argument("--out", type=Path, required=True)
    sub = commands.add_parser("export")
    sub.add_argument("--out", type=Path, required=True)
    sub.add_argument("--effort", choices=EFFORTS, required=True)
    sub.add_argument("--study", type=Path, required=True, help="the new folder, results/ID")
    args = parser.parse_args(argv)
    try:
        study = load(args.config)
        if args.command == "check":
            missing = _missing(study)
            print("\n".join(missing) or "models ok")
            used = server.gpu_used_mib(study.gpu_index)
            print(f"gpu: {'unknown' if used is None else f'{used} MiB used'}")
            print(f"port {study.port}: {'in use' if server.port_in_use(study.port) else 'free'}")
            return 2 if missing else 0
        if args.command == "report":
            print(write_report(study, args.out))
            return 0
        if args.command == "export":
            records, errors, meta = collect(study, args.out, args.effort)
            title = f"{study.title}(思考の深さ {args.effort})"
            export(records, errors, meta, _as_modes(study), args.study, title, study.question)
            print(args.study)
            return 0
        efforts = args.efforts.split(",")
        if set(efforts) - set(EFFORTS):
            raise RunFailed(f"efforts are {', '.join(EFFORTS)}")
        # A terminated run must still stop its server.
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
        finished = run(
            study,
            args.out,
            efforts=efforts,
            seeds=[int(seed) for seed in args.seeds.split(",")],
            per_category=args.per_category,
            public=args.public,
            minutes=args.minutes,
        )
        print(write_report(study, args.out))
        if not finished:
            print("時間の上限に達しました。同じコマンドで続きから再開できます。")
        return 0 if finished else 3
    except (ConfigError, RunFailed, AnswerError, server.ServerError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
