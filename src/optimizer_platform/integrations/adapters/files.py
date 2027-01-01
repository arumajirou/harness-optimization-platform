"""Read the headers of adapter files (PEFT safetensors, GGUF) without loading a model."""

from __future__ import annotations

import hashlib
import json
import math
import struct
from array import array
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO

MAX_HEADER = 32 << 20
MAX_TENSORS = 1 << 16
_SAFETENSORS_TYPES = {"F32": 4, "F16": 2, "BF16": 2}
_GGML_TYPES = {0: "F32", 1: "F16", 30: "BF16", 8: "Q8_0"}
# GGUF metadata types: struct format by number; 8 is a string and 9 an array.
_GGUF_SCALARS = {0: "B", 1: "b", 2: "H", 3: "h", 4: "I", 5: "i", 6: "f", 7: "?", 10: "Q", 11: "q", 12: "d"}


class AdapterFileError(ValueError):
    """The file is damaged, unsafe or not an adapter."""


@dataclass(frozen=True)
class Tensor:
    name: str
    dtype: str
    shape: tuple[int, ...]  # safetensors order (rows first); GGUF order (fastest first) for GGUF files
    offset: int  # from the start of the file
    size: int


@dataclass(frozen=True)
class AdapterFile:
    path: Path
    kind: str  # "peft" or "gguf"
    tensors: tuple[Tensor, ...]
    metadata: dict[str, Any] = field(default_factory=dict)
    config: dict[str, Any] = field(default_factory=dict)


def sha256(path: Path) -> str:
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read(path: Path) -> AdapterFile:
    """Read one adapter: a .gguf file, a PEFT folder, or its adapter_model.safetensors."""

    path = Path(path)
    if path.suffix == ".gguf":
        return _read_gguf(path)
    folder = path.parent if path.name == "adapter_model.safetensors" else path
    if not (folder / "adapter_model.safetensors").is_file():
        raise AdapterFileError("neither a .gguf file nor a folder with adapter_model.safetensors")
    if not (folder / "adapter_config.json").is_file():
        raise AdapterFileError("no adapter_config.json beside the factors")
    return _read_peft(folder)


def _json(raw: bytes, what: str) -> dict[str, Any]:
    try:
        value = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise AdapterFileError(f"{what}: not valid JSON") from exc
    if not isinstance(value, dict):
        raise AdapterFileError(f"{what}: expected a JSON object")
    return value


def _read_peft(folder: Path) -> AdapterFile:
    path = folder / "adapter_model.safetensors"
    total = path.stat().st_size
    with path.open("rb") as stream:
        head = stream.read(8)
        if len(head) < 8:
            raise AdapterFileError("too short for a safetensors file")
        length = struct.unpack("<Q", head)[0]
        if not 2 <= length <= min(MAX_HEADER, total - 8):
            raise AdapterFileError(f"a header of {length} bytes")
        header = _json(stream.read(length), "safetensors header")
    if len(header) > MAX_TENSORS:
        raise AdapterFileError(f"a header of {len(header)} tensors")
    metadata = header.pop("__metadata__", {})
    start = 8 + length
    tensors = []
    for name, entry in header.items():
        try:
            dtype, shape, (low, high) = entry["dtype"], tuple(entry["shape"]), entry["data_offsets"]
            sizes_ok = all(type(n) is int and n > 0 for n in shape) and 1 <= len(shape) <= 4
            range_ok = type(low) is int and type(high) is int and 0 <= low <= high <= total - start
        except (KeyError, TypeError, ValueError) as exc:
            raise AdapterFileError(f"{name}: a bad entry") from exc
        if dtype not in _SAFETENSORS_TYPES:
            raise AdapterFileError(f"{name}: type {dtype}, expected F32, F16 or BF16")
        if not sizes_ok or not range_ok or high - low != math.prod(shape) * _SAFETENSORS_TYPES[dtype]:
            raise AdapterFileError(f"{name}: its shape and its bytes differ")
        tensors.append(Tensor(name, dtype, shape, start + low, high - low))
    config = _json((folder / "adapter_config.json").read_bytes(), "adapter_config.json")
    return AdapterFile(path, "peft", tuple(tensors), dict(metadata), config)


class _Cursor:
    def __init__(self, stream: BinaryIO) -> None:
        self._data = stream.read(MAX_HEADER)
        self.position = 0

    def take(self, count: int) -> bytes:
        end = self.position + count
        if end > len(self._data):
            raise AdapterFileError("the header is cut off")
        piece = self._data[self.position : end]
        self.position = end
        return piece

    def number(self, code: str) -> Any:
        return struct.unpack("<" + code, self.take(struct.calcsize("<" + code)))[0]

    def text(self) -> str:
        return self.take(self.number("Q")).decode("utf-8", "replace")

    def value(self, kind: int, depth: int = 0) -> Any:
        if kind == 8:
            return self.text()
        if kind == 9 and depth < 4:
            inner, count = self.number("I"), self.number("Q")
            if count > MAX_HEADER:
                raise AdapterFileError("an array that is too long")
            return [self.value(inner, depth + 1) for _ in range(count)]
        if kind not in _GGUF_SCALARS:
            raise AdapterFileError(f"metadata of the unknown type {kind}")
        return self.number(_GGUF_SCALARS[kind])


def _read_gguf(path: Path) -> AdapterFile:
    total = path.stat().st_size
    with path.open("rb") as stream:
        cursor = _Cursor(stream)
    if cursor.take(4) != b"GGUF":
        raise AdapterFileError("not a GGUF file")
    version = cursor.number("I")
    if version not in (2, 3):
        raise AdapterFileError(f"GGUF version {version}")
    tensor_count, entry_count = cursor.number("Q"), cursor.number("Q")
    if not 0 < tensor_count <= MAX_TENSORS or entry_count > MAX_TENSORS:
        raise AdapterFileError(f"a header of {tensor_count} tensors and {entry_count} entries")
    metadata: dict[str, Any] = {}
    for _ in range(entry_count):
        key = cursor.text()
        if key in metadata:
            raise AdapterFileError(f"the key {key} twice")
        metadata[key] = cursor.value(cursor.number("I"))
    found = []
    for _ in range(tensor_count):
        name = cursor.text()
        dims = cursor.number("I")
        if not 1 <= dims <= 4:
            raise AdapterFileError(f"{name}: {dims} dimensions")
        shape = tuple(cursor.number("Q") for _ in range(dims))
        kind, offset = cursor.number("I"), cursor.number("Q")
        if kind not in _GGML_TYPES:
            raise AdapterFileError(f"{name}: ggml type {kind}, expected F32, F16, BF16 or Q8_0")
        dtype, count = _GGML_TYPES[kind], math.prod(shape)
        if count == 0 or (dtype == "Q8_0" and shape[0] % 32):
            raise AdapterFileError(f"{name}: a bad shape")
        size = count // 32 * 34 if dtype == "Q8_0" else count * _SAFETENSORS_TYPES[dtype]
        found.append((name, dtype, shape, offset, size))
    if len({name for name, *_ in found}) != len(found):
        raise AdapterFileError("a tensor name twice")
    align = metadata.get("general.alignment", 32)
    if type(align) is not int or align < 1 or align & (align - 1):
        raise AdapterFileError("a bad general.alignment")
    start = (cursor.position + align - 1) // align * align
    if any(start + offset + size > total for _, _, _, offset, size in found):
        raise AdapterFileError("a tensor past the end of the file")
    tensors = tuple(Tensor(name, dtype, shape, start + offset, size) for name, dtype, shape, offset, size in found)
    return AdapterFile(path, "gguf", tensors, metadata)


def _exponents(stream: BinaryIO, tensor: Tensor) -> Iterator[set[int]]:
    """The distinct sign-and-exponent halves of a tensor, a few megabytes at a time."""

    stream.seek(tensor.offset)
    left = tensor.size
    while left:
        piece = stream.read(min(left, 8 << 20))
        if not piece:
            raise AdapterFileError(f"{tensor.name}: the file is cut off")
        left -= len(piece)
        halves = array("H", piece)
        yield set(halves[1::2] if tensor.dtype == "F32" else halves)


def bad_values(adapter: AdapterFile) -> tuple[list[str], list[str]]:
    """Names of the tensors with NaN or infinity, and of those that hold only zeros. Q8_0 is left out."""

    infinite, zero = [], []
    with adapter.path.open("rb") as stream:
        for tensor in adapter.tensors:
            if tensor.dtype == "Q8_0":
                continue
            mask = 0x7C00 if tensor.dtype == "F16" else 0x7F80
            values: set[int] = set()
            for part in _exponents(stream, tensor):
                values |= part
            if any(value & mask == mask for value in values):
                infinite.append(tensor.name)
            if not any(value & 0x7FFF for value in values):
                zero.append(tensor.name)
    return infinite, zero
