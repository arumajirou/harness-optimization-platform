"""Collect issue #53 evidence into evidence/issue-53/ (requirement 18).

Writes:
  STATUS.json    read-only Basalt /v1/status snapshot (--no-live to skip)
  HASHES.txt     sha256 of pipeline / adapter / CLI / test / doc files
  CHECKPOINT.json git revisions + gate results (--gates-json path)

Never modifies Basalt, GPU leases, live config, drivers, databases or main.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
EVIDENCE = REPO / "evidence" / "issue-53"

KEY_FILES = [
    "src/optimizer_platform/modules/pipeline/models.py",
    "src/optimizer_platform/modules/pipeline/scheduler.py",
    "src/optimizer_platform/modules/pipeline/execution.py",
    "src/optimizer_platform/modules/pipeline/telemetry.py",
    "src/optimizer_platform/modules/pipeline/transport.py",
    "src/optimizer_platform/modules/pipeline/jobs.py",
    "src/optimizer_platform/modules/pipeline/basalt.py",
    "src/optimizer_platform/interfaces/cli/async_pipeline.py",
    "src/optimizer_platform/interfaces/cli/job_service.py",
    "src/optimizer_platform/integrations/harnesses/opencode_reasoning_adapter/plugin.js",
    "src/optimizer_platform/integrations/harnesses/opencode_reasoning_adapter/job_client.mjs",
    "tests/integration/test_pipeline_runtime_p0.py",
    "tests/integration/test_pipeline_runtime_mock.py",
    "tests/integration/test_job_service.py",
    "tests/integration/test_nonblocking_acceptance.py",
    "tests/integration/test_basalt_telemetry.py",
    "tests/node/nonblocking_acceptance.test.mjs",
    "tests/node/job_client.test.mjs",
    "tests/node/reasoning_adapter.test.mjs",
    "docs/operations/ASYNC_PIPELINE.md",
]


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def git(*args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(REPO), *args], capture_output=True, text=True, check=False
    )
    return result.stdout.strip()


def fetch_basalt_status(base_url: str) -> dict:
    url = base_url.rstrip("/") + "/v1/status"
    with urllib.request.urlopen(url, timeout=5) as response:
        return json.loads(response.read())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--basalt-url", default="http://127.0.0.1:19216")
    parser.add_argument("--no-live", action="store_true")
    parser.add_argument("--gates-json", default=None)
    args = parser.parse_args(argv)

    EVIDENCE.mkdir(parents=True, exist_ok=True)

    status: dict = {"skipped": True}
    if not args.no_live:
        try:
            status = fetch_basalt_status(args.basalt_url)
            status["snapshot_at"] = datetime.now(UTC).isoformat()
        except Exception as exc:  # noqa: BLE001 - evidence collector is best-effort
            status = {"error": str(exc)}
    (EVIDENCE / "STATUS.json").write_text(
        json.dumps(status, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    lines = []
    for rel in KEY_FILES:
        path = REPO / rel
        if path.exists():
            lines.append(f"{sha256(path)}  {rel}")
    (EVIDENCE / "HASHES.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")

    gates: dict = {}
    if args.gates_json:
        gates = json.loads(Path(args.gates_json).read_text(encoding="utf-8"))
    checkpoint = {
        "collected_at": datetime.now(UTC).isoformat(),
        "branch": git("rev-parse", "--abbrev-ref", "HEAD"),
        "head": git("rev-parse", "HEAD"),
        "worktree_clean": git("status", "--porcelain") == "",
        "gates": gates,
    }
    (EVIDENCE / "CHECKPOINT.json").write_text(
        json.dumps(checkpoint, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps({"evidence_dir": str(EVIDENCE), "files": len(lines) + 2}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
