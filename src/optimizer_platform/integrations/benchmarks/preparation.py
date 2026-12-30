"""Isolated native-tool preparation and bounded, pinned dataset acquisition."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

from optimizer_platform.integrations.benchmarks.catalog import BENCHMARKS
from optimizer_platform.integrations.benchmarks.execution import atomic_json


NATIVE_REQUIREMENTS = [
    "swebench==5.0.2",
    "evalplus==0.3.1",
    "openai==2.15.0",
    "backoff==2.2.1",
    "numpy==2.2.6",
    "multiprocess==0.70.18",
    "pytest==9.0.2",
]
BFCL_REQUIREMENTS = ["bfcl-eval==2026.3.23", "soundfile==0.13.1"]


def _command(argv: list[str], root: Path, name: str) -> None:
    with (root / f"prepare-{name}.log").open("ab") as output:
        subprocess.run(
            argv, stdout=output, stderr=subprocess.STDOUT, check=True, timeout=900
        )


def prepare(root: Path, suites: list[str]) -> dict:
    root = root.expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    if any(s not in BENCHMARKS for s in suites):
        raise ValueError("unknown suite")
    manifest_path = root / "runtime-manifest.json"
    manifest = (
        json.loads(manifest_path.read_text())
        if manifest_path.exists()
        else {"schema_version": 1, "suites": {}, "environments": {}}
    )
    needed = {
        "bfcl" if s == "bfcl" else "native"
        for s in suites
        if s not in {"terminal-bench", "swe-bench-pro", "lm-eval", "harness-surfaces"}
    }
    uv = shutil.which("uv")
    if needed and uv is None:
        raise ValueError("uv is required for isolated dependency preparation")
    for name in sorted(needed):
        python = root / "envs" / name / "bin/python"
        if not python.exists():
            _command(
                [str(uv), "venv", "--python", "3.12", str(python.parent.parent)],
                root,
                name,
            )
        requirements = BFCL_REQUIREMENTS if name == "bfcl" else NATIVE_REQUIREMENTS
        args = [str(uv), "pip", "install", "--python", str(python)]
        if name == "bfcl":
            args += ["--torch-backend", "cpu"]
        _command(args + requirements, root, name)
        frozen = subprocess.run(
            [str(uv), "pip", "freeze", "--python", str(python)],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        (root / f"{name}-requirements.lock").write_text(frozen)
        manifest["environments"][name] = {
            "python": str(python),
            "lock": str(root / f"{name}-requirements.lock"),
        }
        atomic_json(manifest_path, manifest)
    for suite in suites:
        definition = BENCHMARKS[suite]
        entry = {
            "implementation": "AVAILABLE",
            "dataset": "NOT_PREPARED",
            "live_evaluation": "NOT_RUN",
            "url": definition.url,
        }
        if definition.source:
            source = root / "sources" / suite
            if not source.exists():
                _command(
                    [
                        "git",
                        "clone",
                        "--filter=blob:none",
                        "--no-checkout",
                        definition.source,
                        str(source),
                    ],
                    root,
                    suite,
                )
                _command(
                    [
                        "git",
                        "-C",
                        str(source),
                        "checkout",
                        "--detach",
                        str(definition.source_revision),
                    ],
                    root,
                    suite,
                )
            revision = subprocess.run(
                ["git", "-C", str(source), "rev-parse", "HEAD"],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
            if revision != definition.source_revision:
                raise ValueError(
                    f"{suite} source revision differs from the pinned recipe"
                )
            entry["source_dir"], entry["source_revision"] = str(source), revision
        if suite == "bfcl":
            entry["native_python"] = str(root / "envs/bfcl/bin/python")
        elif suite in {"terminal-bench", "swe-bench-pro", "harness-surfaces"}:
            entry["native_python"] = sys.executable
        elif suite == "lm-eval":
            existing = shutil.which("lm_eval") or "/mnt/e/env/venvs/lm-eval/bin/lm_eval"
            if not Path(existing).is_file():
                raise ValueError(
                    "lm-eval is not installed; prepare an isolated lm_eval==0.4.12 environment"
                )
            entry["executable"] = existing
            entry["native_python"] = sys.executable
        else:
            entry["native_python"] = str(root / "envs/native/bin/python")
        if suite in {"terminal-bench", "swe-bench-pro"}:
            executable = shutil.which("harbor")
            if executable is None:
                python = root / "envs/harbor/bin/python"
                _command(
                    [
                        str(uv or "uv"),
                        "venv",
                        "--python",
                        "3.13",
                        str(python.parent.parent),
                    ],
                    root,
                    "harbor",
                )
                _command(
                    [
                        str(uv or "uv"),
                        "pip",
                        "install",
                        "--python",
                        str(python),
                        "harbor==0.20.0",
                    ],
                    root,
                    "harbor",
                )
                executable = str(python.parent / "harbor")
            entry["executable"] = executable
        manifest["suites"][suite] = entry
        atomic_json(manifest_path, manifest)
    return manifest


def acquire_data(root: Path, suite: str, *, limit: int = 16) -> dict:
    if limit < 1:
        raise ValueError("dataset preparation requires a positive explicit row limit")
    root = root.expanduser().resolve()
    python = root / "envs/native/bin/python"
    if not python.is_file():
        raise ValueError("run benchmark prepare first")
    script = Path(__file__).with_name("prepare_data.py")
    _command(
        [
            str(python),
            str(script),
            "--root",
            str(root),
            "--suite",
            suite,
            "--limit",
            str(limit),
        ],
        root,
        "data-" + suite,
    )
    return json.loads((root / "datasets" / suite / "manifest.json").read_text())
