import json
import math
import struct

import pytest

from optimizer_platform.integrations.adapters import catalog
from optimizer_platform.integrations.adapters.basalt import (
    MODELS,
    NEMOCHONK_PATTERN,
    check,
)
from optimizer_platform.integrations.adapters.files import AdapterFileError, read

MUSE, MISTRAL, QWEN = "muse-glimmer-1.5-30b", "mistral-5-nano", "qwen4-35b-a3b"


def peft(folder, tensors, dtype="BF16", fill=b"\x80\x3f", **config):
    """tensors: name -> shape"""
    folder.mkdir(parents=True, exist_ok=True)
    header, body, width = {}, b"", {"F32": 4, "F16": 2, "BF16": 2}[dtype]
    for name, shape in tensors.items():
        size = math.prod(shape) * width
        header[name] = {"dtype": dtype, "shape": list(shape), "data_offsets": [len(body), len(body) + size]}
        body += (fill * size)[:size]
    raw = json.dumps(header).encode()
    (folder / "adapter_model.safetensors").write_bytes(struct.pack("<Q", len(raw)) + raw + body)
    settings = {"peft_type": "LORA", "r": 2, "lora_alpha": 4, "bias": "none"} | config
    (folder / "adapter_config.json").write_text(json.dumps(settings))
    return folder


def pair(module, inputs, out, rank=2, prefix="base_model.model."):
    return {f"{prefix}{module}.lora_A.weight": (rank, inputs), f"{prefix}{module}.lora_B.weight": (out, rank)}


def text(value):
    return struct.pack("<Q", len(value)) + value.encode()


def gguf(path, tensors, meta=None, arch="muse-glimmer", kind=1):
    entries = {"general.architecture": arch, "general.type": "adapter", "adapter.type": "lora"} if meta is None else meta
    head = b"GGUF" + struct.pack("<IQQ", 3, len(tensors), len(entries) + 1)
    for key, value in entries.items():
        head += text(key) + struct.pack("<I", 8) + text(value)
    head += text("adapter.lora.alpha") + struct.pack("<If", 6, 4.0)
    offset, body = 0, b""
    for name, shape in tensors.items():
        size = math.prod(shape) * 2
        head += text(name) + struct.pack("<I", len(shape)) + struct.pack(f"<{len(shape)}Q", *shape)
        head += struct.pack("<IQ", kind, offset)
        padded = -(-size // 32) * 32
        body += (b"\x00\x3c" * (size // 2)).ljust(padded, b"\0")
        offset += padded
    path.write_bytes(head.ljust(-(-len(head) // 32) * 32, b"\0") + body)
    return path


def problems(path, model, mode=None):
    return check(read(path), MODELS[model], mode).problems


def test_a_peft_adapter_that_fits(tmp_path):
    folder = peft(tmp_path / "a", pair("model.language_model.layers.3.self_attn.q_proj", 6656, 4096))
    report = check(read(folder), MODELS[MUSE])
    assert report.ok and report.ranks == (2,) and report.layers == (3,) and report.factor_scale == 2.0


def test_release_names_of_mistral_and_rank_stabilised_scale(tmp_path):
    # Layer 5 is attention with the experts behind it: the published adapters name both after layer 5.
    tensors = pair("layers.5.attention.wq", 3072, 4096) | pair("layers.5.shared_experts.w1", 3072, 4096)
    folder = peft(tmp_path / "a", tensors, use_rslora=True, alpha_pattern={"layers.5.attention.wq": 4}, rank_pattern={"x": 2})
    report = check(read(folder), MODELS[MISTRAL])
    assert report.ok and report.factor_scale == pytest.approx(4 / math.sqrt(2))
    assert NEMOCHONK_PATTERN[5:7] == "*E" and len(NEMOCHONK_PATTERN) == 72


def test_every_target_of_the_published_mistral_adapter_has_a_place():
    attention = [5, 12, 21, 30, 39, 48, 57, 64]
    experts = [i for i, kind in enumerate(NEMOCHONK_PATTERN[1:]) if kind == "E"]
    names = [f"layers.{i}.attention.{w}" for i in attention for w in ("wq", "wk", "wv", "wo")]
    names += [f"layers.{i}.shared_experts.{w}" for i in experts for w in ("w1", "w2")]
    assert len(names) == 88 and set(names) <= MODELS[MISTRAL].peft.keys()


@pytest.mark.parametrize(
    ("tensors", "config", "expected"),
    [
        (pair("output", 3072, 262144), {}, "not supported by this model"),
        (pair("layers.5.attention.wq", 3072, 4095), {}, "made for another model"),
        (pair("layers.5.attention.wq", 3072, 4096, rank=3), {}, "differs from r"),
        ({"layers.5.attention.wq.lora_A.weight": (2, 3072)}, {}, "one factor of two"),
        ({"layers.5.attention.wq.lora_magnitude_vector": (4096,)}, {}, "is not supported"),
        (pair("layers.5.attention.wq", 3072, 4096), {"use_dora": True}, "use_dora"),
        (pair("layers.5.attention.wq", 3072, 4096), {"modules_to_save": ["output"]}, "modules_to_save"),
        (pair("layers.5.attention.wq", 3072, 4096), {"bias": "all"}, "bias"),
        (pair("layers.5.attention.wq", 3072, 4096), {"init_lora_weights": "pissa"}, "init_lora_weights"),
        (pair("layers.5.attention.wq", 3072, 4096), {"alpha_pattern": {".*wq": 4}}, "alpha_pattern"),
        (pair("layers.5.attention.wq", 3072, 4096), {"peft_type": "LOHA"}, "peft_type"),
    ],
)
def test_what_basalt_refuses(tmp_path, tensors, config, expected):
    found = problems(peft(tmp_path / "a", tensors, **config), MISTRAL)
    assert any(expected in line for line in found), found


def test_rank_above_the_limit(tmp_path):
    folder = peft(tmp_path / "a", pair("layers.0.linear_attn.in_proj_b", 2048, 32, rank=257), r=257)
    assert any("at most 256" in line for line in problems(folder, QWEN))


def test_factors_for_every_expert_of_qwen(tmp_path):
    name = "layers.0.mlp.experts.down_proj"
    fits = peft(tmp_path / "a", {f"{name}.lora_A.weight": (256, 512), f"{name}.lora_B.weight": (2048, 256)}, r=1)
    assert problems(fits, QWEN) == []
    wrong = peft(tmp_path / "b", pair(name, 512, 2048), r=2)
    assert any("do not fit" in line for line in problems(wrong, QWEN))


def test_gguf_lora_and_its_architecture(tmp_path):
    shapes = {"blk.3.attn_q.weight.lora_a": (6656, 2), "blk.3.attn_q.weight.lora_b": (2, 4096)}
    good = gguf(tmp_path / "good.gguf", shapes)
    report = check(read(good), MODELS[MUSE])
    assert report.ok and report.factor_scale == 2.0
    assert any("another model" in line for line in problems(good, QWEN))
    assert "mode is for control vectors, this is a LoRA" in problems(good, MUSE, "add")


def test_control_vector_needs_a_mode_and_the_right_width(tmp_path):
    meta = {"general.architecture": "controlvector"}
    vector = gguf(tmp_path / "v.gguf", {"direction.4": (6656,)}, meta)
    assert problems(vector, MUSE, "add") == []
    assert any("needs the mode" in line for line in problems(vector, MUSE))
    assert any("another model" in line for line in problems(vector, QWEN, "add"))


def test_damaged_files_are_errors_not_crashes(tmp_path):
    folder = peft(tmp_path / "a", pair("layers.3.self_attn.q_proj", 6656, 4096))
    weights = folder / "adapter_model.safetensors"
    whole = weights.read_bytes()
    for raw in (b"", b"\xff" * 8, whole[:200], whole[:-2], struct.pack("<Q", 4) + b"[1] "):
        weights.write_bytes(raw)
        with pytest.raises(AdapterFileError):
            read(folder)
    good = gguf(tmp_path / "g.gguf", {"blk.3.attn_q.weight.lora_a": (6656, 2)}).read_bytes()
    for raw in (b"GGML", good[:60], good[:-64]):
        (tmp_path / "g.gguf").write_bytes(raw)
        with pytest.raises(AdapterFileError):
            read(tmp_path / "g.gguf")
    (folder / "adapter_config.json").unlink()
    with pytest.raises(AdapterFileError):
        read(folder)


@pytest.mark.parametrize(("dtype", "fill"), [("BF16", b"\xc0\x7f"), ("F16", b"\x00\x7c"), ("F32", b"\x00\x00\x80\xff")])
def test_nan_and_infinity_are_found(tmp_path, dtype, fill):
    folder = peft(tmp_path / "a", pair("layers.3.self_attn.q_proj", 6656, 4096), dtype, fill)
    result = catalog.inspect(folder, MUSE)
    assert not result["ok"] and "NaN or infinity" in result["problems"][0]


def test_inspect_reports_zeros_and_duplicates(tmp_path):
    tensors = pair("layers.3.self_attn.q_proj", 6656, 4096)
    zero = [catalog.inspect(peft(tmp_path / name, tensors, fill=b"\0"), MUSE) for name in ("a", "b")]
    assert zero[0]["ok"] and zero[0]["notes"] == ["2 tensors hold only zeros"]
    assert catalog.duplicates(zero) == [["a", "b"]]
    assert not catalog.inspect(tmp_path / "missing", MUSE)["ok"]
