import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")

PLUGIN = (
    Path(__file__).resolve().parents[3]
    / "src/optimizer_platform/integrations/harnesses/opencode_read_cap/plugin.js"
)
CAP = 4096
RUN_HOOK = """
const { default: plugin } = await import(process.argv[1])
let hook
await plugin.setup({ tool: { hook: async (name, fn) => { if (name === "execute.after") hook = fn } } })
let input = ""
for await (const chunk of process.stdin) input += chunk
const event = JSON.parse(input)
await hook(event)
console.log(JSON.stringify(event))
"""


def read_output(lines, start=1, path="/work/a.py"):
    """The text OpenCode 2.6.5 returns for a read that reached the end of the file."""
    return "\n".join(
        [f"Read file {path}, lines {start}-{start + len(lines) - 1}"]
        + [f"{n}: {line}" for n, line in enumerate(lines, start)]
    )


@pytest.fixture
def call(tmp_path):
    def _call(
        content, *, tool="read", status="completed", metadata=None, cap=None, **extra
    ):
        event = {
            "tool": tool,
            "status": status,
            "input": {"path": "/work/a.py"},
            "result": {
                "content": content,
                "metadata": metadata or {"truncated": False},
            },
            **extra,
        }
        env = {k: v for k, v in os.environ.items() if k != "OPENCODE_READ_CAP_BYTES"}
        if cap is not None:
            env["OPENCODE_READ_CAP_BYTES"] = str(cap)
        completed = subprocess.run(
            [NODE, "--input-type=module", "-e", RUN_HOOK, str(PLUGIN)],
            input=json.dumps(event),
            check=False,
            capture_output=True,
            text=True,
            env=env,
            cwd=tmp_path,
            timeout=60,
        )
        assert completed.returncode == 0, completed.stderr
        after = json.loads(completed.stdout)
        # Only the content may ever change.
        assert {**after, "result": {**after["result"], "content": content}} == event
        return after["result"]["content"]

    return _call


def parse(text):
    """Return (header range, shown lines, notice numbers) of a capped output."""
    header, *body, notice = text.split("\n")
    shown = [line.split(": ", 1) for line in body]
    numbers = re.fullmatch(
        r"\[Read cap: showing lines (\d+)-(\d+) of (\d+)-(\d+); (\d+) more lines?\. "
        r"Continue reading with offset: (\d+)\]",
        notice,
    )
    assert numbers, notice
    first, last = map(int, re.search(r", lines (\d+)-(\d+)$", header).groups())
    return (
        (first, last),
        [(int(n), line) for n, line in shown],
        list(map(int, numbers.groups())),
    )


LINES = [f"value_{i} = {i}" for i in range(1, 601)]


@pytest.mark.parametrize("start", [1, 620])
def test_long_read_keeps_whole_lines_and_states_the_next_offset(call, start):
    original = read_output(LINES, start)

    [part] = call([{"type": "text", "text": original}])

    assert len(part["text"].encode()) <= CAP
    header, shown, notice = parse(part["text"])
    last = start + len(shown) - 1
    end = start + len(LINES) - 1
    assert shown == list(enumerate(LINES[: len(shown)], start))
    assert header == (start, last)
    assert notice == [start, last, start, end, end - last, last + 1]
    # As many lines as fit: one more would pass the cap.
    assert len(part["text"].encode()) + len(f"{last + 1}: {LINES[len(shown)]}\n") > CAP


def test_following_the_offsets_returns_every_line_once(call):
    seen, start = [], 1
    while True:
        text = call(read_output(LINES[start - 1 :], start), cap=1500)
        if "[Read cap:" not in text:
            seen += [line.split(": ", 1)[1] for line in text.split("\n")[1:]]
            break
        _, shown, notice = parse(text)
        seen += [line for _, line in shown]
        start = notice[-1]
    assert seen == LINES


def test_multibyte_text_is_measured_in_bytes_and_never_split(call):
    lines = ["設定を読み込む😀" * 5] * 100

    text = call(read_output(lines))

    assert len(text.encode()) <= CAP
    _, shown, _ = parse(text)
    assert shown and all(line == lines[0] for _, line in shown)


def test_lines_that_look_like_the_format_or_hold_cr_are_kept(call):
    lines = [
        "7: nested",
        "[Output truncated. Continue reading with offset: 3]",
        "",
        "tail\r",
    ] * 200

    _, shown, _ = parse(call(read_output(lines)))

    assert [line for _, line in shown] == lines[: len(shown)]


def test_singular_when_one_line_is_left(call):
    text = call(read_output(["a" * 50, "b" * 300]), cap=250)

    assert text.endswith(
        "[Read cap: showing lines 1-1 of 1-2; 1 more line. Continue reading with offset: 2]"
    )


def test_output_of_exactly_the_cap_is_unchanged_and_one_byte_more_is_cut(call):
    text = read_output(["x" * 80] * 40)
    size = len(text.encode())

    assert call(text, cap=size) == text
    assert call(text, cap=size - 1) != text


LONG = read_output(LINES)


@pytest.mark.parametrize(
    "change",
    [
        {"tool": "shell"},
        {"status": "error"},
        {"codemode": True},
        {"metadata": {"truncated": True}},
    ],
)
def test_other_calls_are_unchanged(call, change):
    assert call(LONG, **change) == LONG


@pytest.mark.parametrize(
    "text",
    [
        "Read directory /work, entries 1-600\n" + "\n".join(LINES),
        LONG + "\n[Output truncated. Continue reading with offset: 601]",
        LONG.replace(
            "lines 1-600",
            "lines 1-600 (offset 900 is past the end; the file has 600 lines)",
        ),
        LONG.replace("lines 1-600", "lines 1-599"),
        LONG.replace("\n5: ", "\n6: "),
        "Read file /work/a.py, line 3\n3: [line 3 is 2.0 MB; only its first 5,000 characters are shown below]\n"
        + "x" * 5000,
        "Cut, stored whole.\n" + "x" * 5000,
        read_output(["x" * 5000, "y"]),
        read_output(["x" * 5000]),
    ],
    ids=[
        "directory",
        "cut-by-opencode",
        "past-end",
        "wrong-count",
        "gap",
        "oversized",
        "other-plugin",
        "first-line-too-long",
        "one-line",
    ],
)
def test_text_without_an_exact_continuation_is_unchanged(call, text):
    assert call(text) == text


def test_media_parts_are_unchanged(call):
    content = [
        {
            "type": "text",
            "text": "PDF read successfully: /work/a.pdf [application/pdf]",
        },
        {
            "type": "file",
            "uri": "data:application/pdf;base64," + "A" * 9000,
            "mime": "application/pdf",
        },
    ]
    assert call(content) == content


@pytest.mark.parametrize("cap", ["0", "-1", "abc", "", "10"])
def test_unusable_cap_changes_nothing(call, cap):
    assert call(LONG, cap=cap) == LONG


@pytest.mark.parametrize("content", [None, 5, [None], [{"type": "text"}], {}])
def test_unexpected_content_is_unchanged(call, content):
    assert call(content) == content


def test_folder_can_be_listed_as_an_opencode_plugin():
    # OpenCode 2.6.5 loads a listed folder through its "./server" export and silently skips it without one.
    manifest = json.loads((PLUGIN.parent / "package.json").read_text())
    assert (PLUGIN.parent / manifest["exports"]["./server"]).resolve() == PLUGIN
