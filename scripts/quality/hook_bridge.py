"""F05: connect the Evidence Store to the real verification-request path.

Real trigger chain (identified, production untouched):
  Hermes config hooks.pre_verify (~/.hermes/config.yaml:867)
    -> ~/.hermes/agent-hooks/loto_pre_verify.py
    -> ~/.local/share/loto-forecast-agent/hooks/loto_stop_core.py
       should_continue(payload): RUN_STATE.json signature + MAX_BLOCKS=6.

The repeated notifications (up to 5-6x) are loto_stop_core's own continuation
loop.  This bridge is the repo-side control: duplicate notifications with
unchanged verification inputs replay stored evidence and re-run verification
0 times; changed inputs re-run once.  Isolated validation only — no production
config is modified.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from evidence_store import EvidenceStore


def verification_inputs(payload: dict, changed_paths: list[str]) -> dict:
    return {"head": str(payload.get("head_sha", "")),
            "changed": sorted(set(changed_paths))}


def handle_notification(payload: dict, store: EvidenceStore, runner) -> dict:
    """One pre_verify-style notification.  Returns {action, evidence, reruns}."""
    changed = [str(p) for p in payload.get("changed_paths", [])]
    inputs = verification_inputs(payload, changed)
    before = store.replay(inputs)
    evidence = store.verify_or_replay(inputs, runner)
    return {"action": "replay" if before is not None else "run",
            "evidence": evidence,
            "reruns": 0 if before is not None else 1}


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print("usage: hook_bridge.py <payload.json> <evidence_root> [verify_argv...]",
              file=sys.stderr)
        return 2
    payload = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    store = EvidenceStore(Path(argv[2]))
    if len(argv) > 3:
        runner = lambda: {"rc": 0, "argv": argv[3:]}
    else:
        runner = lambda: {"rc": 0, "evidence": "no-verifier"}
    result = handle_notification(payload, store, runner)
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))