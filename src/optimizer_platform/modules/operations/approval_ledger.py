"""Approval ledger (§5.1): pending-permission decisions are bound to an
explicit approval entry (operation, scope, target sha, expiry), never to
body-text markers.  Missing/expired/mismatched entries are NOT authorized.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass(frozen=True)
class Approval:
    operation: str
    scope: str
    sha256: str
    expires_at: float


class ApprovalLedger:
    def __init__(self, path: Path):
        self.path = Path(path)

    def _entries(self) -> list[Approval]:
        if not self.path.exists():
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return []
        out: list[Approval] = []
        for e in data.get("approvals", []):
            try:
                out.append(Approval(str(e["operation"]), str(e["scope"]),
                                    str(e["sha256"]), float(e["expires_at"])))
            except (KeyError, TypeError, ValueError):
                continue
        return out

    def approve(self, operation: str, scope: str, sha256: str, expires_at: float) -> None:
        entries = self._entries()
        entries.append(Approval(operation, scope, sha256, expires_at))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"approvals": [asdict(e) for e in entries]},
                                  indent=1, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, self.path)

    def authorized(self, operation: str, scope: str, sha256: str,
                   now: float | None = None) -> bool:
        now = time.time() if now is None else now
        return any(e.operation == operation and e.scope == scope
                   and e.sha256 == sha256 and e.expires_at > now
                   for e in self._entries())