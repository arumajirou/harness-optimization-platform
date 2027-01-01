"""Generate JSON Schemas for the Pydantic runtime contracts (SDD readback).

Usage: python scripts/gen_runtime_schemas.py [outdir]
Writes contracts/schemas/runtime/<Model>.json; the contract test compares
these files against ``Model.model_json_schema()`` (no drift allowed).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


def generate(outdir: str | Path) -> Path:
    from optimizer_platform.contracts.runtime_contracts import CONTRACT_MODELS

    out = Path(outdir)
    out.mkdir(parents=True, exist_ok=True)
    for name, model in CONTRACT_MODELS.items():
        schema = model.model_json_schema()
        (out / f"{name}.json").write_text(
            json.dumps(schema, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    return out


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    outdir = args[0] if args else "contracts/schemas/runtime"
    out = generate(outdir)
    print(f"generated {len(list(out.glob('*.json')))} schemas into {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
