"""Aggregate quality gate: runs test/lint/typecheck/security via run_step, compares
counts against scripts/quality/baseline.json (existing debt), writes summary.json.

Exit code: 0 only when every step passed or its debt stayed within baseline
(no NEW failures). Never fabricates success.

Phase 3.1 fail-closed contract (see tests/unit/scripts/test_quality_orchestration.py):
- every executed step needs a result JSON with exit code, classification and
  log sha256; a mismatching/missing log sha256 is invalid_output, never PASS
- classifications: pass / reviewed_debt / valid_findings / execution_failure /
  timeout / invalid_output / tool_unavailable
- unexpected nonzero exits fail; unparseable output after nonzero fails;
  missing/invalid scanner reports fail (gitleaks/bandit/pip-audit)
- bandit gates on NEW HIGH/MEDIUM fingerprints, not total counts
- pip-audit exceptions are bound to GHSA + package + version + dependency path
  with reviewed_at/reassess_by; stale or malformed metadata fails the gate
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import importlib.metadata
import importlib.util
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fingerprint as fpmod

REPO = Path(__file__).resolve().parents[2]
RUNNER = REPO / "scripts" / "quality" / "run_step.py"
BASELINE_FILE = REPO / "scripts" / "quality" / "baseline.json"

STEPS = {
    "test": ["env", "PYTHONPATH=src", "uv", "run", "--extra", "dev", "python", "-m",
             "pytest", "tests", "-o", "addopts=", "-q"],
    "lint": ["uv", "run", "--extra", "dev", "ruff", "check", ".", "--output-format", "concise"],
    "typecheck": ["uv", "run", "--extra", "dev", "mypy", "src"],
    "security": ["gitleaks", "detect", "--no-banner", "--redact", "--report-format", "json",
                 "--report-path", "__EVIDENCE__/gitleaks.json"],
    "bandit": ["uv", "run", "--extra", "dev", "bandit", "-r", "src", "scripts",
               "-q", "--exit-zero", "-f", "json", "--output", "__EVIDENCE__/bandit.json"],
    "pip_audit": ["uv", "run", "--extra", "dev", "python", "-m", "pip_audit",
                  "--skip-editable", "--progress-spinner", "off",
                  "-f", "json", "-o", "__EVIDENCE__/pip_audit.json"],
}
TIMEOUTS = {"test": 900, "lint": 300, "typecheck": 600, "security": 300,
            "bandit": 300, "pip_audit": 300}
# step name -> security tool it depends on; a missing tool yields not_run, never PASS
SECURITY_STEP_TOOL = {"security": "gitleaks", "bandit": "bandit", "pip_audit": "pip_audit"}
EVIDENCE_ARTIFACT = {"security": "gitleaks.json", "bandit": "bandit.json",
                     "pip_audit": "pip_audit.json"}
ALLOW_FIELDS = ("id", "package", "version", "path", "reviewed_at", "reassess_by")


def security_tools_available() -> dict:
    return {
        "gitleaks": shutil.which("gitleaks") is not None,
        "bandit": importlib.util.find_spec("bandit") is not None,
        "pip_audit": importlib.util.find_spec("pip_audit") is not None,
    }


def missing_security_tools(avail: dict) -> list:
    """Security tools required by wired steps but unavailable (mock-friendly probe)."""
    needed = set(SECURITY_STEP_TOOL.values())
    return sorted(t for t in needed if not avail.get(t))


def decide_verdict(new_failures: list, not_run: list) -> str:
    if new_failures:
        return "FAIL"
    if not_run:
        return "BLOCKED"
    return "PASS"


def unreviewed_new_vulns(ids: set, allow: set) -> list:
    """Security-gate helper: vuln IDs not in the reviewed baseline allowlist fail the gate."""
    return sorted(ids - allow)


def count_errors(log_text: str) -> int | None:
    m = re.search(r"Found (\d+) errors?", log_text)
    return int(m.group(1)) if m else None


def bandit_fingerprint(r: dict) -> str:
    # Phase 3.3 RC12: include the line — a new occurrence of an allowlisted
    # rule/text at another location is a NEW finding, not reviewed debt.
    return hashlib.sha256(
        f"{r['test_id']}|{r['filename']}|{r.get('line_number', 0)}|{r['issue_text']}".encode()
    ).hexdigest()


def _load_json(path: Path):
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return None


def _installed_version(package: str) -> str | None:
    try:
        return importlib.metadata.version(package)
    except importlib.metadata.PackageNotFoundError:
        return None


def _exception_metadata_failures(e) -> list:
    """P3.2-05: exception must carry valid, ordered, non-expired ISO review metadata."""
    if not isinstance(e, dict) or any(not e.get(f) for f in ALLOW_FIELDS):
        return [(f"pip_audit: invalid allowlist metadata "
                 f"(required: {','.join(ALLOW_FIELDS)})")]
    try:
        reviewed = datetime.date.fromisoformat(e["reviewed_at"])
        reassess = datetime.date.fromisoformat(e["reassess_by"])
    except ValueError:
        return [f"pip_audit: invalid ISO date in exception {e.get('id')}"]
    if reviewed > reassess:
        return [f"pip_audit: reviewed_at after reassess_by for {e['id']}"]
    if reassess < datetime.date.today():
        return [f"pip_audit: exception {e['id']} expired (reassess_by {reassess})"]
    return []


def analyze_step(name: str, result: dict, ev: Path, baseline: dict, fp: dict | None = None):
    """Pure failure classifier. Returns (classification, failures, debt).

    Never returns PASS-equivalent for unavailable/failed/malformed scanner output.
    Phase 3.3: identity-based comparison (not counts), stale-report rejection,
    classification cross-check against the real exit code.
    """
    if (not isinstance(result, dict) or result.get("exit_code") is None
            or not result.get("classification") or not result.get("log_sha256")):
        return "invalid_output", [f"{name}: missing result metadata"], None
    rc = result["exit_code"]
    expected = "pass" if rc == 0 else ("timeout" if rc == 124 else "fail")
    if result.get("classification") != expected:
        return ("invalid_output",
                [(f"{name}: classification {result.get('classification')} "
                 f"inconsistent with exit {rc}")], None)
    if result.get("classification") == "timeout" or rc == 124:
        return "timeout", [f"{name}: timeout"], None
    log = ev / f"{name}.log"
    if not log.is_file() or hashlib.sha256(log.read_bytes()).hexdigest() != result["log_sha256"]:
        return "invalid_output", [f"{name}: log sha256 mismatch or missing log"], None
    artifact = EVIDENCE_ARTIFACT.get(name)
    if artifact:
        rep = ev / artifact
        start = result.get("start_utc")
        if rep.is_file() and start:
            try:
                start_epoch = datetime.datetime.fromisoformat(start).timestamp()
                if rep.stat().st_mtime < start_epoch - 2:
                    return ("invalid_output",
                            [f"{name}: stale {artifact} predates step start"], None)
            except ValueError:
                pass

    if name in ("lint", "typecheck"):
        if rc == 0:
            return "pass", [], None
        if rc != 1:
            return "execution_failure", [f"{name}: unexpected exit {rc}"], None
        text = log.read_text(errors="replace")
        n = count_errors(text)
        if n is None:
            return "invalid_output", [f"{name}: unparseable output after nonzero exit"], None
        limit = baseline["ruff_errors"] if name == "lint" else baseline["mypy_errors"]
        if fp is None:
            return ("invalid_output",
                    [(f"{name}: fingerprint ledger unavailable — identity gate "
                     f"cannot be verified (fail closed)")], None)
        tool = "ruff" if name == "lint" else "mypy"
        items = fpmod.parse_ruff(text) if name == "lint" else fpmod.parse_mypy(text)
        base = {e.get("normalized_fingerprint", "") for e in fp.get(tool, [])}
        cur = {fpmod.normalize(tool, i["file_path"], i["rule_id"], i["message"], i.get("line"))
               for i in items}
        new = cur - base
        if n > limit:
            return "valid_findings", [f"{name}: {n} errors > baseline {limit}"], None
        if new:
            return ("valid_findings",
                    [(f"{name}: {len(new)} unreviewed finding identities "
                     f"(count comparison cannot mask them)")], len(items))
        return "reviewed_debt", [], n

    if name == "security":
        if rc not in (0, 1):
            return "execution_failure", [f"security: unexpected exit {rc}"], None
        data = _load_json(ev / "gitleaks.json")
        if not isinstance(data, list):
            return "invalid_output", ["security: gitleaks report missing or invalid"], None
        findings = len(data)
        if rc == 1 and findings == 0:
            return ("invalid_output",
                    ["security: exit 1 with empty report — scanner failure, not clean"], None)
        if findings > baseline["gitleaks_findings"]:
            return ("valid_findings",
                    [f"security: {findings} findings > baseline {baseline['gitleaks_findings']}"],
                    findings)
        if findings:
            if fp is None:
                return ("invalid_output",
                        [("security: fingerprint ledger unavailable — identity gate "
                         "cannot be verified (fail closed)")], None)
            base = {e.get("normalized_fingerprint", "") for e in fp.get("gitleaks", [])}
            cur = {fpmod.normalize("gitleaks", f.get("File", ""), f.get("RuleID", ""),
                                   f.get("Description", ""), f.get("StartLine", 0))
                   for f in data}
            new = cur - base
            if new:
                return ("valid_findings",
                        [f"security: {len(new)} unreviewed gitleaks identities"], findings)
            return "reviewed_debt", [], findings
        return "pass", [], None

    if name == "bandit":
        if rc != 0:
            return "execution_failure", [f"bandit: crash exit {rc} (runs with --exit-zero)"], None
        data = _load_json(ev / "bandit.json")
        results = data.get("results") if isinstance(data, dict) else None
        if not isinstance(results, list):
            return "invalid_output", ["bandit: report missing or invalid"], None
        allow = set(baseline.get("bandit_allow_fingerprints", []))
        new = []
        for r in results:
            if r.get("issue_severity") in ("HIGH", "MEDIUM") and bandit_fingerprint(r) not in allow:
                new.append(r)
        if new:
            return ("valid_findings",
                    [f"bandit: {len(new)} new HIGH/MEDIUM findings not in reviewed baseline"],
                    len(results))
        if results:
            return "reviewed_debt", [], len(results)
        return "pass", [], None

    if name == "pip_audit":
        if rc not in (0, 1):
            return "execution_failure", [f"pip_audit: unexpected exit {rc}"], None
        data = _load_json(ev / "pip_audit.json")
        deps = data.get("dependencies") if isinstance(data, dict) else None
        if not isinstance(deps, list):
            return "invalid_output", ["pip_audit: report missing or invalid"], None
        if rc == 1 and not deps:
            return ("invalid_output",
                    ["pip_audit: exit 1 with empty report — scanner failure, not clean"], None)
        entries = baseline.get("pip_audit_allow", [])
        fails: list = []
        for e in entries:
            fails.extend(_exception_metadata_failures(e))
        allow = {e.get("id"): e for e in entries if isinstance(e, dict)}
        count = 0
        for dep in deps:
            for v in dep.get("vulns", []) if isinstance(dep, dict) else []:
                count += 1
                vid = v.get("id")
                if vid not in allow:
                    fails.append(f"pip_audit: unreviewed vuln {vid} "
                                 f"({dep.get('name')} {dep.get('version')})")
                    continue
                e = allow[vid]
                # Full vulnerability identity: GHSA + package + version + dependency path.
                if e.get("package") != dep.get("name"):
                    fails.append(f"pip_audit: GHSA {vid} allowed for package "
                                 f"{e.get('package')} but found on {dep.get('name')}")
                path = str(e.get("path", ""))
                if not path or e.get("package") not in path:
                    fails.append(f"pip_audit: exception {vid} dependency path "
                                 f"does not mention package {e.get('package')}")
                inst = _installed_version(dep.get("name", ""))
                if inst is None or inst != e.get("version"):
                    fails.append(f"pip_audit: exception stale for {vid} "
                                 f"(recorded {e.get('version')}, installed {inst}); "
                                 "reassessment required")
        if fails:
            return "valid_findings", fails, None
        if count:
            return "reviewed_debt", [], count
        return "pass", [], None

    # test step
    if rc == 0:
        return "pass", [], None
    return "test_failure", ["test: pytest failed"], None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--evidence-dir", required=True)
    args = ap.parse_args()
    ev = Path(args.evidence_dir)
    ev.mkdir(parents=True, exist_ok=True)
    baseline = json.loads(BASELINE_FILE.read_text())
    ledger_path = REPO / "scripts" / "quality" / "baseline_fingerprints.json"
    fp = json.loads(ledger_path.read_text()) if ledger_path.is_file() else None

    summary: dict = {"steps": {}, "new_failures": [], "existing_debt": {}, "not_run": [],
                     "verdict": None}
    avail = security_tools_available()
    missing = set(missing_security_tools(avail))
    for name, cmd in STEPS.items():
        tool = SECURITY_STEP_TOOL.get(name)
        if tool is not None and tool in missing:
            summary["steps"][name] = {"exit_code": None, "classification": "tool_unavailable"}
            summary["not_run"].append(tool)
            continue
        cmd = [c.replace("__EVIDENCE__", str(ev)) for c in cmd]
        subprocess.run([sys.executable, str(RUNNER), "--step", name,
                        "--evidence-dir", str(ev), "--timeout", str(TIMEOUTS[name]),
                        "--", *cmd], cwd=str(REPO), check=False,
                       capture_output=True, text=True)
        result_path = ev / f"{name}.result.json"
        result = json.loads(result_path.read_text()) if result_path.is_file() else {}
        analysis = analyze_step(name, result, ev, baseline, fp=fp)
        classification, failures = analysis[0], analysis[1]
        debt = analysis[2]
        entry = {"exit_code": result.get("exit_code"), "classification": classification,
                 "failures": failures}
        if name == "bandit":
            bj = ev / "bandit.json"
            data = json.loads(bj.read_text()) if bj.is_file() else {}
            results = data.get("results", []) if isinstance(data, dict) else []
            sev, conf = {}, {}
            for r in results:
                sev[r.get("issue_severity", "?")] = sev.get(r.get("issue_severity", "?"), 0) + 1
                conf[r.get("issue_confidence", "?")] = conf.get(r.get("issue_confidence", "?"), 0) + 1
            entry["severity_counts"] = sev
            entry["confidence_counts"] = conf
        artifact = EVIDENCE_ARTIFACT.get(name)
        if artifact and (ev / artifact).is_file():
            entry["evidence_sha256"] = hashlib.sha256((ev / artifact).read_bytes()).hexdigest()
        summary["steps"][name] = entry
        if failures:
            summary["new_failures"].extend(failures)
        if debt is not None:
            summary["existing_debt"][name] = debt

    summary["verdict"] = decide_verdict(summary["new_failures"], summary["not_run"])
    (ev / "check-summary.json").write_text(json.dumps(summary, indent=1) + "\n")
    print(json.dumps(summary, indent=1))
    return 0 if summary["verdict"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())