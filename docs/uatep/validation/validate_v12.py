"""UATEP v1.2 validator: v12 checkpoint artifacts (stdlib only).

Checks: TASK_DAG.json (unique ids, known deps, iterative acyclicity, status
enum), BINDING_MATRIX.md presence+classifications, EVIDENCE_INDEX.md,
FINDINGS_REGISTER.csv schema, CHECKPOINT_V12.md presence.
Self-test mode: --selftest runs adversarial injections on temp copies.
"""
from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "v12"
STATUS_ENUM = {"done", "in_progress", "pending", "blocked", "not_run"}
CLASS_TOKENS = (
    "EXISTS_AND_VERIFIED", "EXISTS_BUT_INCOMPLETE", "EXISTS_BUT_NOT_INTEGRATED",
    "EXISTS_BUT_NOT_ENFORCED", "DUPLICATE", "MISSING", "BLOCKED",
)


def check_dag(text: str) -> list[str]:
    errs: list[str] = []
    data = json.loads(text)
    tasks = data.get("tasks", [])
    ids = [t.get("id") for t in tasks]
    if len(ids) != len(set(ids)):
        errs.append("duplicate task id")
    idset = set(ids)
    for t in tasks:
        if t.get("status") not in STATUS_ENUM:
            errs.append(f"bad status enum: {t.get('id')}")
        for dep in t.get("deps", []):
            if dep not in idset:
                errs.append(f"unknown dep {dep} of {t.get('id')}")
    # iterative cycle detection (white/gray/black)
    edges = {t["id"]: list(t.get("deps", [])) for t in tasks if "id" in t}
    state: dict[str, int] = {}

    def visit(node: str) -> None:
        stack = [(node, iter(edges.get(node, ())))]
        state[node] = 1
        while stack:
            cur, it = stack[-1]
            advanced = False
            for dep in it:
                if state.get(dep) == 1:
                    errs.append(f"DAG cycle at {dep}")
                    return
                if state.get(dep) is None:
                    state[dep] = 1
                    stack.append((dep, iter(edges.get(dep, ()))))
                    advanced = True
                    break
            if not advanced:
                state[cur] = 2
                stack.pop()

    for n in list(edges):
        if state.get(n) is None:
            visit(n)
    return errs


def check_findings(path: Path) -> list[str]:
    errs: list[str] = []
    if not path.exists():
        return ["FINDINGS_REGISTER.csv missing"]
    with path.open(newline="", encoding="utf-8") as fh:
        rows = list(csv.reader(fh))
    if not rows or rows[0] != ["finding_id", "severity", "area", "status", "note"]:
        return ["FINDINGS_REGISTER.csv header mismatch"]
    for r in rows[1:]:
        if len(r) != 5:
            errs.append(f"bad field count: {r[:1]}")
        elif r[1] not in {"P0", "P1", "P2", "P3"}:
            errs.append(f"bad severity: {r[0]}")
    return errs


def check_reconciliation(root: Path) -> list[str]:
    """Judge N-01: checkpoint table statuses must agree with TASK_DAG.json."""
    import re

    errs: list[str] = []
    cp = root / "CHECKPOINT_V12.md"
    dag_path = root / "TASK_DAG.json"
    if not cp.exists() or not dag_path.exists():
        return errs
    try:
        statuses = {t["id"]: t.get("status") for t in json.loads(dag_path.read_text(encoding="utf-8")).get("tasks", [])}
    except json.JSONDecodeError:
        return ["TASK_DAG.json malformed (reconciliation skipped)"]
    text = cp.read_text(encoding="utf-8")
    for match in re.finditer(r"^\|\s*(T-V12-\d+)\b[^|]*\|\s*([^|]+?)\s*\|", text, re.M):
        tid, cp_status = match.group(1), match.group(2).strip().casefold()
        if tid in statuses and str(statuses[tid]).casefold() != cp_status:
            errs.append(f"checkpoint/DAG reconciliation mismatch: {tid} checkpoint={cp_status} dag={statuses[tid]}")
    return errs


def validate(root: Path = ROOT) -> list[str]:
    errs: list[str] = []
    dag = root / "TASK_DAG.json"
    if not dag.exists():
        errs.append("TASK_DAG.json missing")
    else:
        try:
            errs.extend(check_dag(dag.read_text(encoding="utf-8")))
        except json.JSONDecodeError as exc:
            errs.append(f"TASK_DAG.json malformed: {exc}")
    bm = root / "BINDING_MATRIX.md"
    if not bm.exists():
        errs.append("BINDING_MATRIX.md missing")
    elif not any(tok in bm.read_text(encoding="utf-8") for tok in CLASS_TOKENS):
        errs.append("BINDING_MATRIX.md lacks classification tokens")
    for name in ("EVIDENCE_INDEX.md", "CHECKPOINT_V12.md"):
        if not (root / name).exists():
            errs.append(f"{name} missing")
    errs.extend(check_findings(root / "FINDINGS_REGISTER.csv"))
    errs.extend(check_reconciliation(root))
    return errs


def selftest() -> int:
    import shutil
    import tempfile

    base_errs = validate()
    if base_errs:
        print("selftest precondition failed:", base_errs)
        return 1
    cases = [
        ("cycle", lambda p: p.joinpath("TASK_DAG.json").write_text(json.dumps({
            "tasks": [{"id": "A", "deps": ["B"], "status": "pending"},
                      {"id": "B", "deps": ["A"], "status": "pending"}]})), "DAG cycle"),
        ("dup_id", lambda p: p.joinpath("TASK_DAG.json").write_text(json.dumps({
            "tasks": [{"id": "A", "deps": [], "status": "pending"},
                      {"id": "A", "deps": [], "status": "pending"}]})), "duplicate task id"),
        ("unknown_dep", lambda p: p.joinpath("TASK_DAG.json").write_text(json.dumps({
            "tasks": [{"id": "A", "deps": ["ZZ"], "status": "pending"}]})), "unknown dep"),
        ("bad_status", lambda p: p.joinpath("TASK_DAG.json").write_text(json.dumps({
            "tasks": [{"id": "A", "deps": [], "status": "whatever"}]})), "bad status enum"),
        ("bad_severity", lambda p: p.joinpath("FINDINGS_REGISTER.csv").write_text(
            "finding_id,severity,area,status,note\nF-1,P9,x,open,y\n"), "bad severity"),
        ("malformed_json", lambda p: p.joinpath("TASK_DAG.json").write_text("{not json"), "malformed"),
        ("dag_checkpoint_mismatch", lambda p: p.joinpath("TASK_DAG.json").write_text(json.dumps({
            "tasks": [{"id": t["id"], "deps": t.get("deps", []), "status": "pending"}
                      for t in json.loads(p.joinpath("TASK_DAG.json").read_text())["tasks"]]})), "reconciliation"),
    ]
    failures = 0
    for name, mutate, expect in cases:
        with tempfile.TemporaryDirectory() as td:
            copy = Path(td) / "v12"
            shutil.copytree(ROOT, copy)
            mutate(copy)
            errs = validate(copy)
            ok = any(expect in e for e in errs)
            print(("PASS " if ok else "FAIL ") + name)
            failures += 0 if ok else 1
    return 1 if failures else 0


def main() -> int:
    if "--selftest" in sys.argv:
        return selftest()
    errs = validate()
    if errs:
        print("V12 VALIDATION FAILED:")
        for e in errs:
            print(" -", e)
        return 1
    print("V12 VALIDATION PASSED (dag/ids/deps/acyclicity/status/findings/index)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())