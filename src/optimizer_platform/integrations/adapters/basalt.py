"""What Basalt 0.12.0 accepts as an adapter, checked from the file headers alone.

The rules follow src/adapter/read_peft.cpp, src/adapter/read_gguf.cpp and the places.cpp of each model at commit
09a63c28966a905ba28752d74fd99a7ce970c961. A pass here means that the names, ranks and widths fit. It does not replace
Basalt's own tools/adapter_check.py on the real model, and it says nothing about quality.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any

from .files import AdapterFile, Tensor

MAX_RANK = 256
_PREFIXES = ("base_model.", "model.", "language_model.", "text_model.", "llm.")
_REFUSED_KEYS = (
    "fan_in_fan_out",
    "lora_bias",
    "modules_to_save",
    "layer_replication",
    "alora_invocation_tokens",
    "trainable_token_indices",
    "arrow_config",
    "kasa_config",
    "loftq_config",
    "corda_config",
)


@dataclass(frozen=True)
class Place:
    """One projection an adapter may change; `out` counts the rows of the tensor in the file."""

    inputs: int
    out: int
    layer: int
    experts: int = 1
    embedding: bool = False


@dataclass(frozen=True)
class Model:
    id: str
    archs: tuple[str, ...]
    peft: dict[str, Place]
    gguf: dict[str, Place]
    residual_layers: frozenset[int]
    width: int


@dataclass
class Report:
    model: str
    kind: str
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    modules: int = 0
    ranks: tuple[int, ...] = ()
    layers: tuple[int, ...] = ()
    factor_scale: float | None = None  # what scale = 1 multiplies the factors with

    @property
    def ok(self) -> bool:
        return not self.problems


def muse_glimmer_30b() -> Model:
    """Sizes from config.json of meta-models/Muse-Glimmer-1.5-30B."""

    width, query, key, hidden, vocabulary = 6656, 32 * 128, 2 * 128, 19968, 202048
    peft, gguf = {}, {}
    for layer in range(52):
        for gguf_name, name, inputs, out in (
            ("attn_q", "self_attn.q_proj", width, query),
            ("attn_gate", "self_attn.gate_proj", width, query),
            ("attn_k", "self_attn.k_proj", width, key),
            ("attn_v", "self_attn.v_proj", width, key),
            ("attn_output", "self_attn.o_proj", query, width),
            ("ffn_gate", "mlp.gate_proj", width, hidden),
            ("ffn_up", "mlp.up_proj", width, hidden),
            ("ffn_down", "mlp.down_proj", hidden, width),
        ):
            place = Place(inputs, out, layer)
            peft[f"layers.{layer}.{name}"] = place
            gguf[f"blk.{layer}.{gguf_name}.weight"] = place
    peft["embed_tokens"] = gguf["token_embd.weight"] = Place(vocabulary, width, -1, embedding=True)
    return Model("muse-glimmer-1.5-30b", ("muse-glimmer", "museglimmer"), peft, gguf, frozenset(range(52)), width)


NEMOCHONK_PATTERN = "M-M-M*EMEMEM*EMEMEMEM*EMEMEMEM*EMEMEMEM*EMEMEMEM*EMEMEMEM*EMEMEM*EMEM-M-"


def mistral_5_nano() -> Model:
    """Sizes from params.json of mistralai/NemoChonk-Nano-95B-A7B-Preview, the release name of Mistral 5 Nano."""

    width, query, key, hidden, expert, latent = 3072, 16 * 256, 256, 12288, 4096, 768
    heads, steps = 24, 3
    peft: dict[str, Place] = {}
    gguf: dict[str, Place] = {}
    mixer = -1
    residual = set()

    def put(tensor: str, modules: tuple[str, ...], inputs: int, out: int) -> None:
        place = Place(inputs, out, mixer)
        gguf[f"blk.{mixer}.{tensor}.weight"] = place
        for module in modules:
            peft[module] = place

    for index, kind in enumerate(NEMOCHONK_PATTERN):
        if kind == "E":  # the experts belong to the mixer before them
            continue
        release = f"layers.{index}."
        if kind == "-":
            port = f"layers.{mixer}."
            put("ffn_up", (release + "ffn.ffn.w1", port + "ffn.w1", port + "mlp.up_proj"), width, hidden)
            put("ffn_down", (release + "ffn.ffn.w2", port + "ffn.w2", port + "mlp.down_proj"), hidden, width)
            continue
        mixer += 1
        residual.add(mixer)
        port = f"layers.{mixer}."
        delta = kind == "M"
        for tensor, short, projection, inputs, out in (
            ("attn_q", "wq", "q_proj", width, heads * 128 if delta else query),
            ("attn_k", "wk", "k_proj", width, heads * steps * 128 if delta else key),
            ("attn_v", "wv", "v_proj", width, heads * steps * 64 if delta else key),
            ("attn_output", "wo", "o_proj", heads * 64 if delta else query, width),
        ):
            names = (release + "attention." + short, port + "mixer." + projection, port + "self_attn." + projection)
            put(tensor, names, inputs, out)
        if delta:
            names = (release + "attention.wo_gate", port + "mixer.o_gate_proj", port + "self_attn.in_proj_z")
            put("attn_gate", names, width, heads * 64)
            peft[port + "self_attn.out_proj"] = Place(heads * 64, width, mixer)
            fused = heads * 128 + heads * steps * 128 + heads * steps * 64
            peft[port + "self_attn.in_proj_qkv"] = Place(width, fused, mixer)
        if NEMOCHONK_PATTERN[index + 1 : index + 2] == "E":
            for tensor, own, shared, other, inputs, out in (
                ("ffn_up_shexp", "shared_experts.w1", "ffn.shared_w1", "mlp.shared_experts.up_proj", width, expert),
                ("ffn_down_shexp", "shared_experts.w2", "ffn.shared_w2", "mlp.shared_experts.down_proj", expert, width),
                (
                    "ffn_latent_down",
                    "routed_expert_down_proj",
                    "ffn.routed_expert_down_proj",
                    "mlp.fc1_latent_proj",
                    width,
                    latent,
                ),
                ("ffn_latent_up", "routed_expert_up_proj", "ffn.routed_expert_up_proj", "mlp.fc2_latent_proj", latent, width),
            ):
                put(tensor, (release + own, port + shared, port + other), inputs, out)
    # Factors on an output instead of on a weight, as Basalt's edit_to_gguf.py writes them.
    for name, place in list(gguf.items()):
        stem = name.removesuffix(".weight")
        if stem.endswith(("attn_output", "ffn_down", "ffn_down_shexp", "ffn_latent_up")):
            gguf[stem + ".output"] = Place(width, width, place.layer)
    return Model("mistral-5-nano", ("nemochonk", "mistral5"), peft, gguf, frozenset(residual), width)


def qwen4_35b() -> Model:
    """Sizes from config.json of Qwen/Qwen4-35B-A3B; Swift-Qwen4 keeps them."""

    width, attention, key, hidden, vocabulary = 2048, 16 * 256, 2 * 256, 512, 248320
    values, conv = 32 * 128, 2 * 16 * 128 + 32 * 128
    peft, gguf = {}, {}
    for layer in range(40):
        low, high = f"layers.{layer}.", f"blk.{layer}."
        if layer % 4 == 3:
            rows = [
                ("attn_q", "self_attn.q_proj", width, 2 * attention),
                ("attn_k", "self_attn.k_proj", width, key),
                ("attn_v", "self_attn.v_proj", width, key),
                ("attn_output", "self_attn.o_proj", attention, width),
            ]
        else:
            rows = [
                ("attn_qkv", "linear_attn.in_proj_qkv", width, conv),
                ("attn_gate", "linear_attn.in_proj_z", width, values),
                ("ssm_beta", "linear_attn.in_proj_b", width, 32),
                ("ssm_alpha", "linear_attn.in_proj_a", width, 32),
                ("ssm_out", "linear_attn.out_proj", values, width),
            ]
            gguf[high + "attn_qkv_gate.weight"] = Place(width, conv + values, layer)
            gguf[high + "ssm_beta_alpha.weight"] = Place(width, 64, layer)
        rows += [
            ("ffn_gate_shexp", "mlp.shared_expert.gate_proj", width, hidden),
            ("ffn_up_shexp", "mlp.shared_expert.up_proj", width, hidden),
            ("ffn_down_shexp", "mlp.shared_expert.down_proj", hidden, width),
        ]
        for gguf_name, name, inputs, out in rows:
            peft[low + name] = gguf[f"{high}{gguf_name}.weight"] = Place(inputs, out, layer)
        experts = Place(hidden, width, layer, experts=256)
        peft[low + "mlp.experts.down_proj"] = gguf[high + "ffn_down_exps.weight"] = experts
    peft["lm_head"] = peft["unembed_tokens"] = gguf["output.weight"] = Place(width, vocabulary, -1)
    peft["embed_tokens"] = gguf["token_embd.weight"] = Place(vocabulary, width, -1, embedding=True)
    return Model("qwen4-35b-a3b", ("qwen4exp",), peft, gguf, frozenset(range(40)), width)


MODELS = {model.id: model for model in (qwen4_35b(), muse_glimmer_30b(), mistral_5_nano())}


def check(adapter: AdapterFile, model: Model, mode: str | None = None) -> Report:
    """Every reason why Basalt would refuse the file for this model; an empty list means none was found."""

    report = Report(model.id, adapter.kind)
    if adapter.kind == "peft":
        _check_peft(adapter, model, report)
    elif adapter.metadata.get("general.architecture") == "controlvector":
        _check_vector(adapter, model, mode, report)
    else:
        _check_gguf(adapter, model, report)
    if mode and adapter.metadata.get("general.architecture") != "controlvector":
        report.problems.append("mode is for control vectors, this is a LoRA")
    return report


def _unset(value: Any) -> bool:
    return value is None or value is False or value == [] or value == {}


def _ends_at_dot(path: str, tail: str) -> bool:
    return path == tail or path.endswith("." + tail)


def _below_text(path: str) -> str:
    while prefix := next((p for p in _PREFIXES if path.startswith(p)), ""):
        path = path[len(prefix) :]
    return path


def _positive(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def _config_problems(config: dict[str, Any]) -> list[str]:
    problems = []
    if config.get("peft_type") != "LORA":
        problems.append("peft_type is not LORA")
    if not _unset(config.get("bias")) and config.get("bias") != "none":
        problems.append("a trained bias is not supported")
    start = config.get("init_lora_weights")
    if isinstance(start, str) and start not in ("gaussian", "orthogonal", "eva"):
        problems.append(f"init_lora_weights {start} is not supported")
    for key, value in config.items():
        if key.startswith("use_") and key != "use_rslora" and not _unset(value):
            problems.append(f"{key} is not supported")
    problems += [f"{key} is not supported" for key in _REFUSED_KEYS if not _unset(config.get(key))]
    problems += [f"no usable {key}" for key in ("r", "lora_alpha") if not _positive(config.get(key))]
    for raw, value in _pattern(config).items():
        if not re.fullmatch(r"\^?(?:[A-Za-z0-9_.]|\\\.)+\$?", raw) or not _positive(value):
            problems.append(f"alpha_pattern {raw} is not a plain module path with a number")
    return problems


def _pattern(config: dict[str, Any]) -> dict[str, Any]:
    value = config.get("alpha_pattern")
    return value if isinstance(value, dict) else {}


def _parameter(config: dict[str, Any], module: str) -> str:
    """The parameter a module's factors are for: PEFT names a wrapped parameter after the module that holds it."""

    leaves = set()
    for entry in config.get("target_parameters") or []:
        parent, dot, leaf = str(entry).rpartition(".")
        parent = _below_text(parent)
        if dot and parent and _ends_at_dot(module, parent):
            leaves.add(leaf)
    return f"{module}.{leaves.pop()}" if len(leaves) == 1 else module


def _check_peft(adapter: AdapterFile, model: Model, report: Report) -> None:
    config = adapter.config
    report.problems += _config_problems(config)
    if report.problems:
        return
    alphas = [(re.sub(r"\\\.", ".", key).strip("^$"), value) for key, value in _pattern(config).items()]
    pairs: dict[str, dict[str, Tensor]] = {}
    one_hot: dict[str, bool] = {}
    for tensor in adapter.tensors:
        name = tensor.name.removesuffix(".weight").removesuffix(".default")
        path, _, leaf = name.rpartition(".")
        match = re.fullmatch(r"lora_(embedding_)?([AB])", leaf)
        if not match:
            report.problems.append(f"{tensor.name} is not supported")
            continue
        sides = pairs.setdefault(path, {})
        if match[2] in sides or one_hot.get(path, bool(match[1])) != bool(match[1]):
            report.problems.append(f"{tensor.name}: twice")
        sides[match[2]] = tensor
        one_hot[path] = bool(match[1])
    ranks, layers, scales = set(), set(), set()
    for path, sides in sorted(pairs.items()):
        if len(sides) != 2:
            report.problems.append(f"{path}: one factor of two")
            continue
        name = _parameter(config, _below_text(path))
        place = model.peft.get(name)
        if place is None or place.embedding != one_hot[path]:
            report.problems.append(f"{name} is not supported by this model")
            continue
        down, up = sides["A"].shape, sides["B"].shape
        if len(down) != 2 or len(up) != 2 or down[0] != up[1] or down[0] % place.experts:
            report.problems.append(f"{name}: its factors do not fit each other")
            continue
        rank = down[0] // place.experts
        _widths(report, name, place, down[1], up[0], rank)
        if _unset(config.get("rank_pattern")) and rank != config["r"]:
            report.problems.append(f"{name}: rank {rank} differs from r in adapter_config.json")
        alpha = next((v for key, v in alphas if _ends_at_dot(path, key) or _ends_at_dot(name, key)), config["lora_alpha"])
        scales.add(alpha / (math.sqrt(rank) if config.get("use_rslora") else rank))
        ranks.add(rank)
        layers.add(place.layer)
    _finish(report, len(pairs), ranks, layers, scales)


def _check_gguf(adapter: AdapterFile, model: Model, report: Report) -> None:
    meta = adapter.metadata
    if meta.get("general.type") != "adapter" or meta.get("adapter.type") != "lora":
        report.problems.append("neither a LoRA adapter nor a control vector")
        return
    if meta.get("general.architecture") not in model.archs:
        report.problems.append(f"made for another model ({meta.get('general.architecture')})")
    if "adapter.alora.invocation_tokens" in meta:
        report.problems.append("an adapter that waits for its invocation tokens is not supported")
    alpha = meta.get("adapter.lora.alpha", 0.0)
    if type(alpha) not in (int, float) or not math.isfinite(alpha):
        report.problems.append("a bad adapter.lora.alpha")
        alpha = 0.0
    if not alpha:
        report.notes.append("the file gives no alpha: its factors run at the scale you set alone")
    pairs: dict[str, dict[str, Tensor]] = {}
    for tensor in adapter.tensors:
        name, _, leaf = tensor.name.rpartition(".")
        if leaf in ("lora_a", "lora_b"):
            pairs.setdefault(name, {})[leaf] = tensor
        else:
            report.problems.append(f"{tensor.name} is not supported")
    ranks, layers, scales = set(), set(), set()
    for name, sides in sorted(pairs.items()):
        if len(sides) != 2:
            report.problems.append(f"{name}: one factor of two")
            continue
        place = model.gguf.get(name)
        if place is None:
            report.problems.append(f"{name} is not supported by this model")
            continue
        a, b = ((*sides[leaf].shape, 1, 1, 1)[:4] for leaf in ("lora_a", "lora_b"))
        inputs, a_rank = (a[1], a[0]) if place.embedding else (a[0], a[1])
        rank = b[0]
        if a_rank != rank or a[2] != b[2] or a[3] != 1 or b[3] != 1:
            report.problems.append(f"{name}: its factors do not fit each other")
            continue
        if b[2] != place.experts:
            report.problems.append(f"{name}: factors for {b[2]} experts, this model has {place.experts}")
        _widths(report, name, place, inputs, b[1], rank)
        scales.add(alpha / rank if alpha else 1.0)
        ranks.add(rank)
        layers.add(place.layer)
    _finish(report, len(pairs), ranks, layers, scales)


def _check_vector(adapter: AdapterFile, model: Model, mode: str | None, report: Report) -> None:
    mode = mode or adapter.metadata.get("controlvector.mode_hint")
    if mode not in ("add", "project"):
        report.problems.append("a control vector needs the mode add or project")
    layers = set()
    for tensor in adapter.tensors:
        match = re.fullmatch(r"direction\.(\d{1,4})", tensor.name)
        if not match or int(match[1]) not in model.residual_layers:
            report.problems.append(f"{tensor.name}: the model takes no vector there")
            continue
        directions = math.prod(tensor.shape[1:])
        if tensor.shape[0] != model.width:
            report.problems.append(f"{tensor.name}: made for another model ({tensor.shape[0]} wide, this one is {model.width})")
        if directions > 1 and (mode != "project" or directions > MAX_RANK):
            report.problems.append(f"{tensor.name}: {directions} directions need the mode project")
        layers.add(int(match[1]))
    _finish(report, len(adapter.tensors), set(), layers, set())


def _widths(report: Report, name: str, place: Place, inputs: int, out: int, rank: int) -> None:
    if (inputs, out) != (place.inputs, place.out):
        report.problems.append(
            f"{name}: made for another model ({inputs} in and {out} out, this model has {place.inputs} and {place.out})"
        )
    if not 1 <= rank <= MAX_RANK:
        report.problems.append(f"{name}: rank {rank}, at most {MAX_RANK}")


def _finish(report: Report, modules: int, ranks: set[int], layers: set[int], scales: set[float]) -> None:
    report.modules = modules
    report.ranks = tuple(sorted(ranks))
    report.layers = tuple(sorted(layers))
    if modules == 0:
        report.problems.append("no factors in the file")
    if len(scales) == 1:
        report.factor_scale = scales.pop()
    elif scales:
        report.notes.append("the factor scale differs between modules")
