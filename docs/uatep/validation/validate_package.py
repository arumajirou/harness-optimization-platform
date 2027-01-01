#!/usr/bin/env python3
"""Validate the UTEP/UATEP spec package — v1.1 (mission §10 checks that are machine-checkable).

v1.1 additions over v1.0 (existing checks kept, none removed):
  8.  Recursive markdown link validation (all subdirectories, incl. audit/, evidence/).
  9.  JSON Schema draft declaration validation ($schema present + known draft URI).
  10. YAML KPI register: PyYAML when available (documented dependency), regex fallback otherwise;
      semantic checks (unique ids, enum status, null actuals while NOT_RUN, non-empty target/method).
  11. Requirement ID reconciliation: RTM == PRD ∪ NFR-document IDs; uniqueness everywhere.
  12. Task ID reconciliation: DAG == roadmap == 15; RTM/ACC task refs ⊆ task set.
  13. DAG node/edge validation incl. missing-dependency detection + cycle detection.
  14. CSV structural integrity: every row's field count == header field count.
  15. Acceptance coverage + evidence-path convention format.
  16. Cross-document reference validation: RTM ref targets (file part) exist.
  17. SHA256SUMS integrity: recompute and compare every listed file.
  18. Status-label consistency: CSV status columns within declared enums.
  19. Unsupported verification-claim detection (implementation/enforcement "VERIFIED" without negation).
  20. Mermaid: explicit SKIPPED note when no compatible renderer exists (never silent).

Exit 0 = all checks pass; nonzero prints failures. Stdlib only; PyYAML used only if importable.
"""
from __future__ import annotations

import csv
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]  # docs/uatep
failures: list[str] = []
KNOWN_DRAFTS = ("draft-04", "draft-06", "draft-07", "2019-09", "2020-12")
STATUS_ENUM = {
    "DESIGN_ONLY", "NOT_RUN", "IN_PROGRESS", "BLOCKED", "DONE",
    "VERIFIED", "PARTIALLY_VERIFIED", "FAILED", "OPEN", "CLOSED",
}


def check(cond: bool, msg: str) -> None:
    if not cond:
        failures.append(msg)


def read(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def norm_task(tok: str) -> str:
    return tok if tok.startswith("UTEP") else "UTEP-" + tok


# 1/8. recursive markdown links
link_re = re.compile(r"\]\(([^)#]+?)(?:#[^)]*)?\)")
for md in sorted(ROOT.rglob("*.md")):
    text = md.read_text(encoding="utf-8")
    for target in link_re.findall(text):
        if target.startswith(("http://", "https://", "mailto:")):
            continue
        resolved = (md.parent / target).resolve()
        check(resolved.exists(), f"{md.relative_to(ROOT)}: broken link -> {target}")

# 2/9. JSON schemas: well-formed + draft declaration
for schema_file in sorted((ROOT / "schemas").glob("*.json")):
    data = json.loads(schema_file.read_text(encoding="utf-8"))
    check("$schema" in data, f"{schema_file.name}: missing $schema")
    check("$id" in data, f"{schema_file.name}: missing $id")
    if "$schema" in data:
        check(any(d in str(data["$schema"]) for d in KNOWN_DRAFTS),
              f"{schema_file.name}: unrecognized JSON Schema draft {data['$schema']}")

# 3/10. KPI register YAML (PyYAML if available, documented fallback otherwise)
kpi_text = read("kpi-register.yaml")
kpi_ids_yaml: list[str] = []
kpi_entries: list[dict] = []
try:
    import yaml  # already installed on host (PyYAML 6.0.4); fallback below otherwise
    doc = yaml.safe_load(kpi_text)
    kpi_entries = doc.get("kpis", []) if isinstance(doc, dict) else []
    kpi_ids_yaml = [e.get("kpi_id", "") for e in kpi_entries]
except Exception:  # documented fallback: regex scan
    kpi_ids_yaml = re.findall(r"kpi_id:\s*(UTEP-KPI-\d{2})", kpi_text)
check(len(kpi_ids_yaml) == 10, f"expected 10 KPI entries, found {len(kpi_ids_yaml)}")
check(len(set(kpi_ids_yaml)) == len(kpi_ids_yaml), "duplicate kpi_id in register")
if not kpi_entries:
    for field in ("target:", "baseline:", "actual:", "measurement_method:",
                  "sample_count:", "verification_status:"):
        check(kpi_text.count(field) == 10, f"KPI register missing {field} on some entry")
else:
    for e in kpi_entries:
        kid = e.get("kpi_id", "?")
        check(bool(e.get("target")), f"{kid}: empty target")
        check(bool(e.get("measurement_method")), f"{kid}: empty measurement_method")
        vs = e.get("verification_status")
        check(vs in STATUS_ENUM, f"{kid}: invalid verification_status {vs!r}")
        if vs == "NOT_RUN":
            check(e.get("actual") is None, f"{kid}: actual must be null while NOT_RUN")

# 4/11. requirement ID reconciliation
prd = read("PRD.md")
nfr_doc = read("NON_FUNCTIONAL_REQUIREMENTS.md")
prd_reqs = set(re.findall(r"UTEP-R-[A-Z]+-\d{2}", prd))
nfr_reqs = set(re.findall(r"UTEP-R-NFR-\d{2}", nfr_doc))
check(len(prd_reqs) >= 20, f"too few requirement IDs in PRD: {len(prd_reqs)}")
rtm = list(csv.DictReader((ROOT / "REQUIREMENT_TRACEABILITY_MATRIX.csv").open(encoding="utf-8")))
rtm_ids = [row["requirement_id"] for row in rtm]
check(len(rtm_ids) == len(set(rtm_ids)), "duplicate requirement_id in RTM")
expected = (prd_reqs | nfr_reqs)
check(set(rtm_ids) == expected,
      f"RTM/PRD+NFR reconciliation mismatch: rtm-doc={sorted(set(rtm_ids) - expected)} "
      f"doc-rtm={sorted(expected - set(rtm_ids))}")

# 12/13. task IDs + DAG edges (multi-task rows supported), missing deps, cycles
dag = read("TASK_DEPENDENCY_DAG.md")
roadmap = read("IMPLEMENTATION_ROADMAP.md")
# canonical node set = task column of the DAG table (not every T-NN mention)
edges: dict[str, set[str]] = {}
for line in dag.splitlines():
    m = re.match(r"\|\s*([^|]+?)\s*\|\s*([^|]*?)\s*\|", line)
    if not m or m.group(1) in ("Task", "---"):
        continue
    tasks = [norm_task(t) for t in re.findall(r"(?:UTEP-)?T-\d{2}", m.group(1))]
    if not tasks:
        continue
    deps = [norm_task(t) for t in re.findall(r"(?:UTEP-)?T-\d{2}", m.group(2))]
    for t in tasks:
        edges.setdefault(t, set()).update(deps)
dag_tasks = set(edges)
roadmap_tasks = {norm_task(m) for m in re.findall(r"\b(?:UTEP-)?T-\d{2}\b", roadmap)}
check(len(dag_tasks) == 15, f"expected 15 task IDs in DAG, found {len(dag_tasks)}")
check(dag_tasks == roadmap_tasks,
      f"DAG/roadmap task mismatch: {sorted(dag_tasks ^ roadmap_tasks)}")
for t, deps in edges.items():
    check(t in dag_tasks, f"DAG: edge from unknown task {t}")
    for d in deps:
        check(d in dag_tasks, f"DAG: missing dependency {d} for {t}")
state: dict[str, int] = {}


def visit(node: str, stack: list[str]) -> None:
    if state.get(node) == 2:
        return
    if state.get(node) == 1:
        check(False, f"DAG cycle detected at {node} (stack {stack})")
        return
    state[node] = 1
    for dep in edges.get(node, ()):
        visit(dep, stack + [node])
    state[node] = 2


for n in list(edges):
    visit(n, [])

# RTM/ACC task refs must be known tasks
for row in rtm:
    check(norm_task(row["task_id"]) in dag_tasks, f"RTM: unknown task {row['task_id']}")

# 14. CSV structural integrity + 18. status enums
for fname, status_col in (
    ("REQUIREMENT_TRACEABILITY_MATRIX.csv", "status"),
    ("ACCEPTANCE_MATRIX.csv", "status"),
    ("RISK_REGISTER.csv", "status"),
):
    with (ROOT / fname).open(encoding="utf-8") as fh:
        rows = list(csv.reader(fh))
    n = len(rows[0])
    for i, r in enumerate(rows[1:], start=2):
        check(len(r) == n, f"{fname}:{i}: {len(r)} fields, header has {n}")
    hdr = rows[0]
    if status_col in hdr:
        idx = hdr.index(status_col)
        for i, r in enumerate(rows[1:], start=2):
            if len(r) > idx:
                check(r[idx] in STATUS_ENUM, f"{fname}:{i}: status {r[idx]!r} not in enum")

# 5/15. acceptance coverage + evidence path convention
acc = list(csv.DictReader((ROOT / "ACCEPTANCE_MATRIX.csv").open(encoding="utf-8")))
acc_reqs = {row["requirement_id"] for row in acc}
check(len({r["acceptance_id"] for r in acc}) == len(acc), "duplicate acceptance_id")
uncovered = set(rtm_ids) - acc_reqs
check(not uncovered, f"RTM rows without acceptance: {sorted(uncovered)}")
for row in acc:
    check(norm_task(row["task_id"]) in dag_tasks, f"ACC: unknown task {row['task_id']}")
    check(re.match(r"^evidence/[A-Za-z0-9_-]+$", row["evidence_path_convention"]),
          f"ACC {row['acceptance_id']}: bad evidence path convention "
          f"{row['evidence_path_convention']!r}")

# 7/16. KPI consistency + cross-document reference targets exist
kpi_md = read("KPI_SPECIFICATION.md")
kpi_md_ids = set(re.findall(r"UTEP-KPI-\d{2}", kpi_md))
check(kpi_md_ids == set(kpi_ids_yaml), "KPI id mismatch between KPI_SPECIFICATION.md and register")
ref_re = re.compile(r"([A-Za-z0-9_./-]+\.(?:md|csv|json|yaml))#[^,\s]*")
for row in rtm:
    for col in ("statement_ref", "domain_model_ref", "architecture_ref",
                "contract_ref", "test_ref", "acceptance_ref"):
        for target in ref_re.findall(row[col]):
            check((ROOT / target).exists(), f"RTM {row['requirement_id']}: ref target missing {target}")

# 17. SHA256SUMS integrity
sums_file = ROOT / "SHA256SUMS"
if sums_file.exists():
    for line in sums_file.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        h, _, rel = line.partition("  ")
        rel = rel.lstrip("./")
        p = ROOT / rel
        if not p.exists():
            failures.append(f"SHA256SUMS: listed file missing {rel}")
            continue
        actual = hashlib.sha256(p.read_bytes()).hexdigest()
        check(actual == h, f"SHA256SUMS: hash mismatch for {rel}")

# 19. unsupported verification claims
neg = re.compile(r"never|not|unverified|NOT_RUN|pending|must never", re.I)
for md in sorted(ROOT.rglob("*.md")):
    for i, line in enumerate(md.read_text(encoding="utf-8").splitlines(), start=1):
        if re.search(r"\b(IMPLEMENTATION|ENFORCEMENT)\b[^\n]*\bVERIFIED\b", line) and not neg.search(line):
            failures.append(f"{md.relative_to(ROOT)}:{i}: unsupported verification claim")

# 20. mermaid renderer availability (explicit, never silent)
import shutil  # noqa: E402
renderer = shutil.which("mmdc") or shutil.which("mermaid")
if renderer is None:
    print("MERMAID: SKIPPED (no compatible renderer on PATH; RISK-04 stands)")

if failures:
    print("VALIDATION FAILED:")
    for f in failures:
        print(" -", f)
    sys.exit(1)
print("VALIDATION PASSED: recursive links, schemas+draft, KPI semantics, requirement/task "
      "reconciliation, DAG edges+acyclicity, CSV integrity, acceptance coverage, cross-doc refs, "
      "SHA256SUMS, status enums, claim scan")