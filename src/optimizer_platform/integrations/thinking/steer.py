"""Weaken "let me check again" inside the model: find its direction, then project part of it out.

    python -m optimizer_platform.integrations.thinking.steer --model NAME --revision SHA --records DIR --mode l00 \\
        --out reflection.gguf

    ... steer --gguf MODEL.gguf --residuals scripts/thinking/residuals ... reads a quantized model on
    the CPU instead of `--model`, so the full weights are not needed.

`--records` is a finished comparison; its thinking is read, not generated again. The file is a
llama.cpp control vector, which Basalt also reads (`"mode": "project"`), so one direction serves the
Transformers test (`latent --steer`) and the real server.

After Reflection Steering (arXiv 2608.25542): the mean difference between reflective and other
steps, kept to the main components of the activations, without the part all thinking shares. At
inference h' = h - s (h.d) d. Its calibration by generated answers is not repeated here: layers are
chosen by how well they separate held-out problems.
"""

from __future__ import annotations

import argparse
import json
import re
import struct
import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import torch

REFLECTIVE = re.compile(
    r"\b(wait|hmm|alternatively|double[- ]check|re-?check|verify|let me check|let's check"
    r"|actually|on second thought)\b|待って|確認|検算|念のため",
    re.IGNORECASE,
)
MIN_STEPS = 20


def steps(thinking: str) -> list[tuple[int, int, bool]]:
    """(start, end, reflective) of every paragraph of the thinking."""
    found = []
    for m in re.finditer(r"\S.*?(?=\n\s*\n|\Z)", thinking, re.DOTALL):
        found.append((m.start(), m.end(), REFLECTIVE.search(m[0]) is not None))
    return found


def decoder_layers(model: Any) -> Any:
    for path in ("model.layers", "model.language_model.layers"):
        part = model
        for name in path.split("."):
            part = getattr(part, name, None)
        if part is not None:
            return part
    raise ValueError("this model has no known list of layers")


def _hidden(output: Any) -> torch.Tensor:
    return output[0] if isinstance(output, tuple) else output


@torch.inference_mode()
def step_means(
    model: Any, ids: list[int], spans: list[tuple[int, int]], width: int
) -> torch.Tensor:
    """[layer, span, width]: the mean residual of each token span after each layer. A model with
    several residual streams (Qwen4 has four) gives the mean over them."""
    kept: dict[int, torch.Tensor] = {}

    def keep(index: int) -> Any:
        def hook(_module: Any, _args: Any, output: Any) -> None:
            h = _hidden(output)[0].float()
            h = h.unflatten(-1, (-1, width)).mean(1)
            kept[index] = torch.stack([h[a:b].mean(0) for a, b in spans]).cpu()

        return hook

    layers = decoder_layers(model)
    hooks = [layer.register_forward_hook(keep(i)) for i, layer in enumerate(layers)]
    try:
        device = model.get_input_embeddings().weight.device
        model(
            input_ids=torch.tensor([ids], device=device),
            use_cache=False,
            logits_to_keep=1,
        )
    finally:
        for hook in hooks:
            hook.remove()
    return torch.stack([kept[i] for i in range(len(layers))])


def gguf_means(
    tool: Path,
    gguf: Path,
    texts: list[list[tuple[int, int]]],
    raw: list[str],
    threads: int,
    most: int,
) -> list[torch.Tensor]:
    """`step_means` of every text by the llama.cpp tool (scripts/thinking/residuals.cpp), from the
    character spans of its steps. A step beyond `most` tokens is NaN; so is the last layer."""
    with tempfile.TemporaryDirectory() as folder:
        source, target = Path(folder, "texts"), Path(folder, "means")
        with source.open("wb") as f:
            for text, spans in zip(raw, texts, strict=True):
                f.write(f"{len(text.encode())} {len(spans)}\n".encode())
                for span in spans:
                    a, b = (len(text[:at].encode()) for at in span)
                    f.write(f"{a} {b}\n".encode())
                f.write(text.encode())
        subprocess.run([tool, gguf, source, target, str(threads), str(most)], check=True)
        data = target.read_bytes()
    layers, width = struct.unpack_from("<ii", data)
    size, at, found = layers * width, 8, []
    for spans in texts:
        means = torch.full((layers + 1, len(spans), width), torch.nan)
        for i in range(len(spans)):
            if struct.unpack_from("<i", data, at)[0]:
                row = torch.frombuffer(
                    bytearray(data[at + 4 : at + 4 + 4 * size]), dtype=torch.float32
                )
                means[:-1, i] = row.view(layers, width)
            at += 4 + 4 * size
        found.append(means)
    if at != len(data):
        raise ValueError(f"{tool}: unexpected size of the result")
    return found


def direction(means: torch.Tensor, reflective: torch.Tensor, components: int) -> torch.Tensor:
    """The unit direction of reflection at one layer, from [step, width] means."""
    d = means[reflective].mean(0) - means[~reflective].mean(0)
    centered = means - means.mean(0)
    _, _, basis = torch.linalg.svd(centered, full_matrices=False)
    basis = basis[: min(components, len(basis))]
    d = basis.T @ (basis @ d)
    shared = means.mean(0)
    shared = shared / shared.norm()
    d = d - (d @ shared) * shared
    return d / d.norm()


def separation(means: torch.Tensor, reflective: torch.Tensor, d: torch.Tensor) -> float:
    """Distance of the two groups along `d`, in units of their spread."""
    along = means @ d
    a, b = along[reflective], along[~reflective]
    spread = ((a.var() + b.var()) / 2).sqrt()
    return float((a.mean() - b.mean()) / spread.clamp_min(1e-6))


def fit(
    means: torch.Tensor,
    reflective: torch.Tensor,
    group: torch.Tensor,
    keep: int,
    components: int,
) -> tuple[dict[int, torch.Tensor], list[float]]:
    """Directions of the `keep` layers that separate held-out problems best, and every layer's
    score. Odd problems choose the layers, all problems give the final directions."""
    held = group % 2 == 1
    for part in (held, ~held):
        if min(int(reflective[part].sum()), int((~reflective[part]).sum())) < MIN_STEPS:
            raise ValueError(f"each half needs {MIN_STEPS} reflective and {MIN_STEPS} other steps")
    scores = []
    for layer in means[:-1]:
        d = direction(layer[~held], reflective[~held], components)
        scores.append(separation(layer[held], reflective[held], d))
    # Layer 0 takes no llama.cpp control vector, and the last one only feeds the output head.
    order = sorted(range(1, len(means) - 1), key=lambda i: -scores[i])
    return {i: direction(means[i], reflective, components) for i in sorted(order[:keep])}, scores


def write_gguf(path: Path, directions: dict[int, torch.Tensor], strength: float, hint: str) -> None:
    """A llama.cpp control vector. A direction's length is its strength in Basalt's `project`."""

    def text(value: str) -> bytes:
        raw = value.encode()
        return struct.pack("<Q", len(raw)) + raw

    pairs = {
        "general.architecture": "controlvector",
        "controlvector.model_hint": hint,
        "controlvector.mode_hint": "project",
    }
    head = b"GGUF" + struct.pack("<IQQ", 3, len(directions), len(pairs) + 1)
    for key, value in pairs.items():
        head += text(key) + struct.pack("<I", 8) + text(value)
    head += text("controlvector.layer_count") + struct.pack("<Ii", 5, max(directions) + 1)
    body = b""
    for layer, d in directions.items():
        head += text(f"direction.{layer}") + struct.pack("<IQIQ", 1, len(d), 0, len(body))
        data = struct.pack(f"<{len(d)}f", *(d.double() * strength).tolist())
        body += data + b"\0" * (-len(data) % 32)
    path.write_bytes(head + b"\0" * (-len(head) % 32) + body)


def read_gguf(path: Path) -> dict[int, torch.Tensor]:
    """Reads back only what `write_gguf` writes."""
    raw, at = path.read_bytes(), 24

    def take(form: str) -> Any:
        nonlocal at
        value = struct.unpack_from(form, raw, at)
        at += struct.calcsize(form)
        return value[0] if len(value) == 1 else value

    def text() -> str:
        nonlocal at
        size = take("<Q")
        at += size
        return raw[at - size : at].decode()

    magic, version, count, pairs = struct.unpack_from("<4sIQQ", raw)
    if (magic, version) != (b"GGUF", 3):
        raise ValueError(f"{path}: not a GGUF 3 file")
    for _ in range(pairs):
        text()
        kind = take("<I")
        if kind not in (5, 8):
            raise ValueError(f"{path}: not written by this tool")
        text() if kind == 8 else take("<i")
    tensors = [(text(), take("<IQIQ")) for _ in range(count)]
    start = at + -at % 32
    found = {}
    for name, (dims, size, kind, offset) in tensors:
        if dims != 1 or kind != 0 or not name.startswith("direction."):
            raise ValueError(f"{path}: {name} is not a direction")
        values = struct.unpack_from(f"<{size}f", raw, start + offset)
        found[int(name.removeprefix("direction."))] = torch.tensor(values)
    return found


class Steer:
    """Projects the directions out of the chosen rows of a batch."""

    def __init__(self, directions: dict[int, torch.Tensor]) -> None:
        self.directions = directions
        self.rows: list[bool] = []  # which rows are steered in the next step

    @contextmanager
    def on(self, model: Any) -> Iterator[None]:
        layers = decoder_layers(model)
        width = model.get_input_embeddings().weight.shape[1]
        for layer, d in self.directions.items():
            if layer >= len(layers) or len(d) != width:
                raise ValueError(f"direction.{layer} was made for another model")
        hooks = [layers[i].register_forward_hook(self._hook(d)) for i, d in self.directions.items()]
        try:
            yield
        finally:
            for hook in hooks:
                hook.remove()

    def _hook(self, scaled: torch.Tensor) -> Any:
        strength = scaled.norm()
        unit = scaled / strength

        def hook(_module: Any, _args: Any, output: Any) -> Any:
            if not any(self.rows):
                return None
            h = _hidden(output)
            d = unit.to(h.device, h.dtype)
            streams = h.unflatten(-1, (-1, len(d)))
            part = (streams @ d).unsqueeze(-1) * d * float(strength)
            mask = torch.tensor(self.rows, device=h.device).view(-1, *[1] * (streams.dim() - 1))
            changed = (streams - part * mask).flatten(-2)
            return (changed, *output[1:]) if isinstance(output, tuple) else changed

        return hook


def _spans(offsets: list[tuple[int, int]], start: int, end: int) -> tuple[int, int]:
    inside = [i for i, (a, b) in enumerate(offsets) if b > start and a < end]
    return (inside[0], inside[-1] + 1) if inside else (0, 0)


def _collect(
    args: argparse.Namespace, records: list[dict[str, Any]]
) -> tuple[list[torch.Tensor], list[bool], list[int]]:
    """The means, the label and the problem number of every step."""
    problems = sorted({r["problem"] for r in records})
    found = [steps(r["thinking"]) for r in records]
    parts, labels, groups = [], [], []
    if args.gguf:
        spans = [[(a, b) for a, b, _ in one] for one in found]
        raw = [r["thinking"] for r in records]
        parts = gguf_means(args.residuals, args.gguf, spans, raw, args.threads, args.max_tokens)
        for n, (record, one) in enumerate(zip(records, found, strict=True)):
            read = ~parts[n][0].isnan().any(-1)
            parts[n] = parts[n][:, read]
            labels += [mark for (*_, mark), ok in zip(one, read.tolist(), strict=True) if ok]
            groups += [problems.index(record["problem"])] * int(read.sum())
        return parts, labels, groups

    from transformers import AutoModelForCausalLM, AutoTokenizer

    tokenizer: Any = AutoTokenizer.from_pretrained(args.model, revision=args.revision)
    model: Any = AutoModelForCausalLM.from_pretrained(
        args.model,
        revision=args.revision,
        dtype=torch.bfloat16,
        **({"device_map": "auto", "offload_folder": args.offload} if args.offload else {}),
    )
    model = (model if args.offload else model.to("cuda")).eval()
    width = model.get_input_embeddings().weight.shape[1]
    for n, (record, one) in enumerate(zip(records, found, strict=True)):
        batch = tokenizer(
            record["thinking"],
            return_offsets_mapping=True,
            add_special_tokens=False,
            truncation=True,
            max_length=args.max_tokens,
        )
        ranges, marks = [], []
        for start, end, reflective in one:
            a, b = _spans(batch["offset_mapping"], start, end)
            if b > a:
                ranges.append((a, b))
                marks.append(reflective)
        if ranges:
            parts.append(step_means(model, batch["input_ids"], ranges, width))
            labels += marks
            groups += [problems.index(record["problem"])] * len(marks)
        print(f"[{n + 1}/{len(records)}] {record['problem']}", flush=True)
    return parts, labels, groups


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="steer", description=__doc__)
    parser.add_argument("--model", required=True, help="also the name written into the file")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--revision", help="the commit of the weights, read with Transformers")
    source.add_argument("--gguf", type=Path, help="a quantized file, read with --residuals")
    parser.add_argument("--residuals", type=Path, help="built by scripts/thinking/residuals.sh")
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--records", type=Path, required=True)
    parser.add_argument("--mode", default="l00", help="whose thinking is read")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--layers", type=int, default=8)
    parser.add_argument("--components", type=int, default=32)
    parser.add_argument("--strength", type=float, default=0.3)
    parser.add_argument("--texts", type=int, default=60)
    parser.add_argument("--max-tokens", type=int, default=4096)
    parser.add_argument(
        "--offload",
        type=Path,
        help="folder for weights that fit neither GPU nor RAM; needs accelerate",
    )
    args = parser.parse_args(argv)

    if args.gguf and not args.residuals:
        parser.error("--gguf needs --residuals")

    lines = (args.records / "attempts.jsonl").read_text(encoding="utf-8").splitlines()
    records = [r for r in map(json.loads, lines) if r["mode"] == args.mode and r["thinking"]]
    records = sorted(records, key=lambda r: -len(r["thinking"]))[: args.texts]
    parts, labels, groups = _collect(args, records)
    directions, scores = fit(
        torch.cat(parts, dim=1),
        torch.tensor(labels),
        torch.tensor(groups),
        args.layers,
        args.components,
    )
    write_gguf(args.out, directions, args.strength, args.model)
    print("層ごとの分かれ方:", " ".join(f"{i}:{s:.2f}" for i, s in enumerate(scores)))
    print(f"選んだ層: {sorted(directions)}  内省 {sum(labels)} / 全{len(labels)}ステップ")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
