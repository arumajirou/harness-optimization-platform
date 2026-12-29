"""Check published measurements and write their HTML reports.

python -m optimizer_platform.interfaces.cli.study check results
python -m optimizer_platform.interfaces.cli.study report results     (every study and the list)
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from optimizer_platform.interfaces.html.study_report import render, render_index
from optimizer_platform.modules.evaluation.study import Study, StudyError, load_study


def load_all(root: Path) -> list[Study]:
    """The study in `root`, or every study one level below it."""
    if (root / "study.json").exists():
        return [load_study(root)]
    folders = sorted(p for p in root.iterdir() if p.is_dir()) if root.is_dir() else []
    if not folders:
        raise StudyError(f"{root}: there is no study here")
    return [load_study(folder) for folder in folders]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="study", description=__doc__)
    parser.add_argument("command", choices=["check", "report"])
    parser.add_argument("path", type=Path, nargs="?", default=Path("results"))
    args = parser.parse_args(argv)
    try:
        studies = load_all(args.path)
    except (OSError, StudyError) as exc:
        print(f"読み込めません: {exc}", file=sys.stderr)
        return 1
    single = (args.path / "study.json").exists()
    for study in studies:
        folder = args.path if single else args.path / study.id
        if args.command == "report":
            (folder / "report.html").write_text(render(study), encoding="utf-8")
            print(folder / "report.html")
        else:
            print(f"{study.id}: {len(study.trials)}回、問題なし")
    if args.command == "report" and not single:
        (args.path / "index.html").write_text(render_index(studies), encoding="utf-8")
        print(args.path / "index.html")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
