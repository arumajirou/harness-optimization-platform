#!/usr/bin/env python3
"""F07 (Issue #20): offline SBOM report from the committed uv.lock (all extras).

Reads ``uv.lock`` with ``tomllib`` (stdlib only, no network, no lock change)
and emits a deterministic machine-readable JSON SBOM: the lock sha256 digest,
a sha256 digest of the canonical SBOM, the base requirements, and the
transitive closure of every provided extra (dev/optuna/opik/oss).  Format is
custom JSON (schema_version 1) — CycloneDX is not required by the repo docs.

Generation command (documented convention)::

    PYTHONPATH=src python3 scripts/sbom_report.py --lock uv.lock

Licences are *not* part of the SBOM: uv.lock carries no licence data, and
inventing one would be fabrication.  Licence status comes from recorded
determinations via ``dependency_audit.license_audit``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tomllib
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(_ROOT / "src"))

from optimizer_platform.modules.operations.dependency_audit import sbom_from_lock  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else "")
    parser.add_argument("--lock", required=True, help="path to uv.lock (read-only)")
    parser.add_argument("--output", default=None, help="write JSON here instead of stdout")
    args = parser.parse_args(argv)

    lock_path = Path(args.lock)
    lock_bytes = lock_path.read_bytes()
    lock_digest = hashlib.sha256(lock_bytes).hexdigest()
    lock = tomllib.loads(lock_bytes.decode("utf-8"))
    sbom = sbom_from_lock(lock, lock_digest)
    canonical = json.dumps(sbom, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    sbom_digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    report = {
        "schema_version": 1,
        "lock": lock_path.name,
        "lock_digest": lock_digest,
        "sbom_digest": sbom_digest,
        "sbom": sbom,
    }
    text = json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False)
    if args.output:
        output_path = Path(args.output)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(text + "\n", encoding="utf-8")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())