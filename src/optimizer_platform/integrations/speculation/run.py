"""Run the comparison: one server at a time, the same work for each."""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from . import server, workload
from .config import Study, Variant

PLAN = "plan.json"
_WARM_UP = "Count from 1 to 60, separated by commas."


class RunRefused(RuntimeError):
    """The run must not start in this state."""


def read_records(path: Path) -> list[dict[str, Any]]:
    """The last record of each (variant, problem, repeat); a cut-off last line is dropped."""

    if not path.exists():
        return []
    latest: dict[tuple[str, str, int], dict[str, Any]] = {}
    lines = path.read_text(encoding="utf-8").splitlines()
    for number, line in enumerate(lines, 1):
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            if number == len(lines):
                break
            raise
        latest[(record["variant"], record["problem"], record["repeat"])] = record
    return list(latest.values())


def _drop_cut_off_line(path: Path) -> None:
    """A run killed while writing leaves half a line; the next record must not be glued to it."""

    if path.exists():
        text = path.read_bytes()
        if text and not text.endswith(b"\n"):
            path.write_bytes(text[: text.rfind(b"\n") + 1])


def schedule(variants: Sequence[Variant], rounds: int) -> list[tuple[int, Variant]]:
    """Every other round runs backwards, so that slow drift (heat) hits all variants alike."""

    plan = []
    for number in range(rounds):
        order = list(variants) if number % 2 == 0 else list(reversed(variants))
        plan += [(number, variant) for variant in order]
    return plan


def measure(port: int, problem: workload.Problem, repeat: int, effort: str) -> dict[str, Any]:
    def body(messages: tuple[dict[str, str], ...], max_tokens: int) -> dict[str, Any]:
        value: dict[str, Any] = {
            "model": "speculation",
            "messages": list(messages),
            "max_tokens": max_tokens,
            "seed": 1000 + repeat,
            "reasoning_effort": effort,
        }
        if problem.tools:
            value["tools"] = list(problem.tools)
        return value

    record: dict[str, Any] = {"problem": problem.id, "group": problem.group, "repeat": repeat}
    started = time.perf_counter()
    try:
        for messages in problem.before:
            server.chat(port, body(messages, 64))
        started = time.perf_counter()
        reply, usage, timings = server.chat(port, body(problem.messages, problem.max_tokens))
    except server.ServerError as exc:
        return {**record, "score": 0.0, "seconds": time.perf_counter() - started, "error": str(exc)}
    record["seconds"] = time.perf_counter() - started
    record["score"] = 1.0 if problem.check(reply) else 0.0
    record["output_tokens"] = usage.get("completion_tokens")
    record["think_tokens"] = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens")
    record["timings"] = {key: value for key, value in timings.items() if isinstance(value, (int, float))}
    if not record["score"]:
        record["reply"] = reply.text[-2000:]  # to see why; stays in the local log, never exported
    return record


def run(
    study: Study,
    out: Path,
    variants: Sequence[Variant],
    *,
    rounds: int = 2,
    samples: int = 2,
    minutes: float | None = None,
    effort: str = "low",
    records: int = 4000,
    groups: Sequence[str] = tuple(workload.GROUPS),
    check_gpu: bool = True,
    say: Callable[[str], None] = print,
) -> Path:
    """Measure until done or until the time is up; a later call continues."""

    if server.port_in_use(study.port):
        raise RunRefused(f"port {study.port} is already in use")
    if check_gpu and not server.wait_for_gpu(study.gpu_index, study.gpu_max_used_mib, seconds=0):
        raise RunRefused("the GPU is in use or cannot be read; stop the other server first")
    out.mkdir(parents=True, exist_ok=True)
    log = out / "trials.raw.jsonl"
    setup = {"workload": workload.VERSION, "effort": effort, "records": records}
    _drop_cut_off_line(log)
    known = read_records(log)
    digests = {variant.id: variant.digest for variant in study.variants}
    for record in known:
        if record["setup"] != setup or record["digest"] != digests.get(record["variant"], record["digest"]):
            raise RunRefused("this folder holds records of another setup; use a new folder")
    done = {(r["variant"], r["problem"], r["repeat"]) for r in known if "error" not in r}
    deadline = None if minutes is None else time.monotonic() + minutes * 60
    per_repeat = sum(problem.group in groups for problem in workload.build(0, records))
    chosen = {variant.id for variant in variants}
    plan = {
        "started": time.time(),
        "deadline": None if minutes is None else time.time() + minutes * 60,
        "total": per_repeat * rounds * samples * len(variants),
        "done_before": sum(record["variant"] in chosen for record in known),
        "variants": [{"id": variant.id, "title": variant.title} for variant in variants],
    }
    (out / PLAN).write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")

    for number, variant in schedule(variants, rounds):
        todo = [
            (repeat, problem)
            for repeat in range(number * samples, (number + 1) * samples)
            for problem in workload.build(repeat, records)
            if problem.group in groups and (variant.id, problem.id, repeat) not in done
        ]
        if not todo:
            continue
        if deadline is not None and time.monotonic() > deadline:
            say("time is up; run the same command again to continue")
            return log
        if check_gpu and not server.wait_for_gpu(study.gpu_index, study.gpu_max_used_mib):
            raise RunRefused("another program took the GPU")
        say(f"round {number + 1}/{rounds} {variant.id}: starting, {len(todo)} problems")
        try:
            with server.running(variant, study.port, out / f"server-{variant.id}.log", study.startup_timeout):
                server.chat(
                    study.port,
                    {"model": "speculation", "messages": [{"role": "user", "content": _WARM_UP}], "max_tokens": 512},
                )
                for repeat, problem in todo:
                    if deadline is not None and time.monotonic() > deadline:
                        break
                    record = measure(study.port, problem, repeat, effort)
                    record.update(variant=variant.id, digest=variant.digest, setup=setup)
                    with log.open("a", encoding="utf-8") as output:
                        output.write(json.dumps(record, ensure_ascii=False) + "\n")
                    say(f"  {problem.id} #{repeat}: {record.get('error') or format(record['seconds'], '.1f') + ' s'}")
        except server.ServerError as exc:
            # One broken variant must not cost the others their turn.
            say(f"{variant.id}: {exc} (see server-{variant.id}.log)")
    return log
