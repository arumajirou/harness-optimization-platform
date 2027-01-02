import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from optimizer_platform.contracts.benchmark import BenchmarkConfig
from optimizer_platform.integrations.benchmarks.chat import BenchmarkChat
from optimizer_platform.integrations.benchmarks.text_tasks import longbench, longmemeval


@pytest.fixture
def endpoint():
    requests = []
    responses = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(data)
            response = {
                "id": "mock",
                "model": data["model"],
                "choices": [
                    {
                        "message": {"role": "assistant", "content": responses.pop(0)},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 3},
            }
            body = json.dumps(response).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}/v1", requests, responses
    server.shutdown()
    server.server_close()
    thread.join()


def config(tmp_path, endpoint, **changes):
    return BenchmarkConfig.from_mapping(
        {
            "suite": "longbench",
            "run_id": "text",
            "revision": "a" * 40,
            "model": "swift",
            "task_ids": ["q1"],
            "output_dir": str(tmp_path),
            "dataset": str(tmp_path / "data.json"),
            "source_dir": str(tmp_path),
            "endpoint": endpoint,
            "allow_model_calls": True,
            **changes,
        }
    )


def test_longbench_keeps_answers_out_of_generation_and_uses_extractor(
    tmp_path, endpoint
):
    url, requests, responses = endpoint
    responses.append("The correct answer is (B)")
    (tmp_path / "pred.py").write_text(
        "def extract_answer(response):\n    return response[-2]\n"
    )
    (tmp_path / "prompts").mkdir()
    (tmp_path / "prompts/0shot.txt").write_text(
        "$DOC$\n$Q$\nA:$C_A$ B:$C_B$ C:$C_C$ D:$C_D$"
    )
    (tmp_path / "data.json").write_text(
        json.dumps(
            [
                {
                    "_id": "q1",
                    "context": "context",
                    "question": "question",
                    "choice_A": "one",
                    "choice_B": "two",
                    "choice_C": "three",
                    "choice_D": "four",
                    "answer": "B",
                    "secret_answer_metadata": "DO_NOT_SEND",
                }
            ]
        )
    )
    c = config(tmp_path, url, reasoning_effort="high", max_output_tokens=128)
    longbench(c)
    assert len(requests) == 1
    assert "DO_NOT_SEND" not in json.dumps(requests)
    assert requests[0]["reasoning_effort"] == "high"
    assert requests[0]["max_tokens"] == 128
    assert (
        json.loads((c.run_dir / "native-results.json").read_text())[0]["judge"] is True
    )


def test_memory_answer_only_reaches_explicit_judge(tmp_path, endpoint):
    url, requests, responses = endpoint
    responses.extend(["model guess", "yes"])
    directory = tmp_path / "src/evaluation"
    directory.mkdir(parents=True)
    (directory / "evaluate_qa.py").write_text(
        "def get_anscheck_prompt(task, question, answer, response, abstention=False):\n    return answer + ':' + response\n"
    )
    (tmp_path / "data.json").write_text(
        json.dumps(
            [
                {
                    "question_id": "q1",
                    "question_type": "single-session-user",
                    "question": "What?",
                    "answer": "PRIVATE_GOLD_ANSWER",
                    "haystack_sessions": [
                        [{"role": "user", "content": "history", "has_answer": True}]
                    ],
                    "answer_session_ids": ["PRIVATE_LABEL"],
                }
            ]
        )
    )
    c = config(tmp_path, url, suite="longmemeval", judge_model="independent-judge")
    longmemeval(c)
    assert requests[0]["model"] == "swift"
    assert "PRIVATE_GOLD_ANSWER" not in json.dumps(requests[0])
    assert "PRIVATE_LABEL" not in json.dumps(requests[0])
    assert requests[1]["model"] == "independent-judge"
    assert "PRIVATE_GOLD_ANSWER" in json.dumps(requests[1])


def test_no_model_call_without_opt_in(tmp_path, endpoint):
    url, requests, _ = endpoint
    with pytest.raises(ValueError, match="allow_model_calls"):
        BenchmarkChat(config(tmp_path, url, allow_model_calls=False))
    assert requests == []
