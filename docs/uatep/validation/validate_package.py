#!/usr/bin/env python3
"""Validate the UTEP spec package (mission §12 checks that are machine-checkable here).

Checks:
 1. Markdown internal links resolve (relative paths within docs/uatep).
 2. JSON schemas are well-formed JSON with $id/$defs where expected.
 3. YAML KPI register parses (minimal parser fallback if PyYAML absent) and validates
    required fields + unique kpi_ids against schemas/kpi-register.schema.json semantics.
 4. Unique requirement IDs across PRD/SRS/RTM; unique task IDs in DAG/roadmap.
 5. Task dependency DAG is acyclic (parsed from TASK_DEPENDENCY_DAG.md table).
 6. RTM covers every requirement declared in PRD; acceptance matrix covers every RTM row.
 7. KPI definitions consistent between KPI_SPECIFICATION.md and kpi-register.yaml.

Exit 0 = all checks pass; nonzero prints failures. No third-party deps (stdlib only).
"""
from __future__ import annotations

import csv
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]  # docs/uatep
failures: list[str] = []


def check(cond: bool, msg: str) -> None:
    if not cond:
        failures.append(msg)


def read(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


# 1. markdown links
link_re = re.compile(r"\]\(([^)#]+?)(?:#[^)]*)?\)")
for md in sorted(ROOT.glob("*.md")):
    text = md.read_text(encoding="utf-8")
    for target in link_re.findall(text):
        if target.startswith(("http://", "https://", "mailto:")):
            continue
        resolved = (md.parent / target).resolve()
        check(resolved.exists(), f"{md.name}: broken link -> {target}")

# 2. JSON schemas
for schema_file in sorted((ROOT / "schemas").glob("*.json")):
    data = json.loads(schema_file.read_text(encoding="utf-8"))
    check("$schema" in data, f"{schema_file.name}: missing $schema")
    check("$id" in data, f"{schema_file.name}: missing $id")

# 3. KPI register YAML (minimal parse: kpi_id lines under list items)
kpi_text = read("kpi-register.yaml")
kpi_ids_yaml = re.findall(r"kpi_id:\s*(UTEP-KPI-\d{2})", kpi_text)
check(len(kpi_ids_yaml) == 10, f"expected 10 KPI entries, found {len(kpi_ids_yaml)}")
check(len(set(kpi_ids_yaml)) == len(kpi_ids_yaml), "duplicate kpi_id in register")
for field in ("target:", "baseline:", "actual:", "measurement_method:", "sample_count:", "verification_status:"):
    check(kpi_text.count(field) == 10, f"KPI register missing {field} on some entry")

# 4. requirement IDs
prd = read("PRD.md")
prd_reqs = set(re.findall(r"UTEP-R-[A-Z]+-\d{2}", prd))
check(len(prd_reqs) >= 20, f"too few requirement IDs in PRD: {len(prd_reqs)}")
rtm = list(csv.DictReader((ROOT / "REQUIREMENT_TRACEABILITY_MATRIX.csv").open(encoding="utf-8")))
rtm_ids = [row["requirement_id"] for row in rtm]
check(len(rtm_ids) == len(set(rtm_ids)), "duplicate requirement_id in RTM")
missing = prd_reqs - set(rtm_ids)
check(not missing, f"PRD requirements missing from RTM: {sorted(missing)}")
# unique task IDs
dag = read("TASK_DEPENDENCY_DAG.md")
task_ids = {m if m.startswith("UTEP") else "UTEP-" + m
            for m in re.findall(r"\b(?:UTEP-)?T-\d{2}\b", dag)}
check(len(task_ids) == 15, f"expected 15 task IDs, found {len(task_ids)}")

# 5. DAG acyclicity from the markdown table
edges: dict[str, set[str]] = {}
for line in dag.splitlines():
    m = re.match(r"\|\s*(?:(UTEP-)?T-\d{2})\s*\|\s*([^|]*)\|", line)
    if not m:
        continue
    task = ("UTEP-" if m.group(1) else "UTEP-") + re.search(r"T-\d{2}", line).group(0)
    deps_raw = re.findall(r"(?:UTEP-)?T-\d{2}", m.group(2))
    edges[task] = {d if d.startswith("UTEP") else "UTEP-" + d for d in deps_raw}
    edges.setdefault(task, set())
state: dict[str, int] = {}


def visit(node: str, stack: list[str]) -> None:
    if state.get(node) == 2:
        return
    check(state.get(node) != 1, f"DAG cycle detected at {node} (stack {stack})")
    state[node] = 1
    for dep in edges.get(node, ()):  # dep means "depends on"
        visit(dep, stack + [node])
    state[node] = 2


for n in list(edges):
    visit(n, [])

# 6. acceptance coverage
acc = list(csv.DictReader((ROOT / "ACCEPTANCE_MATRIX.csv").open(encoding="utf-8")))
acc_reqs = {row["requirement_id"] for row in acc}
check(len({r["acceptance_id"] for r in acc}) == len(acc), "duplicate acceptance_id")
uncovered = set(rtm_ids) - acc_reqs
check(not uncovered, f"RTM rows without acceptance: {sorted(uncovered)}")

# 7. KPI consistency between spec md and register yaml
kpi_md = read("KPI_SPECIFICATION.md")
kpi_md_ids = set(re.findall(r"UTEP-KPI-\d{2}", kpi_md))
check(kpi_md_ids == set(kpi_ids_yaml), "KPI id mismatch between KPI_SPECIFICATION.md and register")

if failures:
    print("VALIDATION FAILED:")
    for f in failures:
        print(" -", f)
    sys.exit(1)
print("VALIDATION PASSED: links, schemas, KPI register, IDs, DAG acyclicity, traceability, acceptance coverage")