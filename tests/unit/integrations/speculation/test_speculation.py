from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from optimizer_platform.integrations.speculation import (
    progress,
    report,
    server,
    workload,
)
from optimizer_platform.integrations.speculation.__main__ import main
from optimizer_platform.integrations.speculation.config import ConfigError, load
from optimizer_platform.integrations.speculation.run import (
    RunRefused,
    read_records,
    run,
    schedule,
)
from optimizer_platform.integrations.speculation.workload import Reply
from optimizer_platform.modules.evaluation.study import load_study

ROOT = Path(__file__).resolve().parents[4]
SHIPPED = ROOT / "configs/experiments/speculation/basalt.toml"
FAKE = Path(__file__).with_name("fake_engine.py")


@pytest.fixture
def port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture
def config(tmp_path, port):
    def write(*variants: str) -> Path:
        body = f"""
[study]
id = "s"
title = "t"
question = "q"
environment = {{ "GPU" = "g" }}
limits = ["l"]
[server]
home = ""
pack = ""
port = {port}
max_context = 1000
startup_timeout = 20
command = [{json.dumps(sys.executable)}, {json.dumps(str(FAKE))}, "{{port}}", {json.dumps(str(tmp_path / "asked"))}]
[[variants]]
id = "today"
title = "Today"
description = "d"
"""
        for name in variants:
            body += (
                f'[[variants]]\nid = "{name}"\ntitle = "{name}"\ndescription = "d"\nflags = {{ "--{name}" = true }}\n'
            )
        path = tmp_path / "study.toml"
        path.write_text(body, encoding="utf-8")
        return path

    return write


def go(study, out, **options):
    settings = {"rounds": 1, "samples": 1, "records": 20, "check_gpu": False, "say": lambda _: None, **options}
    return run(study, out, study.variants, **settings)


# config


def test_shipped_config_starts_the_engine_as_today_and_skips_what_is_not_prepared():
    study = load(SHIPPED, {"SPEED_BASALT": "/b", "SPEED_PACK": "/m.basalt"})
    assert study.baseline.command == (
        "taskset", "-c", "0-7", "/b/.venv/bin/python", "-m", "serve.server", "--engine-bin", "/b/bin/basalt",
        "--model", "/m.basalt", "--host", "127.0.0.1", "--port", "18931", "--max-context", "524288", "--kv", "int8",
    )  # fmt: skip
    by_id = {variant.id: variant for variant in study.variants}
    assert by_id["kv-nvfp4"].command[-2:] == ("--kv", "nvfp4")
    assert by_id["all-cores"].command[0] == "/b/.venv/bin/python"
    assert by_id["draft-agent"].missing == ("SPEED_PACK_AGENT",)
    assert by_id["engine-new"].missing == ("SPEED_BASALT_NEW",)
    assert len({variant.digest for variant in study.variants}) == len(study.variants)


@pytest.mark.parametrize("flag", ["--host", "--port", "--model", "nodash"])
def test_a_variant_cannot_take_over_address_or_model(tmp_path, flag):
    path = tmp_path / "bad.toml"
    path.write_text(SHIPPED.read_text(encoding="utf-8").replace('"--spec"', f'"{flag}"'), encoding="utf-8")
    with pytest.raises(ConfigError, match="not allowed"):
        load(path, {})


def test_unknown_keys_are_refused(tmp_path):
    path = tmp_path / "bad.toml"
    path.write_text(SHIPPED.read_text(encoding="utf-8").replace("startup_timeout", "startup_time"), encoding="utf-8")
    with pytest.raises(ConfigError, match="startup_time"):
        load(path, {})


# workload


def test_every_variant_gets_the_same_prompts_and_no_prompt_repeats():
    first, again, other = (workload.build(repeat, 50) for repeat in (0, 0, 1))
    assert [problem.messages for problem in first] == [problem.messages for problem in again]
    assert {problem.group for problem in first} == set(workload.GROUPS)
    openings = [problem.messages[0]["content"][:20] for problem in first + other]
    assert len(set(openings)) == len(openings)


def test_checks_accept_right_answers_and_refuse_wrong_ones():
    problems = {problem.id: problem for problem in workload.build(3, 50)}

    prompt = problems["edit-0"].messages[0]["content"]
    old, new = prompt.split("`")[1], prompt.split("`")[3]
    source = prompt.split("```python\n")[1].split("\n```")[0]
    edited = source.replace(old, new)
    assert problems["edit-0"].check(Reply(f"Done.\n```python\n{edited}\n```", "stop"))
    assert not problems["edit-0"].check(Reply(f"```python\n{source}\n```", "stop"))
    assert not problems["edit-0"].check(Reply(f"```python\n{edited}\npass\n```", "stop"))

    words = problems["tool-0"].messages[0]["content"].split()[1:]
    arguments = {"path": words[7].rstrip("."), "start_line": int(words[3]), "end_line": int(words[5])}
    assert problems["tool-0"].check(Reply("", "tool_calls", (("read_file", json.dumps(arguments)),)))
    assert not problems["tool-0"].check(Reply("", "tool_calls", (("read_file", "{"),)))
    assert not problems["tool-0"].check(Reply("", "tool_calls", (("run_tests", json.dumps(arguments)),)))

    names = problems["code-0"].messages[0]["content"].split("functions ")[1].split(" to ")[0].split(", ")
    module = "\n".join(f"def {name}():\n    pass" for name in names)
    assert problems["code-0"].check(Reply(f"```python\n{module}\n```", "stop"))
    assert not problems["code-0"].check(Reply("```python\ndef (\n```", "stop"))

    sentence = "これは港町の図書館の話です。"
    assert problems["prose-0"].check(Reply(sentence * 40, "stop"))
    assert not problems["prose-0"].check(Reply(sentence * 40, "length"))


def test_lookup_answers_come_from_the_document_and_the_first_conversation_returns():
    problems = {problem.id: problem for problem in workload.build(0, 60)}
    text = problems["long-0"].messages[0]["content"]
    key = text.split("stock of record ")[1].split("?")[0]
    stock = int(text.split(f"Record {key}: stock ")[1].split(",")[0])
    assert problems["long-0"].check(Reply(f"**Answer: {stock:,}**", "stop"))
    assert not problems["long-0"].check(Reply(f"Answer: {stock + 1}", "stop"))
    switch = problems["switch-0"]
    assert len(switch.before) == 3
    assert switch.messages[0] == switch.before[0][0]


def test_reason_answers_are_never_trivial():
    for repeat in range(50):
        problem = next(p for p in workload.build(repeat, 10) if p.id == "reason-0")
        assert not problem.check(Reply("Answer: 0", "stop"))


# running


def test_order_is_reversed_every_other_round():
    assert schedule(["a", "b"], 3) == [(0, "a"), (0, "b"), (1, "b"), (1, "a"), (2, "a"), (2, "b")]  # type: ignore[list-item]


def test_run_resumes_reports_and_exports_only_public_fields(config, tmp_path, port, capsys):
    path = config("fast")
    study, out = load(path), tmp_path / "run"
    log = go(study, out)
    assert not server.port_in_use(port)
    count = len(workload.build(0, 20))
    records = read_records(log)
    assert len(records) == 2 * count
    assert {r["score"] for r in records if r["group"] == "long"} == {1.0}
    before = (tmp_path / "asked").read_text()
    asked = [json.loads(line)["body"] for line in before.splitlines()]
    assert any("tools" in body for body in asked) and all(len(body["messages"]) in (1, 3) for body in asked)

    # A cut-off line, as after a power failure, costs one problem and nothing else.
    text = log.read_text(encoding="utf-8")
    log.write_text(text[: text.rstrip().rfind("\n") + 1] + '{"vari', encoding="utf-8")
    assert len(read_records(log)) == 2 * count - 1

    speed = report.compare(records, "fast", "today")
    assert speed is not None and speed["ratio"] == pytest.approx(2.0) and speed["low"] == pytest.approx(2.0)
    page = report.markdown(study, records)
    assert "| fast fast | 速い | 2.00倍（2.00〜2.00）" in page and "50.0%" in page

    log.write_text(text, encoding="utf-8")
    shown = progress.render(out)
    assert f"100%  {2 * count}/{2 * count}件" in shown and "2.00倍" in shown and "終わりました" in shown
    go(study, out)
    assert (tmp_path / "asked").read_text() == before  # nothing left to do, no server started

    target = tmp_path / "results" / "20261229-speed"
    arguments = ["--config", str(path), "export", "--out", str(out), "--to", str(target), "--date", "2026-12-29"]
    assert main(arguments) == 0
    trials = [json.loads(line) for line in (target / "trials.jsonl").read_text().splitlines()]
    allowed = {"problem", "group", "variant", "repeat", "score", "seconds", "think_tokens", "output_tokens"}
    assert len(trials) == 2 * count and all(set(trial) == allowed for trial in trials)
    shared = load_study(target)
    assert shared.id == "20261229-speed" and "「fast」は2.00倍" in shared.summary
    published = (target / "study.json").read_text() + (target / "trials.jsonl").read_text()
    assert "SECRET" not in published and str(tmp_path) not in published
    assert main(arguments) == 2  # results are never replaced
    capsys.readouterr()


def test_resume_continues_after_a_cut_off_line(config, tmp_path):
    study, out = load(config()), tmp_path / "run"
    log = go(study, out)
    lines = log.read_text(encoding="utf-8").splitlines()
    log.write_text("\n".join(lines[:-1]) + '\n{"vari', encoding="utf-8")
    go(study, out)
    assert len(read_records(log)) == len(lines)


def test_a_broken_variant_does_not_stop_the_others(config, tmp_path):
    said: list[str] = []
    log = go(load(config("broken", "fast")), tmp_path / "run", say=said.append)
    assert {record["variant"] for record in read_records(log)} == {"today", "fast"}
    assert any("broken: server ended with exit code 3" in line for line in said)


def test_failed_requests_are_recorded_and_tried_again(config, tmp_path):
    study, out = load(config("failing")), tmp_path / "run"
    log = go(study, out, groups=("long", "reason"))
    failed = [record for record in read_records(log) if "error" in record]
    assert [(r["variant"], r["group"], r["score"]) for r in failed] == [("failing", "long", 0.0)]
    size = len(log.read_text().splitlines())
    go(study, out, groups=("long", "reason"))
    assert len(log.read_text().splitlines()) == size + 1


def test_records_of_another_setup_are_not_mixed(config, tmp_path):
    study, out = load(config()), tmp_path / "run"
    go(study, out, groups=("reason",))
    with pytest.raises(RunRefused, match="another setup"):
        go(study, out, groups=("reason",), effort="high")


def test_time_limit_stops_before_the_next_server(config, tmp_path):
    log = go(load(config()), tmp_path / "run", minutes=0)
    assert read_records(log) == []


def test_run_refuses_a_busy_port_and_a_busy_or_unknown_gpu(config, tmp_path, port, monkeypatch):
    study = load(config())
    with socket.socket() as other:
        other.bind(("127.0.0.1", port))
        other.listen()
        with pytest.raises(RunRefused, match="port"):
            go(study, tmp_path / "run")
    for used in (15000, None):
        monkeypatch.setattr(server, "gpu_used_mib", lambda _, used=used: used)
        with pytest.raises(RunRefused, match="GPU"):
            go(study, tmp_path / "run", check_gpu=True)
    assert not (tmp_path / "asked").exists()


def test_stopping_also_ends_children_but_not_other_programs(tmp_path, port, config):
    study = load(config())
    other = subprocess.Popen(["sleep", "30"])
    child = tmp_path / "child"
    variant = study.baseline
    shell = f'sleep 30 & echo $! > {child}; exec "$@"'
    wrapped = type(variant)(**{**variant.__dict__, "command": ("bash", "-c", shell, "x", *variant.command)})
    try:
        with server.running(wrapped, port, tmp_path / "log", 20):
            pid = int(child.read_text())
            os.kill(pid, 0)
        state = Path(f"/proc/{pid}/stat")
        assert not state.exists() or state.read_text().rsplit(")", 1)[1].split()[0] == "Z"
        assert other.poll() is None
    finally:
        other.kill()
        other.wait()


def test_progress_estimates_from_this_start_only(config, tmp_path, monkeypatch):
    study, out = load(config("fast")), tmp_path / "run"
    go(study, out, groups=("reason",))
    plan = json.loads((out / "plan.json").read_text())
    assert plan["total"] == 4
    # Two records came from an earlier start, two took 60 seconds, four are left.
    (out / "plan.json").write_text(json.dumps({**plan, "total": 8, "done_before": 2, "started": 1000}))
    shown = progress.render(out, now=1060)
    assert " 50%  4/8件" in shown and "残り約2分" in shown


# report


def _record(variant: str, problem: str, ms: float, score: float = 1.0) -> dict:
    return {
        "variant": variant, "problem": problem, "group": "reason", "repeat": 0, "score": score, "seconds": 1.0,
        "timings": {"predicted_n": 10, "predicted_ms": 10 * ms},
    }  # fmt: skip


def test_verdict_needs_enough_problems_and_a_range_clear_of_one():
    few = [_record(v, f"p{n}", ms) for v, ms in (("a", 2), ("b", 1)) for n in range(3)]
    speed = report.compare(few, "b", "a")
    assert speed is not None and speed["ratio"] == pytest.approx(2) and speed["low"] is None
    assert report.verdict(speed, 1, 1) == "データ不足"
    mixed = [_record("a", f"p{n}", 2) for n in range(6)] + [
        _record("b", f"p{n}", 1.9 if n % 2 else 2.1) for n in range(6)
    ]
    assert report.verdict(report.compare(mixed, "b", "a"), 1, 1) == "差は不明"
    clear = {"low": 1.1, "high": 1.2}
    assert report.verdict(clear, 1.0, 1.0) == "速い"
    assert report.verdict(clear, 0.8, 1.0) == "速いが正解が減った"
    assert report.verdict({"low": 0.8, "high": 0.9}, 1.0, 1.0) == "遅い"
    assert report.compare(few, "c", "a") is None


# command line


def test_check_skips_unprepared_variants_and_needs_the_baseline(monkeypatch, tmp_path, capsys):
    for name in ("SPEED_BASALT", "SPEED_PACK", "SPEED_PACK_AGENT", "SPEED_BASALT_NEW"):
        monkeypatch.delenv(name, raising=False)
    assert main(["--config", str(SHIPPED), "check"]) == 2
    assert "baseline cannot run" in capsys.readouterr().err
    pack = tmp_path / "m.basalt"
    pack.touch()
    monkeypatch.setenv("SPEED_BASALT", str(tmp_path))
    monkeypatch.setenv("SPEED_PACK", str(pack))
    assert main(["--config", str(SHIPPED), "check", "--stage", "drafter"]) == 0
    printed = capsys.readouterr().out
    assert "ok   today" in printed and "skip draft-agent: SPEED_PACK_AGENT is not set" in printed
    assert "spec-16" not in printed
