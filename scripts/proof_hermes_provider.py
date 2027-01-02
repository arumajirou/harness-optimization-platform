"""Live-registry proof for the Hermes terminal provider plugin.

Runs under the *hermes* venv (needs the hermes-agent tree on sys.path):
registers ``adaptive_executor`` in the real terminal_env_registry, creates
the environment through ``terminal_backends.backends._create_environment``
(the same factory the terminal tool uses) and executes a command.  Proves
the native integration path without switching the user's default backend.

Usage:
  ~/.hermes/hermes-agent/.venv/bin/python scripts/proof_hermes_provider.py \
      --repo /path/to/worktree --evidence /path/to/evidence-dir
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
import time
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True)
    parser.add_argument("--evidence", required=True)
    args = parser.parse_args()
    repo = Path(args.repo).resolve()
    evidence = Path(args.evidence)
    evidence.mkdir(parents=True, exist_ok=True)
    os.environ["ADAPTIVE_EXECUTOR_SRC"] = str(repo / "src")
    os.environ["ADAPTIVE_EXECUTOR_TELEMETRY"] = str(evidence / "hermes-proof-telemetry.jsonl")

    sys.path.insert(0, str(Path.home() / ".hermes/hermes-agent"))
    sys.path.insert(0, str(repo / "src"))

    from agent import terminal_env_registry
    from terminal_backends.backends import _create_environment

    spec = importlib.util.spec_from_file_location(
        "hermes_adaptive_plugin", repo / "plugins/hermes-terminal-adaptive/__init__.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    provider = module.AdaptiveTerminalProvider()
    registry = terminal_env_registry._registry
    previous = registry.snapshot_registration(provider.name)
    registry.register(provider)
    try:
        env = _create_environment(provider.name, "", str(repo), 15)
        result = env.execute("echo hermes-live-proof-ok")
        names_include_plugin = provider.name in terminal_env_registry.plugin_backend_names()
        cleanup = getattr(env, "cleanup", None)
        if callable(cleanup):
            cleanup()
    finally:
        registry.restore_registration(provider.name, provider, previous)

    proof = {
        "backend_name": provider.name,
        "returncode": result.get("returncode"),
        "output_contains": "hermes-live-proof-ok" in str(result.get("output", "")),
        "registry_names_include_plugin": names_include_plugin,
        "timestamp": time.time(),
    }
    (evidence / "hermes-provider-proof.json").write_text(
        json.dumps(proof, indent=2) + "\n"
    )
    print(json.dumps(proof, indent=2))
    return 0 if (
        proof["returncode"] == 0
        and proof["output_contains"]
        and proof["registry_names_include_plugin"]
    ) else 1


if __name__ == "__main__":
    raise SystemExit(main())