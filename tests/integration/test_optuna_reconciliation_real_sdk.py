"""F02 real-SDK job: crash at an ask/tell/adoption boundary, resume in a new process.

This is the real-SDK job and must run under the pinned optuna environment
(``pytest.importorskip("optuna")``); the system-python suite skips it.  The
fake-path reconciliation tests live in tests/integration/test_optuna_reconciliation.py
and tests/unit separately.

Process A stops the run with a KeyboardInterrupt at one boundary (after the
ask, right after the committed notification, before adoption).  Process B
rebuilds the same experiment through the normal bootstrap and checks the
post-conditions through the SDK public read API and the durable records:
confirmed results are reused without a resend, the best TOLD trial is
confirmed under a fresh evaluation ID, and promotion happens only on a
passing gate plus the generation CAS.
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

_RUN_WITH_CRASH = """
import json
import sys
from pathlib import Path

sys.path.insert(0, {src!r})

import optuna
from optimizer_platform.bootstrap.runtime import build_executable_application
from optimizer_platform.infrastructure.persistence.sqlite_store import SqliteStore

db_path, config_path, experiment_id, boundary = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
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
config = json.loads(Path(config_path).read_text())
application = build_executable_application(store, experiment_id, config)

if boundary == "post_ask":
    inner = application.runner

    class CrashRunner:
        def __init__(self):
            self.calls = 0

        def capabilities(self):
            return inner.capabilities()

        def run(self, request):
            self.calls += 1
            if self.calls == 3:  # baseline t1/t2, crash on the first candidate task
                raise KeyboardInterrupt
            return inner.run(request)

    application.runner = CrashRunner()
elif boundary == "post_tell":
    original_tell = optuna.study.Study.tell

    def crashing_tell(self, trial, values=None, state=None, skip_if_finished=False):
        committed = original_tell(
            self, trial, values=values, state=state, skip_if_finished=skip_if_finished
        )
        # The notification committed; the process dies before the TOLD record.
        raise KeyboardInterrupt

    optuna.study.Study.tell = crashing_tell
elif boundary == "pre_promote":
    original_promote = SqliteStore.promote

    def crashing_promote(self, *args, **kwargs):
        raise KeyboardInterrupt

    SqliteStore.promote = crashing_promote

try:
    application.run_executable(experiment_id)
except KeyboardInterrupt:
    pass

study_name = store.get_study_binding(experiment_id, "optuna").study_name
opened = optuna.load_study(study_name=study_name, storage=config["optimizer"]["storage"])
binding = store.list_trial_bindings(experiment_id)[0]
intent = store.get_feedback_intent(binding.binding_id)
print(json.dumps({{
    "binding_state": binding.state,
    "intent_state": intent.state if intent else None,
    "trials": [
        {{"number": t.number, "state": t.state.name, "value": t.value}}
        for t in opened.get_trials(deepcopy=False)
    ],
    "active_hash": store.active(),
    "generation": store.load_deployment().generation,
    "settled_total": store.budget_snapshot(experiment_id)["settled_total"],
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

ask_calls = 0
tell_calls = 0
original_ask = optuna.study.Study.ask
original_tell = optuna.study.Study.tell


def counting_ask(self, *args, **kwargs):
    global ask_calls
    ask_calls += 1
    return original_ask(self, *args, **kwargs)


def counting_tell(self, *args, **kwargs):
    global tell_calls
    tell_calls += 1
    return original_tell(self, *args, **kwargs)


optuna.study.Study.ask = counting_ask
optuna.study.Study.tell = counting_tell

application = build_executable_application(store, experiment_id, config)
inner = application.runner


class CountingRunner:
    def __init__(self):
        self.calls = 0

    def capabilities(self):
        return inner.capabilities()

    def run(self, request):
        self.calls += 1
        return inner.run(request)


runner = CountingRunner()
application.runner = runner

before_active = store.active()
before_generation = store.load_deployment().generation
before_settled = store.budget_snapshot(experiment_id)["settled_total"]
result = application.run_executable(experiment_id)
after_active = store.active()
after_generation = store.load_deployment().generation

study_name = store.get_study_binding(experiment_id, "optuna").study_name
opened = optuna.load_study(study_name=study_name, storage=storage)
binding = store.list_trial_bindings(experiment_id)[0]
intent = store.get_feedback_intent(binding.binding_id)
trials = [
    {{"number": t.number, "state": t.state.name, "value": t.value}}
    for t in opened.get_trials(deepcopy=False)
]
print(json.dumps({{
    "gate": result.gate_status,
    "resumed": result.resumed,
    "promoted": result.promoted,
    "candidate_hash": result.candidate_hash,
    "reasons": list(result.reasons),
    "ask_calls": ask_calls,
    "tell_calls": tell_calls,
    "runner_calls": runner.calls,
    "binding_state": binding.state,
    "intent_state": intent.state if intent else None,
    "intent_value": intent.value if intent else None,
    "confirmations": store.list_confirmation_evaluations(experiment_id),
    "trials": trials,
    "before_active": before_active,
    "after_active": after_active,
    "before_generation": before_generation,
    "after_generation": after_generation,
    "settled_before": before_settled,
    "settled_after": store.budget_snapshot(experiment_id)["settled_total"],
    "open_reservations": store.budget_snapshot(experiment_id).get("open_reservations", []),
}}))
store.close()
"""


def _runtime_config(tmp_path: Path, *, base_url: str, storage_url: str) -> dict:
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
            "low": 1,
            "high": 8,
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


def _spawn(script: Path, args: list[str]) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC)
    env["NO_PROXY"] = "127.0.0.1,localhost"
    env["no_proxy"] = "127.0.0.1,localhost"
    return subprocess.run(  # noqa: PLW1510
        [sys.executable, str(script), *args],
        capture_output=True,
        text=True,
        cwd=str(REPO),
        env=env,
        timeout=180,
    )


def _payload(completed: subprocess.CompletedProcess) -> dict:
    assert completed.stdout.strip(), f"no stdout; stderr={completed.stderr[-800:]}"
    return json.loads(completed.stdout.strip().splitlines()[-1])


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
            "config_path": config_path,
            "requests": requests,
            "crash": _write(scripts, "run_with_crash.py", _RUN_WITH_CRASH),
            "resume": _write(scripts, "resume_inspect.py", _RESUME_INSPECT),
        }
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def _run_boundary(env, boundary: str) -> tuple[dict, dict]:
    """Process A stops at the boundary; process B resumes.  Returns payloads."""

    first = _spawn(
        env["crash"], [str(env["db"]), str(env["config_path"]), "e", boundary]
    )
    assert first.returncode == 0, first.stderr[-800:]
    crashed = _payload(first)
    second = _spawn(env["resume"], [str(env["db"]), str(env["config_path"]), "e"])
    assert second.returncode == 0, second.stderr[-800:]
    return crashed, _payload(second)


def test_post_ask_crash_resume_holds_without_duplicate_ask(env) -> None:
    crashed, resumed = _run_boundary(env, "post_ask")

    # Crash point: the binding is linked, the upstream trial is still running.
    assert crashed["binding_state"] == "PROPOSED"
    assert crashed["intent_state"] is None
    assert crashed["trials"] == [{"number": 0, "state": "RUNNING", "value": None}]
    assert crashed["active_hash"] is None

    assert resumed["gate"] == "INCONCLUSIVE"
    assert resumed["reasons"] == ["execution_reconciliation_required"]
    assert resumed["resumed"] is True
    assert resumed["promoted"] is False
    # Resume alone adds nothing: no ask, no notification, no runner call, no settlement.
    assert resumed["ask_calls"] == 0
    assert resumed["tell_calls"] == 0
    assert resumed["runner_calls"] == 0
    assert len(resumed["trials"]) == 1
    assert resumed["settled_after"] == resumed["settled_before"]
    assert (
        len(resumed["open_reservations"]) == 1
    )  # the candidate reservation stays held
    assert resumed["binding_state"] == "PROPOSED"  # waiting, never auto-promoted
    assert resumed["confirmations"] == []
    assert resumed["after_active"] is None
    assert resumed["after_generation"] == 0


def test_post_tell_crash_resume_reconciles_and_promotes_once(env) -> None:
    crashed, resumed = _run_boundary(env, "post_tell")

    # Crash point: the notification committed upstream, the TOLD record did not.
    assert crashed["binding_state"] == "TELL_PENDING"
    assert crashed["intent_state"] == "TELL_PENDING"
    assert crashed["trials"] == [
        {"number": 0, "state": "COMPLETE", "value": pytest.approx(0.85)}
    ]
    assert crashed["active_hash"] is None

    assert resumed["gate"] == "PASS"
    assert resumed["resumed"] is True
    assert resumed["promoted"] is True
    # The committed notification is reused as TOLD without a resend.
    assert resumed["tell_calls"] == 0
    assert resumed["ask_calls"] == 0
    assert resumed["runner_calls"] == 0
    assert resumed["binding_state"] == "TOLD"
    assert resumed["intent_state"] == "TOLD"
    assert resumed["intent_value"] == pytest.approx(0.85)
    assert resumed["before_active"] is None
    assert resumed["after_active"] == resumed["candidate_hash"]
    assert resumed["before_generation"] == 0
    assert resumed["after_generation"] == 1
    assert resumed["settled_after"] == resumed["settled_before"]
    assert len(resumed["confirmations"]) == 1
    confirmation = resumed["confirmations"][0]
    assert confirmation["gate_status"] == "PASS"
    assert confirmation["candidate_hash"] == resumed["candidate_hash"]
    assert confirmation["upstream_number"] == 0
    assert len(confirmation["evaluation_id"]) == 32  # fresh confirmation evaluation ID


def test_pre_promotion_crash_resume_promotes_with_confirmation_id(env) -> None:
    crashed, resumed = _run_boundary(env, "pre_promote")

    # Crash point: everything settled and told; adoption itself never ran.
    assert crashed["binding_state"] == "TOLD"
    assert crashed["intent_state"] == "TOLD"
    assert crashed["trials"] == [
        {"number": 0, "state": "COMPLETE", "value": pytest.approx(0.85)}
    ]
    assert crashed["active_hash"] is None
    assert crashed["generation"] == 0

    assert resumed["gate"] == "PASS"
    assert resumed["resumed"] is True
    assert resumed["promoted"] is True
    assert resumed["tell_calls"] == 0  # no resend of the committed notification
    assert resumed["ask_calls"] == 0
    assert resumed["runner_calls"] == 0
    assert resumed["before_active"] is None
    assert resumed["after_active"] == resumed["candidate_hash"]
    assert resumed["after_generation"] == 1
    assert resumed["settled_after"] == resumed["settled_before"]
    assert len(resumed["confirmations"]) == 1
    assert resumed["confirmations"][0]["gate_status"] == "PASS"
    assert len(resumed["confirmations"][0]["evaluation_id"]) == 32
