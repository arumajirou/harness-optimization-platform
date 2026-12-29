"""Read the comparison file: which server variants to start, and how."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_ENV = re.compile(r"\$\{([A-Z][A-Z0-9_]*)\}")
_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
_SERVER_KEYS = {"home", "pack", "command", "prefix", "port", "max_context", "startup_timeout", "flags"}
_VARIANT_KEYS = {"id", "title", "description", "group", "home", "pack", "prefix", "flags"}
_STUDY_KEYS = {"id", "title", "question", "environment", "limits"}
_GPU_KEYS = {"index", "max_used_mib"}
# The runner owns these, so that a variant can neither leave loopback nor take another port.
_RESERVED_FLAGS = {"--host", "--port", "--web-host", "--web-port", "--listen-fd", "--model", "--engine-bin", "--config"}


class ConfigError(ValueError):
    """The comparison file cannot be used."""


@dataclass(frozen=True)
class Variant:
    id: str
    title: str
    description: str
    group: str
    command: tuple[str, ...]
    home: str
    pack: str
    missing: tuple[str, ...] = ()

    @property
    def digest(self) -> str:
        """Identifies what is measured; a resumed run must not mix two setups."""

        return hashlib.sha256(json.dumps([self.command, self.home]).encode()).hexdigest()[:16]


@dataclass(frozen=True)
class Study:
    id: str
    title: str
    question: str
    environment: dict[str, str]
    limits: tuple[str, ...]
    variants: tuple[Variant, ...]
    port: int
    max_context: int
    startup_timeout: float
    gpu_index: int
    gpu_max_used_mib: int

    @property
    def baseline(self) -> Variant:
        return self.variants[0]


def _only(table: Mapping[str, Any], known: set[str], where: str) -> None:
    unknown = set(table) - known
    if unknown:
        raise ConfigError(f"{where}: unknown keys {sorted(unknown)}")


def _strings(value: Any, where: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ConfigError(f"{where} must be a list of strings")
    return list(value)


def _flag_words(flags: Mapping[str, Any]) -> list[str]:
    words: list[str] = []
    for name, value in flags.items():
        if not name.startswith("--") or name in _RESERVED_FLAGS:
            raise ConfigError(f"flag {name} is not allowed here")
        if value is False:  # a variant switches off a flag of [server]
            continue
        words.append(name)
        if value is not True:
            words.append(str(value))
    return words


def load(path: Path, env: Mapping[str, str] | None = None) -> Study:
    env = os.environ if env is None else env
    try:
        raw = tomllib.loads(Path(path).read_text(encoding="utf-8"))
        return _study(raw, env)
    except (tomllib.TOMLDecodeError, AttributeError, KeyError, TypeError) as exc:
        raise ConfigError(f"{Path(path).name}: {type(exc).__name__}: {exc}") from exc


def _study(raw: dict[str, Any], env: Mapping[str, str]) -> Study:
    _only(raw, {"study", "server", "gpu", "variants"}, "file")
    study, server, gpu = raw["study"], raw["server"], raw.get("gpu", {})
    _only(study, _STUDY_KEYS, "[study]")
    _only(server, _SERVER_KEYS, "[server]")
    _only(gpu, _GPU_KEYS, "[gpu]")
    port, context = int(server["port"]), int(server["max_context"])
    if not 1024 <= port <= 65535:
        raise ConfigError("[server] port must be 1024..65535")

    variants = [_variant(item, server, port, context, env) for item in raw["variants"]]
    ids = [variant.id for variant in variants]
    if not variants or len(set(ids)) != len(ids):
        raise ConfigError("variants need at least one entry and distinct ids")
    return Study(
        id=study["id"],
        title=study["title"],
        question=study["question"],
        environment={str(key): str(value) for key, value in study["environment"].items()},
        limits=tuple(_strings(study.get("limits", []), "[study] limits")),
        variants=tuple(variants),
        port=port,
        max_context=context,
        startup_timeout=float(server.get("startup_timeout", 600)),
        gpu_index=int(gpu.get("index", 0)),
        gpu_max_used_mib=int(gpu.get("max_used_mib", 1024)),
    )


def _variant(item: dict[str, Any], server: dict[str, Any], port: int, context: int, env: Mapping[str, str]) -> Variant:
    _only(item, _VARIANT_KEYS, f"variant {item.get('id')}")
    if not _ID.fullmatch(item["id"]):
        raise ConfigError(f"variant id {item['id']!r}: use a-z, 0-9 and -")
    missing: list[str] = []

    def expand(text: str) -> str:
        def value(match: re.Match[str]) -> str:
            found = env.get(match.group(1), "")
            if not found and match.group(1) not in missing:
                missing.append(match.group(1))
            return found

        return _ENV.sub(value, text)

    home = expand(item.get("home", server["home"]))
    pack = expand(item.get("pack", server["pack"]))
    prefix = [expand(word) for word in _strings(item.get("prefix", server.get("prefix", [])), "prefix")]
    # Plain replacement: str.format would let a path with braces change the command.
    fields = {"{home}": home, "{pack}": pack, "{port}": str(port), "{max_context}": str(context)}
    command = []
    for word in _strings(server["command"], "[server] command"):
        for key, value in fields.items():
            word = word.replace(key, value)
        command.append(word)
    flags = {**server.get("flags", {}), **item.get("flags", {})}
    return Variant(
        id=item["id"],
        title=item["title"],
        description=item["description"],
        group=item.get("group", "flags"),
        command=(*prefix, *command, *_flag_words(flags)),
        home=home,
        pack=pack,
        missing=tuple(missing),
    )
