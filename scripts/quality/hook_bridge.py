"""V5-02/V5-04: real verification execution behind hook notifications.

No synthetic PASS: a missing verifier, an allowlist violation, a non-zero
exit code, a timeout, or corrupt evidence is fail-closed.  Verification
runs argv-only (shell=False) in its own process group with bounded output
pumps and killpg reaping.  Duplicate notifications with unchanged identity
replay stored evidence (V5-03) and re-run 0 times.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from evidence_store import EvidenceStore

_COMMAND_BASES = frozenset({"sha256sum", "sleep", "git", "python", "python3"})
_GIT_READONLY = frozenset({"rev-parse", "log", "status", "diff", "merge-base",
                           "cat-file", "ls-remote", "show", "describe", "rev-list"})
_METACHARS = frozenset(";|&$`><\n\r\\")


def validate_argv(argv: list[str]) -> list[str]:
    if not argv or any("\x00" in a or any(c in a for c in _METACHARS) for a in argv):
        raise ValueError("argv contains forbidden characters or is empty")
    base = Path(argv[0]).name
    if base not in _COMMAND_BASES:
        raise ValueError(f"command {base!r} not in allowlist")
    if base == "sleep" and (len(argv) != 2 or not argv[1].replace(".", "", 1).isdigit()):
        raise ValueError("sleep requires a single numeric duration")
    if base == "git" and (len(argv) < 2 or argv[1] not in _GIT_READONLY):
        raise ValueError("git subcommand not read-only allowlisted")
    if base in ("python", "python3"):
        if len(argv) < 3 or argv[1] != "-m":
            raise ValueError("python requires '-m <module>' (no -c, no script paths)")
        if argv[2] != "pytest" and not argv[2].startswith("optimizer_platform"):
            raise ValueError(f"module {argv[2]!r} not allowlisted")
    return list(argv)


def make_argv_runner(argv: list[str], *, timeout: int = 30, max_output_bytes: int = 65536):
    validate_argv(argv)

    def run(_request=None) -> dict:
        proc = subprocess.Popen(argv, shell=False, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, start_new_session=True)
        total, over = [0], [False]
        bufs: list[list[bytes]] = [[], []]

        def pump(fd: int, idx: int) -> None:
            try:
                while True:
                    chunk = os.read(fd, 65536)
                    if not chunk:
                        return
                    total[0] += len(chunk)
                    if total[0] > max_output_bytes:
                        over[0] = True
                        try:
                            os.killpg(proc.pid, signal.SIGKILL)
                        except OSError:
                            pass
                        return
                    bufs[idx].append(chunk)
            except OSError:
                return

        if proc.stdout is None or proc.stderr is None:
            raise ValueError("PIPE streams unexpectedly absent")
        threads = [threading.Thread(target=pump, args=(proc.stdout.fileno(), 0)),
                   threading.Thread(target=pump, args=(proc.stderr.fileno(), 1))]
        for t in threads:
            t.start()
        timed_out = False
        try:
            rc = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
            rc = 124
        for t in threads:
            t.join(timeout=5)
        if timed_out:
            rc = 124
        return {"exit_code": rc, "rc": rc, "argv": list(argv),
                "stdout": b"".join(bufs[0]).decode("utf-8", "replace")[:max_output_bytes],
                "stderr": b"".join(bufs[1]).decode("utf-8", "replace")[:max_output_bytes],
                "timeout": timed_out, "output_truncated": over[0]}

    return run


def verification_inputs(payload: dict, changed_paths: list[str]) -> dict:
    inputs = {
        "repository": str(payload.get("repository") or ""),
        "project_id": str(payload.get("project_id") or ""),
        "task_id": str(payload.get("task_id") or ""),
        "commit_sha": str(payload.get("head_sha") or payload.get("commit_sha") or ""),
        "source_tree_hash": str(payload.get("source_tree_hash") or ""),
        "dirty_identity": str(payload.get("dirty_identity") or ""),
        "dependency_hash": str(payload.get("dependency_hash") or ""),
        "environment_hash": str(payload.get("environment_hash") or ""),
        "command_hash": str(payload.get("command_hash") or ""),
        "policy_version": str(payload.get("policy_version") or ""),
        "session_id": str(payload.get("session_id") or ""),
        "changed": sorted({str(p) for p in changed_paths}),
    }
    return inputs


def handle_notification(payload: dict, store: EvidenceStore, runner) -> dict:
    """One notification. Fail-closed on missing identity / missing runner."""
    if runner is None:
        return {"action": "blocked", "evidence": None, "reruns": 0,
                "reason": "no-verifier"}
    try:
        inputs = verification_inputs(payload, [str(p) for p in payload.get("changed_paths", [])])
        from evidence_store import validate_inputs
        validate_inputs(inputs)
    except (ValueError, TypeError) as exc:
        return {"action": "blocked", "evidence": None, "reruns": 0, "reason": str(exc)}
    before = store.replay(inputs)
    if before is not None:
        return {"action": "replay", "evidence": before, "reruns": 0}
    try:
        raw = runner()
    except Exception as exc:  # noqa: BLE001 - execution failure is fail-closed, never PASS
        return {"action": "blocked", "evidence": None, "reruns": 1, "reason": str(exc)}
    if not isinstance(raw, dict) or not isinstance(raw.get("exit_code", raw.get("rc")), int):
        return {"action": "blocked", "evidence": None, "reruns": 1,
                "reason": "runner returned no real exit code"}
    evidence = dict(raw)
    if "exit_code" not in evidence:
        evidence["exit_code"] = evidence["rc"]
    try:
        store.record(inputs, evidence)
    except (ValueError, TypeError) as exc:
        return {"action": "blocked", "evidence": None, "reruns": 1, "reason": str(exc)}
    return {"action": "run", "evidence": evidence, "reruns": 1}


def main(argv: list[str]) -> int:
    if len(argv) < 3:
        print("usage: hook_bridge.py <payload.json> <evidence_root> -- <verify_argv...>",
              file=sys.stderr)
        return 2
    payload = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    store = EvidenceStore(Path(argv[2]))
    rest = argv[3:]
    if "--" in rest:
        rest = rest[rest.index("--") + 1:]
    if not rest:
        print(json.dumps({"action": "blocked", "reason": "no-verifier"}), file=sys.stderr)
        return 2
    try:
        runner = make_argv_runner(rest)
    except ValueError as exc:
        print(json.dumps({"action": "blocked", "reason": str(exc)}), file=sys.stderr)
        return 2
    result = handle_notification(payload, store, runner)
    print(json.dumps(result, sort_keys=True, default=str))
    return 0 if result.get("evidence") and result["evidence"].get("exit_code") == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
