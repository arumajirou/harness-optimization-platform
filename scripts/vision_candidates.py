"""Generate isolated Basalt Vision configuration candidates from a baseline file.

Reads the production config (never writes it), derives the candidate set,
validates every candidate against the baseline, and publishes the files plus
a manifest under the output directory.  Every candidate carries
status METADATA_ONLY: static derivation is not live inference evidence.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from optimizer_platform.modules.benchmarks.vision_candidates import (  # noqa: E402
    STATUS_METADATA_ONLY,
    build_candidates,
    validate_candidate,
)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--baseline", required=True, type=Path,
                    help="production basalt config JSON (read-only)")
    ap.add_argument("--output-dir", required=True, type=Path)
    ap.add_argument("--release-root", required=True, type=Path,
                    help="installed Basalt release root (for basalt-vision presence)")
    args = ap.parse_args(argv)

    if not args.baseline.is_file():
        print(f"baseline not found: {args.baseline}", file=sys.stderr)
        return 1
    baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
    baseline_sha = _sha256(json.dumps(baseline, sort_keys=True, ensure_ascii=False))
    release_root = str(args.release_root)
    candidates = build_candidates(
        baseline, baseline_sha256=baseline_sha,
        vision_exe_exists=lambda p: Path(p).exists(),
        release_root=release_root,
    )

    args.output_dir.mkdir(parents=True, exist_ok=True)
    manifest_entries = []
    for cand in candidates:
        problems = validate_candidate(cand.config, baseline=baseline,
                                      declared=set(cand.deltas))
        if problems:
            print(f"candidate {cand.name} failed validation: {problems}",
                  file=sys.stderr)
            return 1
        text = json.dumps(cand.config, sort_keys=True, ensure_ascii=False, indent=2)
        (args.output_dir / f"{cand.name}.json").write_text(text + "\n",
                                                           encoding="utf-8")
        manifest_entries.append({
            "name": cand.name,
            "sha256": _sha256(text),
            "deltas": list(cand.deltas),
            "notes": list(cand.notes),
            "status": cand.status,
            "evidence": list(cand.evidence),
        })
    manifest = {
        "schema_version": 1,
        "status": STATUS_METADATA_ONLY,
        "baseline_path": str(args.baseline),
        "baseline_sha256": baseline_sha,
        "release_root": release_root,
        "candidates": manifest_entries,
    }
    (args.output_dir / "manifest.json").write_text(
        json.dumps(manifest, sort_keys=True, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")
    print(f"wrote {len(manifest_entries)} candidates ({STATUS_METADATA_ONLY}) "
          f"to {args.output_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())