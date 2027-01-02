"""The work every variant does: synthetic prompts whose answers can be checked.

Everything is generated from the repeat number, so all variants get the same
prompts, no prompt repeats (which would be answered from the prompt cache), and
nothing private is ever sent.  Generated code is parsed, never executed.
"""

from __future__ import annotations

import ast
import json
import random
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

# Raise this when prompts or checks change: records of two versions do not mix.
VERSION = 1

# Title and description of each kind of problem.
GROUPS = {
    "edit": ("コードの書き換え", "関数の名前を変えて、ファイル全体を返します。"),
    "tool": ("ツールの呼び出し", "頼まれた操作に合うツールと引数を選びます。"),
    "code": ("新しいコードを書く", "指定された関数を持つ Python のファイルを書きます。"),
    "reason": ("計算して答える", "文章題や整数の問題を解きます。"),
    "prose": ("日本語の文章", "800字くらいの説明文を書きます。"),
    "long": ("長い文脈を読む", "約10万トークンの一覧から、1件の値を探します。"),
    "switch": ("元の会話に戻る", "別の会話を2つ挟んだあとで、最初の会話の続きに答えます。"),
}

_WORDS = ["amber", "basin", "cedar", "delta", "ember", "fjord", "grove", "harbor", "island", "jasper", "kernel", "lagoon", "meadow", "nickel", "orchard", "pebble", "quartz", "ridge", "saddle", "timber", "upland", "valley", "willow", "yarrow", "zephyr"]


@dataclass(frozen=True)
class Reply:
    text: str
    finish: str
    tool_calls: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class Problem:
    id: str
    group: str
    messages: tuple[dict[str, str], ...]
    check: Callable[[Reply], bool]
    max_tokens: int = 4096
    tools: tuple[dict[str, Any], ...] = ()
    # Conversations sent before the measured request, not timed.
    before: tuple[tuple[dict[str, str], ...], ...] = ()


def _user(text: str) -> tuple[dict[str, str], ...]:
    return ({"role": "user", "content": text},)


def _unfence(text: str) -> str:
    blocks = re.findall(r"```[^\n]*\n(.*?)```", text, flags=re.DOTALL)
    return (blocks[-1] if blocks else text).strip()


def _number_is(expected: int) -> Callable[[Reply], bool]:
    def check(reply: Reply) -> bool:
        found = re.findall(r"answer\s*[:：]\s*\**\s*(-?[\d,]+)", reply.text, flags=re.IGNORECASE)
        return bool(found) and found[-1].replace(",", "") == str(expected)

    return check


def _edit(rng: random.Random, index: int) -> Problem:
    names = rng.sample(_WORDS, 12)
    old, new = f"load_{names[0]}", f"read_{names[1]}_table"
    lines = ['"""Inventory helpers."""', "", f"def {old}(rows, limit=100):", "    return list(rows)[:limit]", ""]
    for name in names[2:]:
        lines += [
            "",
            f"def summarize_{name}(rows):",
            f"    items = {old}(rows, limit={rng.randint(10, 900)})",
            f"    total = sum(item['{name}'] for item in items)",
            f"    return {{'{name}': total, 'count': len(items)}}",
            "",
        ]
    source = "\n".join(lines).strip()
    expected = source.replace(old, new)
    prompt = (
        f"Rename the function `{old}` to `{new}` everywhere in this file. Change nothing else. "
        f"Return the complete file in one code block.\n\n```python\n{source}\n```"
    )
    return Problem(f"edit-{index}", "edit", _user(prompt), lambda reply: _unfence(reply.text) == expected)


def _tool(rng: random.Random, index: int) -> Problem:
    path = f"src/{rng.choice(_WORDS)}/{rng.choice(_WORDS)}.py"
    start = rng.randint(20, 400)
    choices: list[tuple[str, dict[str, Any]]] = [
        ("read_file", {"path": path, "start_line": start, "end_line": start + 40}),
        ("search_text", {"pattern": f"def {rng.choice(_WORDS)}_{rng.choice(_WORDS)}", "directory": "src"}),
    ]
    want = choices[index % 2]
    ask = [
        f"Show me lines {start} to {start + 40} of {path}.",
        f"Find where the exact text `{want[1].get('pattern')}` appears in the directory src.",
    ][index % 2]

    def tool(name: str, description: str, properties: dict[str, str]) -> dict[str, Any]:
        schema = {key: {"type": kind} for key, kind in properties.items()}
        parameters = {"type": "object", "properties": schema, "required": list(schema)}
        return {"type": "function", "function": {"name": name, "description": description, "parameters": parameters}}

    tools = (
        tool("read_file", "Read a range of lines.", {"path": "string", "start_line": "integer", "end_line": "integer"}),
        tool("search_text", "Search files for an exact text.", {"pattern": "string", "directory": "string"}),
        tool("run_tests", "Run the tests below a path.", {"path": "string"}),
    )

    def check(reply: Reply) -> bool:
        if len(reply.tool_calls) != 1 or reply.tool_calls[0][0] != want[0]:
            return False
        try:
            return json.loads(reply.tool_calls[0][1]) == want[1]
        except json.JSONDecodeError:
            return False

    return Problem(f"tool-{index}", "tool", _user(f"{ask} Use one tool call."), check, tools=tools)


def _code(rng: random.Random, index: int) -> Problem:
    noun = rng.choice(_WORDS)
    names = [
        [f"parse_{noun}_csv", f"group_{noun}_by_day", f"moving_average_{noun}"],
        [f"{noun}_lru_get", f"{noun}_lru_put", f"{noun}_lru_stats"],
    ][index % 2]
    topic = [
        "parse CSV text with the columns date and value, group the values by day, and compute a moving average",
        "implement a small least-recently-used cache kept in a dict that the caller passes in",
    ][index % 2]

    def check(reply: Reply) -> bool:
        try:
            tree = ast.parse(_unfence(reply.text))
        except (SyntaxError, ValueError):
            return False
        return set(names) <= {node.name for node in tree.body if isinstance(node, ast.FunctionDef)}

    prompt = (
        f"Write one Python module with the functions {', '.join(names)} to {topic}. Standard library only, "
        "type hints, a docstring for each function, no example usage. Return one code block."
    )
    return Problem(f"code-{index}", "code", _user(prompt), check)


def _reason(rng: random.Random, index: int) -> Problem:
    boxes, each, price, fee = rng.randint(12, 48), rng.randint(14, 60), rng.randint(6, 35), rng.randint(100, 900)
    broken = rng.choice([3, 5, 7, 9, 11])  # odd: an even divisor would make the first question's answer 0
    if index % 2:
        answer = (boxes * each - broken * boxes) * price - fee
        prompt = (
            f"A shop receives {boxes} boxes with {each} cups each. In every box {broken} cups are broken. The shop sells "
            f"all the others for {price} coins each and pays a single fee of {fee} coins. How many coins remain?"
        )
    else:
        answer = sum(n for n in range(1, boxes * 10) if n % broken == 0 and n % 2 == 1)
        prompt = f"What is the sum of all odd positive integers below {boxes * 10} that are divisible by {broken}?"
    return Problem(f"reason-{index}", "reason", _user(prompt + "\nEnd with a line `Answer: N`."), _number_is(answer))


def _prose(rng: random.Random, index: int) -> Problem:
    topic = ["図書館の貸し出し記録を紙から電子に移す手順", "小さな店が在庫の数え間違いを減らす方法"][index % 2]
    place = rng.choice(["港町", "山あいの町", "駅前", "島", "大学の近く"])

    def check(reply: Reply) -> bool:
        return reply.finish == "stop" and len(re.findall(r"[ぁ-んァ-ヶ一-龠]", reply.text)) >= 400

    prompt = f"{place}にある施設を例にして、「{topic}」を800字くらいの日本語の文章で説明してください。箇条書きは使わないでください。"
    return Problem(f"prose-{index}", "prose", _user(prompt), check)


def _document(rng: random.Random, records: int) -> tuple[str, str, int]:
    """Return a document, one key in its middle third, and that key's value."""

    lines, key, value = [], "", 0
    target = rng.randint(records // 3, 2 * records // 3)
    for number in range(records):
        name = f"{rng.choice(_WORDS)}-{rng.choice(_WORDS)}-{number:05d}"
        stock = rng.randint(1000, 99999)
        lines.append(f"Record {name}: stock {stock}, shelf {rng.choice(_WORDS)}, checked by {rng.choice(_WORDS)}.")
        if number == target:
            key, value = name, stock
    return "\n".join(lines), key, value


def _lookup(document: str, key: str) -> tuple[dict[str, str], ...]:
    return _user(f"{document}\n\nWhat is the stock of record {key}? End with a line `Answer: N`.")


def build(repeat: int, records: int = 4000) -> list[Problem]:
    """All problems of one repeat. A record of a document is about 25 tokens."""

    def rng(name: str) -> random.Random:
        return random.Random(f"speculation-v{VERSION}-{repeat}-{name}")

    problems = []
    for make in (_edit, _tool, _code, _reason, _prose):
        problems += [make(rng(f"{make.__name__}-{index}"), index) for index in range(2)]

    document, key, value = _document(rng("long"), records)
    problems.append(Problem("long-0", "long", _lookup(document, key), _number_is(value)))

    talks = []
    for name in ("switch-a", "switch-b", "switch-c"):
        text, talk_key, talk_value = _document(rng(name), records * 3 // 5)
        talks.append((_lookup(text, talk_key), talk_value))
    first, first_value = talks[0]
    back = (
        *first,
        {"role": "assistant", "content": f"Answer: {first_value}"},
        {"role": "user", "content": "Add 7 to that stock. End with a line `Answer: N`."},
    )
    before = tuple(messages for messages, _ in talks)
    problems.append(Problem("switch-0", "switch", back, _number_is(first_value + 7), before=before))
    return [_numbered(problem, repeat) for problem in problems]


def _numbered(problem: Problem, repeat: int) -> Problem:
    """Open each conversation with its own number: a shared opening would come from the prompt cache."""

    def mark(messages: tuple[dict[str, str], ...]) -> tuple[dict[str, str], ...]:
        first = {**messages[0], "content": f"[{repeat}:{problem.id}] {messages[0]['content']}"}
        return (first, *messages[1:])

    return replace(problem, messages=mark(problem.messages), before=tuple(mark(talk) for talk in problem.before))
