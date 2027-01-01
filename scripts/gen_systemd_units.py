"""Static validation and expansion of systemd unit templates (runtime hardening Task 6).

Templates are never executed or deployed here; this script only checks the
structural safety property (ADR-RH-003): router units must not carry
dependency edges onto model-worker units, worker units must use KillMode=mixed.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

_DANGEROUS = re.compile(r"^(BindsTo|PartOf|Requires|Wants|Requisite)=.*model-worker", re.MULTILINE)


def expand_template(text: str, instance: str) -> str:
    """Render a unit template for one instance name (``%i`` substitution)."""
    return text.replace("%i", instance)


def validate_units(directory: str | Path) -> list[str]:
    """Return human-readable violations; empty list means the tree is compliant."""
    violations: list[str] = []
    for unit in sorted(Path(directory).glob("*.service")):
        text = unit.read_text(encoding="utf-8")
        if "router" in unit.name and _DANGEROUS.search(text):
            violations.append(f"{unit.name}: must not depend on model-worker units")
        if unit.name.startswith("model-worker") and "KillMode=mixed" not in text:
            violations.append(f"{unit.name}: KillMode=mixed required")
    return violations


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    directory = args[0] if args else "deploy/systemd"
    violations = validate_units(directory)
    for violation in violations:
        print(f"VIOLATION: {violation}")
    return 1 if violations else 0


if __name__ == "__main__":
    raise SystemExit(main())
