"""F01 real-SDK job: Optuna search history survives a process rebuild.

This is the real-SDK job and must run under the pinned optuna environment
(``pytest.importorskip("optuna")``); the system-python suite skips it.  Fake
binding/store/adapter tests live in tests/unit and tests/integration separately.

Process A runs experiment E through the normal bootstrap and settles one
trial with the real SDK.  Process B rebuilds the same configuration through
the normal bootstrap and, before requesting a proposal, inspects Study count
and trial counts through the SDK public read API.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

optuna = pytest.importorskip("optuna")

assert optuna.__version__ == "5.1.0", (
    f"pinned optuna required, found {optuna.__version__}"
)

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "src"

_COST = {
    "target_agent": "NOT_APPLICABLE",
    "candidate_generation": "NOT_APPLICABLE",
    "reflection": "NOT_APPLICABLE",
    "judge": "NOT_APPLICABLE",
    "retries": "NOT_APPLICABLE",
    "local_compute": 0,
}

_RUN_EXPERIMENT = """
import json
import sys
from pathlib import Path

sys.path.insert(0, {src!r})

from optimizer_platform.bootstrap.runtime import build_executable_application
from optimizer_platform.infrastructure.persistence.sqlite_store import SqliteStore

db_path, config_path, experiment_id = sys.argv[1], sys.argv[2], sys.argv[3]
store = SqliteStore(db_path)
if store.get_experiment(experiment_id) is None:
    store.create_experiment(
        experiment_id=experiment_id,
        baseline={{"model_ref": "base", "prompt_ref": "p1"}},
        candidate={{"model_ref": "candidate", "prompt_ref": "p1"}},
        budget_limit=10_000_000,
        quality_floor=0.5,
        tolerance=0.0,
        min_samples=2,
        baseline_quality=0.1,
        candidate_quality=0.85,
    )
    spec = store.get_experiment(experiment_id)
    assert spec is not None
config = json.loads(Path(config_path).read_text())
application = build_executable_application(store, experiment_id, config)
result = application.run_executable(experiment_id)
print(json.dumps({{
    "gate": result.gate_status,
    "resumed": result.resumed,
    "trial_count": len(store.list_trials(experiment_id)),
}}))
store.close()
"""

_RESUME_INSPECT = """
import json
import sys
from pathlib import Path

sys.path.insert(0, {src!r})

import optuna
from optimizer_platform.bootstrap.runtime import build_executable_application
from optimizer_platform.infrastructure.persistence.sqlite_store import SqliteStore

db_path, config_path, experiment_id = sys.argv[1], sys.argv[2], sys.argv[3]
store = SqliteStore(db_path)
config = json.loads(Path(config_path).read_text())
storage = config["optimizer"]["storage"]
application = build_executable_application(store, experiment_id, config)


class CountingRunner:
    def __init__(self, inner):
        self._inner = inner
        self.calls = 0

    def capabilities(self):
        return self._inner.capabilities()

    def run(self, request):
        self.calls += 1
        return self._inner.run(request)


runner = CountingRunner(application.runner)
application.runner = runner


def inspect():
    names = sorted(str(name) for name in optuna.get_all_study_names(storage=storage))
    trial_counts = {{}}
    for name in names:
        study = optuna.load_study(study_name=name, storage=storage)
        trial_counts[name] = len(study.get_trials(deepcopy=False))
    return {{
        "study_count": len(names),
        "study_names": names,
        "trial_counts": trial_counts,
    }}


before = inspect()
result = application.run_executable(experiment_id)
after = inspect()
settled = store.budget_snapshot(experiment_id)["settled_total"]
getter = getattr(store, "get_study_binding", None)
binding = getter(experiment_id, "optuna") if callable(getter) else None
study_name = binding.study_name if binding is not None else None
next_number = None
if study_name is not None:
    # An explicit ask *after* the resume inspection: the number must continue
    # above the already-settled trial instead of restarting.
    opened = optuna.load_study(study_name=study_name, storage=storage)
    next_number = opened.ask().number
print(json.dumps({{
    "gate": result.gate_status,
    "resumed": result.resumed,
    "runner_calls": runner.calls,
    "settled_total": settled,
    "before": before,
    "after": after,
    "binding_study_name": study_name,
    "next_number": next_number,
}}))
store.close()
"""

_BUILD_PROBE = """
import json
import sys
from pathlib import Path

sys.path.insert(0, {src!r})

import optuna
from optimizer_platform.bootstrap.runtime import build_executable_application
from optimizer_platform.infrastructure.persistence.sqlite_store import SqliteStore

db_path, config_path, experiment_id = sys.argv[1], sys.argv[2], sys.argv[3]
store = SqliteStore(db_path)
config = json.loads(Path(config_path).read_text())
storage = config["optimizer"]["storage"]
getter = getattr(store, "get_study_binding", None)
try:
    application = build_executable_application(store, experiment_id, config)
except Exception as exc:
    binding = getter(experiment_id, "optuna") if callable(getter) else None
    print(json.dumps({{
        "error": type(exc).__name__,
        "message": str(exc),
        "binding_study_name": binding.study_name if binding is not None else None,
    }}))
    sys.exit(3)
binding = getter(experiment_id, "optuna") if callable(getter) else None
studies = optuna.get_all_study_names(storage=storage)
print(json.dumps({{
    "error": None,
    "binding_study_name": binding.study_name if binding is not None else None,
    "binding_id": binding.binding_id if binding is not None else None,
    "study_count": len(studies),
}}))
store.close()
"""


def _runtime_config(
    tmp_path: Path, *, low: int = 1, high: int = 8, base_url: str, storage_url: str
) -> dict:
    verifier = [
        sys.executable,
        "-c",
        (
            "import json; from pathlib import Path; data=json.loads(Path('response.txt').read_text()); "
            "print(json.dumps({'score': data['score'], 'success': True}))"
        ),
    ]
    tasks = [
        {
            "task_id": f"t{index}",
            "revision": "r1",
            "split": "validation",
            "input": str(index - 1),
            "verifier_ref": "score",
            "environment_digest": "env-1",
        }
        for index in (1, 2)
    ]
    registry = [
        {
            "task_id": task["task_id"],
            "revision": "r1",
            "verifier_ref": "score",
            "split": "validation",
            "environment_digest": "env-1",
            "verifier_revision": "verifier-1",
        }
        for task in tasks
    ]
    return {
        "executor": "model_backend",
        "workspace_root": str(tmp_path / "workspaces"),
        "tasks": tasks,
        "task_registry": registry,
        "verifiers": {"score": verifier},
        "timeout_seconds": 10,
        "model_backend": {
            "base_url": base_url,
            "api_key_env": None,
            "timeout": 5,
        },
        "optimizer": {
            "type": "optuna",
            "parameter": "model_ref",
            "choices": ["candidate"],
            "low": low,
            "high": high,
            "storage": storage_url,
            "cost_breakdown": dict(_COST),
        },
        "reservation_micro_usd": 1_000_000,
        "baseline_reservation_micro_usd": 1_000_000,
    }


def _write(scripts: Path, name: str, template: str) -> Path:
    script = scripts / name
    script.write_text(template.format(src=str(SRC)))
    return script


def _spawn(
    script: Path, db: Path, config: Path, experiment_id: str
) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC)
    env["NO_PROXY"] = "127.0.0.1,localhost"
    env["no_proxy"] = "127.0.0.1,localhost"
    return subprocess.run(  # noqa: PLW1510
        [sys.executable, str(script), str(db), str(config), experiment_id],
        capture_output=True,
        text=True,
        cwd=str(REPO),
        env=env,
        timeout=180,
    )


def _payload(completed: subprocess.CompletedProcess) -> dict:
    assert completed.stdout.strip(), f"no stdout; stderr={completed.stderr[-800:]}"
    return json.loads(completed.stdout.strip().splitlines()[-1])


def _settled_after(db: Path, experiment_id: str) -> int:
    from optimizer_platform.infrastructure.persistence.sqlite_store import SqliteStore

    store = SqliteStore(db)
    try:
        return store.budget_snapshot(experiment_id)["settled_total"]
    finally:
        store.close()


def _study_snapshot(storage_url: str) -> dict:
    names = sorted(
        str(name) for name in optuna.get_all_study_names(storage=storage_url)
    )
    counts = {}
    for name in names:
        study = optuna.load_study(study_name=name, storage=storage_url)
        counts[name] = len(study.get_trials(deepcopy=False))
    return {"study_count": len(names), "study_names": names, "trial_counts": counts}


@pytest.fixture()
def env(tmp_path):
    requests: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length))
            requests.append(payload)
            model = payload["model"]
            index = int(payload["messages"][0]["content"])
            score = ([0.1, 0.2] if model == "base" else [0.9, 0.8])[index]
            cost = 300_000 if model == "base" else 250_000
            body = json.dumps(
                {
                    "choices": [{"message": {"content": json.dumps({"score": score})}}],
                    "usage": {
                        "prompt_tokens": 1,
                        "completion_tokens": 1,
                        "total_tokens": 2,
                    },
                    "cost_micro_usd": cost,
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args) -> None:
            return

    os.environ.setdefault("NO_PROXY", "127.0.0.1,localhost")
    os.environ.setdefault("no_proxy", "127.0.0.1,localhost")
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        db = tmp_path / "platform.sqlite"
        storage_url = f"sqlite:///{tmp_path / 'optuna.sqlite'}"
        base_url = f"http://127.0.0.1:{server.server_port}/v1"
        config = _runtime_config(tmp_path, storage_url=storage_url, base_url=base_url)
        config_path = tmp_path / "runtime.json"
        config_path.write_text(json.dumps(config))
        scripts = tmp_path / "scripts"
        scripts.mkdir()
        yield {
            "db": db,
            "storage_url": storage_url,
            "config": config,
            "config_path": config_path,
            "requests": requests,
            "run": _write(scripts, "run_experiment.py", _RUN_EXPERIMENT),
            "inspect": _write(scripts, "resume_inspect.py", _RESUME_INSPECT),
            "probe": _write(scripts, "build_probe.py", _BUILD_PROBE),
        }
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_resume_reopens_same_study_and_resume_alone_adds_nothing(env) -> None:
    db = env["db"]
    first = _spawn(env["run"], db, env["config_path"], "e")
    assert first.returncode == 0, first.stderr[-800:]
    first_payload = _payload(first)
    assert first_payload["gate"] == "PASS"
    assert first_payload["trial_count"] == 1
    settled_after_a = _settled_after(db, "e")
    requests_after_a = len(env["requests"])
    assert requests_after_a == 4  # baseline + candidate, two tasks each

    second = _spawn(env["inspect"], db, env["config_path"], "e")
    assert second.returncode == 0, second.stderr[-800:]
    payload = _payload(second)

    # One Study total; the settled trial is still there before any new ask.
    assert payload["before"]["study_count"] == 1
    assert payload["before"]["trial_counts"] == {payload["binding_study_name"]: 1}
    # Resume alone: no ask (trial count unchanged), no model/runner call, no settlement.
    assert payload["after"]["study_count"] == 1
    assert payload["after"]["trial_counts"] == payload["before"]["trial_counts"]
    assert payload["runner_calls"] == 0
    assert len(env["requests"]) == requests_after_a
    assert payload["settled_total"] == settled_after_a
    assert payload["resumed"] is True
    # The next trial number continues above the settled trial.
    assert payload["next_number"] == 1


def test_search_spec_mismatch_does_not_fall_back_to_create(env) -> None:
    db = env["db"]
    first = _spawn(env["run"], db, env["config_path"], "e")
    assert first.returncode == 0, first.stderr[-800:]

    mismatched = _runtime_config(
        env["config_path"].parent,
        low=2,
        high=8,
        storage_url=env["storage_url"],
        base_url=env["config"]["model_backend"]["base_url"],
    )
    mismatch_path = env["config_path"].parent / "runtime-mismatch.json"
    mismatch_path.write_text(json.dumps(mismatched))

    probe = _spawn(env["probe"], db, mismatch_path, "e")
    assert probe.returncode == 3, probe.stdout + probe.stderr[-800:]
    payload = _payload(probe)
    assert payload["error"] == "SearchSpecMismatchError"

    snapshot = _study_snapshot(env["storage_url"])
    assert snapshot["study_count"] == 1  # no replacement study was created
    assert list(snapshot["trial_counts"].values()) == [1]


def test_deleted_study_does_not_fall_back_to_create(env) -> None:
    from optimizer_platform.infrastructure.persistence.sqlite_store import SqliteStore

    db = env["db"]
    first = _spawn(env["run"], db, env["config_path"], "e")
    assert first.returncode == 0, first.stderr[-800:]

    store = SqliteStore(db)
    binding = store.get_study_binding("e", "optuna")
    store.close()
    assert binding is not None and binding.study_name

    optuna.delete_study(study_name=binding.study_name, storage=env["storage_url"])

    probe = _spawn(env["probe"], db, env["config_path"], "e")
    assert probe.returncode == 3, probe.stdout + probe.stderr[-800:]
    payload = _payload(probe)
    assert payload["error"] == "StudyMissingError"
    assert payload["binding_study_name"] == binding.study_name

    assert _study_snapshot(env["storage_url"])["study_count"] == 0  # never recreated


def test_separate_experiments_stay_isolated(env) -> None:
    db = env["db"]
    first = _spawn(env["run"], db, env["config_path"], "e1")
    assert first.returncode == 0, first.stderr[-800:]
    second = _spawn(env["run"], db, env["config_path"], "e2")
    assert second.returncode == 0, second.stderr[-800:]

    snapshot = _study_snapshot(env["storage_url"])
    assert snapshot["study_count"] == 2
    counts = snapshot["trial_counts"]
    assert set(counts.values()) == {1}

    from optimizer_platform.infrastructure.persistence.sqlite_store import SqliteStore

    store = SqliteStore(db)
    binding1 = store.get_study_binding("e1", "optuna")
    binding2 = store.get_study_binding("e2", "optuna")
    store.close()
    assert binding1 is not None and binding2 is not None
    assert binding1.study_name != binding2.study_name
    assert binding1.study_name in counts and binding2.study_name in counts


def test_concurrent_initialization_converges_on_one_identifier(env) -> None:
    db = env["db"]
    from optimizer_platform.infrastructure.persistence.sqlite_store import SqliteStore

    store = SqliteStore(db)
    store.create_experiment(
        experiment_id="e",
        baseline={"model_ref": "base", "prompt_ref": "p1"},
        candidate={"model_ref": "candidate", "prompt_ref": "p1"},
        budget_limit=10_000_000,
        quality_floor=0.5,
        tolerance=0.0,
        min_samples=2,
        baseline_quality=0.1,
        candidate_quality=0.85,
    )
    store.close()

    probe = env["probe"]
    spawn_env = {**os.environ, "PYTHONPATH": str(SRC)}
    first = subprocess.Popen(
        [sys.executable, str(probe), str(db), str(env["config_path"]), "e"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=str(REPO),
        env=spawn_env,
    )
    second = subprocess.Popen(
        [sys.executable, str(probe), str(db), str(env["config_path"]), "e"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=str(REPO),
        env=spawn_env,
    )
    out1, err1 = first.communicate(timeout=180)
    out2, err2 = second.communicate(timeout=180)
    assert first.returncode == 0, err1[-800:]
    assert second.returncode == 0, err2[-800:]
    payload1 = json.loads(out1.strip().splitlines()[-1])
    payload2 = json.loads(out2.strip().splitlines()[-1])
    assert payload1["error"] is None and payload2["error"] is None
    assert payload1["binding_study_name"] == payload2["binding_study_name"]
    assert payload1["binding_id"] == payload2["binding_id"]
    assert payload1["study_count"] == 1
    assert payload2["study_count"] == 1
