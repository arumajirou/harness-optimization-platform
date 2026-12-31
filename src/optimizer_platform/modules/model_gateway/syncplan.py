"""Sync plan: staging configuration generation, gated apply, backup, rollback.

The canonical catalog (OpenCode) is never rewritten.  DSH and Hermes staging
candidates replace only the machine-owned provider chunks that point at the
shared gateway; foreign providers (different base URL) and every other part
of each file are preserved byte-for-byte.  Canonical groups missing from an
application are appended.  When a router snapshot is available, only model
ids the gateway actually serves are propagated — stale registrations inside
machine-owned chunks are dropped on regeneration.

Hermes Desktop agents keep per-profile configs (``hermes:<profile>``
snapshots); they are staged with the same rules as the main config so every
agent sees the same canonical registry.  A persisted default selection that
cannot resolve against the synced registry (unknown provider, or a model
registered nowhere) is repaired deterministically — main-config default,
then canonical default, then first sorted group/model.  Defaults that do
resolve are preserved byte-identical, even when their endpoint is legacy.

Apply is a no-op unless explicitly approved, always backs up first, and
refuses content that carries secret material.
"""
from __future__ import annotations

import re
import shutil
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from optimizer_platform.integrations.model_gateway.sources import AppSnapshot
from optimizer_platform.modules.model_gateway.domain import (
    ModelEntry,
    SourceKind,
    contains_secret_material,
)

_GATEWAY_FALLBACK = "http://127.0.0.1:19091/v1"


@dataclass(frozen=True)
class ApplyResult:
    applied: bool
    backup_path: str | None
    message: str


@dataclass(frozen=True)
class SyncAction:
    app: str
    config_path: Path
    staging_path: Path
    added: tuple[str, ...]
    removed: tuple[str, ...]
    verify_command: tuple[str, ...]
    timestamp: str
    default_fixed: bool = False
    default_from: tuple[str, str] | None = None
    default_to: tuple[str, str] | None = None
    _backup_path: Path | None = None

    @property
    def backup_path(self) -> str | None:
        return str(self._backup_path) if self._backup_path else None

    def apply(self, *, approved: bool) -> ApplyResult:
        if not approved:
            return ApplyResult(False, None, "apply refused: --approve not set; staging file left in place")
        staging_text = self.staging_path.read_text(encoding="utf-8")
        if contains_secret_material(staging_text):
            return ApplyResult(False, None, "apply refused: staging content carries secret material")
        if not self.config_path.is_file():
            return ApplyResult(False, None, f"apply refused: target config missing: {self.config_path}")
        backup = self.config_path.with_name(f"{self.config_path.name}.bak-model-gateway-{self.timestamp}")
        counter = 1
        while backup.exists():
            backup = self.config_path.with_name(
                f"{self.config_path.name}.bak-model-gateway-{self.timestamp}-{counter}")
            counter += 1
        shutil.copy2(self.config_path, backup)
        object.__setattr__(self, "_backup_path", backup)
        self.config_path.write_text(staging_text, encoding="utf-8")
        return ApplyResult(True, str(backup), f"applied {self.config_path} (backup: {backup.name})")

    def rollback(self) -> ApplyResult:
        if self._backup_path is None or not self._backup_path.is_file():
            return ApplyResult(False, None, "rollback refused: no backup from a prior apply")
        shutil.copy2(self._backup_path, self.config_path)
        return ApplyResult(True, str(self._backup_path), f"rolled back {self.config_path} from {self._backup_path.name}")


@dataclass(frozen=True)
class SyncPlan:
    actions: tuple[SyncAction, ...]
    gateway_base_url: str
    canonical_count: int
    default_target: tuple[str, str] | None = None


def plan_for_app(plan: SyncPlan, app: str) -> SyncAction | None:
    for action in plan.actions:
        if action.app == app:
            return action
    return None


def _gateway_base_url(snapshots: Mapping[str, AppSnapshot]) -> str:
    opencode = snapshots.get("opencode")
    if opencode is None:
        return _GATEWAY_FALLBACK
    counts = Counter(e.base_url for e in opencode.entries)
    if not counts:
        return _GATEWAY_FALLBACK
    return counts.most_common(1)[0][0]


def _canonical_groups(snapshots: Mapping[str, AppSnapshot], gateway: str,
                      valid_ids: set[str] | None = None) -> dict[str, list[ModelEntry]]:
    """Canonical per-provider model lists, filtered to gateway-served ids.

    Providers the canonical catalog declares on the gateway stay in the map
    even when filtering empties them, so a machine-owned chunk full of stale
    ids is regenerated (clean) instead of preserved (stale).  Empty groups
    are never appended to a config that lacks them.
    """
    opencode = snapshots.get("opencode")
    groups: dict[str, list[ModelEntry]] = {}
    if opencode is None:
        return groups
    for entry in opencode.entries:
        if entry.base_url != gateway:
            continue
        groups.setdefault(entry.provider_id, [])
        if valid_ids is not None and entry.model_id not in valid_ids:
            continue
        groups[entry.provider_id].append(entry)
    for entries in groups.values():
        entries.sort(key=lambda e: e.model_id)
    return dict(sorted(groups.items()))


def _models_by_provider(snap: AppSnapshot) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for entry in snap.entries:
        out.setdefault(entry.provider_id, set()).add(entry.model_id)
    return out


def _default_resolvable(snap: AppSnapshot) -> bool:
    """True when the persisted default can resolve against this config alone.

    Deliberately endpoint-agnostic: a default that resolves against a
    preserved legacy provider is the user's choice and stays (reported by
    analysis, never rewritten).  Only statically unresolvable defaults —
    unknown provider, or a model registered nowhere — are repaired.
    """
    if snap.default_model is None:
        return True
    provider, model = snap.default_model
    normalized = provider.removeprefix("custom:")
    declared = set(snap.provider_ids) or {e.provider_id for e in snap.entries}
    if normalized != "custom" and normalized not in declared:
        return False
    by_provider = _models_by_provider(snap)
    if normalized == "custom":
        scoped = by_provider.get("custom")
        pool = scoped if scoped else {m for ids in by_provider.values() for m in ids}
        return model in pool
    return model in by_provider.get(normalized, set())


def _canonical_default(snapshots: Mapping[str, AppSnapshot],
                       groups: Mapping[str, list[ModelEntry]]) -> tuple[str, str] | None:
    """Deterministic repair target: main default → canonical default → first group."""
    candidates: list[tuple[str, str] | None] = []
    main = snapshots.get("hermes")
    opencode = snapshots.get("opencode")
    candidates.append(main.default_model if main is not None else None)
    candidates.append(opencode.default_model if opencode is not None else None)
    for candidate in candidates:
        if candidate is None:
            continue
        provider_id, model_id = candidate
        if any(e.model_id == model_id for e in groups.get(provider_id, [])):
            return (provider_id, model_id)
    for provider_id in sorted(groups):
        if groups[provider_id]:
            return (provider_id, groups[provider_id][0].model_id)
    return None


def _region_bounds(lines: Sequence[str], start_pattern: str) -> tuple[int, int]:
    start = None
    for index, line in enumerate(lines):
        if re.match(start_pattern, line):
            start = index
            break
    if start is None:
        raise ValueError(f"region start not found: {start_pattern!r}")
    end = len(lines)
    for index in range(start + 1, len(lines)):
        if lines[index] and not lines[index][0].isspace():
            end = index
            break
    return start, end


def _set_section_key(section: list[str], key: str, value: str) -> list[str]:
    """Replace ``  key: <old>`` inside a section, or insert it at the top."""
    prefix = f"  {key}:"
    for index, line in enumerate(section):
        if line.startswith(prefix):
            section[index] = f"  {key}: {value}\n"
            return section
    section.insert(0, f"  {key}: {value}\n")
    return section


def _repair_default_section(lines: list[str], snap: AppSnapshot, pattern: str,
                            target: tuple[str, str] | None,
                            keys: Sequence[str]) -> tuple[list[str], bool]:
    """Repair an unresolvable default block; return (lines, fixed)."""
    if target is None or _default_resolvable(snap):
        return lines, False
    start, end = _region_bounds(lines, pattern)
    section = lines[start + 1:end]
    for key, value in zip(keys, target):
        section = _set_section_key(section, key, value)
    return lines[:start + 1] + section + lines[end:], True


def _repair_hermes_model_section(lines: list[str], snap: AppSnapshot,
                                 target: tuple[str, str] | None, gateway: str,
                                 groups: Mapping[str, list[ModelEntry]]
                                 ) -> tuple[list[str], bool]:
    lines, fixed = _repair_default_section(
        lines, snap, r"^model:\s*$", target, ("provider", "default"))
    if not fixed:
        return lines, False
    # A repaired selection must also point at the gateway endpoint and the
    # target model's real context, when the section carries those keys.
    start, end = _region_bounds(lines, r"^model:\s*$")
    section = lines[start + 1:end]
    if any(line.startswith("  base_url:") for line in section):
        section = _set_section_key(section, "base_url", gateway)
    provider_id, model_id = target  # type: ignore[misc]
    context = next((e.context_length for e in groups.get(provider_id, [])
                    if e.model_id == model_id), None)
    if context is not None and any(line.startswith("  context_length:") for line in section):
        section = _set_section_key(section, "context_length", str(context))
    return lines[:start + 1] + section + lines[end:], True


def _chunk_bounds(block: Sequence[str], provider_ids: Sequence[str], indent: int) -> list[tuple[str, int]]:
    bounds: list[tuple[str, int]] = []
    for provider_id in provider_ids:
        pattern = re.compile(rf"^{indent * ' '}{re.escape(provider_id)}:\s*$")
        for index, line in enumerate(block):
            if pattern.match(line):
                bounds.append((provider_id, index))
                break
    bounds.sort(key=lambda item: item[1])
    return bounds


def _chunk_scalars(chunk: Sequence[str], indent: int) -> dict[str, Any]:
    """Parse the scalar fields of one provider chunk (best effort)."""
    body = "".join(
        line[indent:] if line.startswith(" " * indent) else line.lstrip()
        for line in chunk[1:]
    )
    try:
        parsed = yaml.safe_load(body)
    except yaml.YAMLError:
        return {}
    if not isinstance(parsed, dict):
        return {}
    return {key: value for key, value in parsed.items() if not isinstance(value, (dict, list))}


_HERMES_MACHINE_KEYS = frozenset(
    {"name", "base_url", "extra_headers", "discover_models", "models"})
_DSH_MACHINE_KEYS = frozenset(
    {"displayName", "api", "baseURL", "defaultContextWindow",
     "defaultMaxTokens", "compat", "models"})


def _user_scalar_lines(scalars: Mapping[str, Any], machine: frozenset[str],
                       indent: int) -> str:
    """Re-emit user scalars (e.g. a per-provider ``default_model`` pick) that
    regeneration must not drop.  Keys the generator owns are skipped."""
    out: list[str] = []
    for key in sorted(k for k in scalars if k not in machine):
        dumped = yaml.safe_dump({key: scalars[key]}, default_flow_style=False,
                                width=10 ** 6).rstrip("\n")
        line = " " * indent + dumped + "\n"
        if contains_secret_material(line):
            # Credential values never travel through regenerated chunks;
            # the backup keeps the original bytes if the user needs them.
            continue
        out.append(line)
    return "".join(out)


def _chunk_raw_headers(chunk: Sequence[str], indent: int) -> str:
    """Return the verbatim ``extra_headers`` sub-block (with children), or ''."""
    out: list[str] = []
    inside = False
    header = " " * (indent + 2) + "extra_headers:"
    for line in chunk:
        stripped = line.rstrip("\n")
        if not inside:
            if stripped == header:
                inside = True
                out.append(line)
            continue
        if stripped.strip() and not stripped.startswith(" " * (indent + 4)):
            break
        out.append(line)
    return "".join(out)


def _provider_ids(data: Mapping[str, Any], app: str) -> list[str]:
    if app == "dsh":
        root = (data.get("llm-pi-ai") or {}).get("providers") or {}
    else:
        root = data.get("providers") or {}
    return [str(key) for key in root]


def _stage_dsh(snap: AppSnapshot, snapshots: Mapping[str, AppSnapshot],
               groups: Mapping[str, list[ModelEntry]], gateway: str,
               staging_path: Path, timestamp: str,
               target: tuple[str, str] | None) -> SyncAction:
    text = Path(snap.path).read_text(encoding="utf-8")
    data = yaml.safe_load(text) or {}
    provider_ids = _provider_ids(data, "dsh")
    lines = text.splitlines(keepends=True)
    start, end = _region_bounds(lines, r"^  providers:\s*$")
    block = lines[start + 1:end]
    bounds = _chunk_bounds(block, provider_ids, indent=4)
    chunks: list[str] = []
    seen: set[str] = set()
    for position, (provider_id, begin) in enumerate(bounds):
        stop = bounds[position + 1][1] if position + 1 < len(bounds) else len(block)
        chunk = block[begin:stop]
        scalars = _chunk_scalars(chunk, indent=4)
        if str(scalars.get("baseURL", "")) == gateway and provider_id in groups:
            chunks.append(_gen_dsh_chunk(provider_id, groups[provider_id], gateway, scalars))
            seen.add(provider_id)
            continue
        chunks.append("".join(chunk))  # foreign or unmatchable: preserve bytes
    for provider_id in sorted(group for group, entries in groups.items()
                               if entries and group not in seen):
        chunks.append(_gen_dsh_chunk(provider_id, groups[provider_id], gateway, {}))
    body = "".join(lines[:start]) + "  providers:\n" + "".join(chunks) + "".join(lines[end:])
    lines = body.splitlines(keepends=True)
    lines, fixed = _repair_default_section(
        lines, snap, r"^agent-default-model:\s*$", target, ("provider", "model"))
    new_text = "".join(lines)
    return _finalize(snap, groups, staging_path, timestamp, new_text, "dsh",
                     ("dsh", "--profile", "web", "--dump-config"),
                     fixed, snap.default_model if fixed else None,
                     target if fixed else None)


def _gen_dsh_chunk(provider_id: str, entries: Sequence[ModelEntry], gateway: str,
                   defaults: Mapping[str, Any]) -> str:
    group_ctx = max((entry.context_length or 0 for entry in entries), default=0) or 65536
    display = str(defaults.get("displayName") or f"Local LLM - {provider_id.removeprefix('local-').upper()}")
    default_ctx = defaults.get("defaultContextWindow") or group_ctx
    default_max = str(defaults.get("defaultMaxTokens") or 4096)
    out = [f"    {provider_id}:\n",
           f"      displayName: {display}\n",
           "      api: openai-completions\n",
           f"      baseURL: {gateway}\n",
           f"      defaultContextWindow: {default_ctx}\n",
           f"      defaultMaxTokens: {default_max}\n",
           "      compat:\n",
           "        supportsDeveloperRole: false\n",
           "        maxTokensField: max_tokens\n"]
    if not entries:
        out.append("      models: []\n")
        out.append(_user_scalar_lines(defaults, _DSH_MACHINE_KEYS, 6))
        return "".join(out)
    out.append("      models:\n")
    for entry in entries:
        max_tokens = entry.max_output_tokens if entry.max_output_tokens is not None else int(default_max)
        out.append(f"        - id: {entry.model_id}\n")
        out.append(f"          name: {entry.display_name}\n")
        out.append(f"          contextWindow: {entry.context_length or group_ctx}\n")
        out.append(f"          maxTokens: {max_tokens}\n")
        out.append("          input:\n")
        out.append("            - text\n")
        out.append("          compat:\n")
        out.append("            supportsDeveloperRole: false\n")
        out.append("            maxTokensField: max_tokens\n")
    out.append(_user_scalar_lines(defaults, _DSH_MACHINE_KEYS, 6))
    return "".join(out)


def _stage_hermes_snapshot(snap: AppSnapshot, snapshots: Mapping[str, AppSnapshot],
                           groups: Mapping[str, list[ModelEntry]], gateway: str,
                           staging_path: Path, timestamp: str,
                           target: tuple[str, str] | None) -> SyncAction:
    text = Path(snap.path).read_text(encoding="utf-8")
    data = yaml.safe_load(text) or {}
    provider_ids = _provider_ids(data, "hermes")
    lines = text.splitlines(keepends=True)
    start, end = _region_bounds(lines, r"^providers:\s*$")
    block = lines[start + 1:end]
    bounds = _chunk_bounds(block, provider_ids, indent=2)
    chunks: list[str] = []
    seen: set[str] = set()
    for position, (provider_id, begin) in enumerate(bounds):
        stop = bounds[position + 1][1] if position + 1 < len(bounds) else len(block)
        chunk = block[begin:stop]
        scalars = _chunk_scalars(chunk, indent=2)
        if str(scalars.get("base_url", "")) == gateway and provider_id in groups:
            chunks.append(_gen_hermes_chunk(provider_id, groups[provider_id], gateway, chunk))
            seen.add(provider_id)
            continue
        chunks.append("".join(chunk))  # foreign: preserve bytes
    for provider_id in sorted(group for group, entries in groups.items()
                               if entries and group not in seen):
        chunks.append(_gen_hermes_chunk(provider_id, groups[provider_id], gateway, []))
    body = "".join(lines[:start]) + "providers:\n" + "".join(chunks) + "".join(lines[end:])
    lines = body.splitlines(keepends=True)
    lines, fixed = _repair_hermes_model_section(lines, snap, target, gateway, groups)
    new_text = "".join(lines)
    return _finalize(snap, groups, staging_path, timestamp, new_text,
                     snap_app_name(snap, snapshots), ("hermes", "doctor"),
                     fixed, snap.default_model if fixed else None,
                     target if fixed else None)


def snap_app_name(snap: AppSnapshot, snapshots: Mapping[str, AppSnapshot]) -> str:
    for name, candidate in sorted(snapshots.items()):
        if candidate is snap:
            return name
    return snap.app.value


def _gen_hermes_chunk(provider_id: str, entries: Sequence[ModelEntry], gateway: str,
                      chunk: Sequence[str]) -> str:
    scalars = _chunk_scalars(chunk, indent=2)
    name = str(scalars.get("name") or f"Local LLM-{provider_id.removeprefix('local-').upper()}")
    out = [f"  {provider_id}:\n",
           f"    name: {name}\n",
           f"    base_url: {gateway}\n"]
    headers = _chunk_raw_headers(chunk, indent=2)
    if headers:
        out.append(headers if headers.endswith("\n") else headers + "\n")
    out.append("    discover_models: false\n")
    if not entries:
        out.append("    models: {}\n")
    else:
        out.append("    models:\n")
        for entry in entries:
            out.append(f"      {entry.model_id}:\n")
            if entry.context_length:
                out.append(f"        context_length: {entry.context_length}\n")
    out.append(_user_scalar_lines(scalars, _HERMES_MACHINE_KEYS, 4))
    return "".join(out)


def _finalize(current: AppSnapshot, groups: Mapping[str, list[ModelEntry]],
              staging_path: Path, timestamp: str, new_text: str,
              app: str, verify_command: tuple[str, ...],
              default_fixed: bool, default_from: tuple[str, str] | None,
              default_to: tuple[str, str] | None) -> SyncAction:
    current_ids = {entry.model_id for entry in current.entries}
    canonical_ids = {entry.model_id for entries in groups.values() for entry in entries}
    staging_path.parent.mkdir(parents=True, exist_ok=True)
    staging_path.write_text(new_text, encoding="utf-8")
    yaml.safe_load(new_text)  # the staged file must stay parseable
    return SyncAction(
        app=app,
        config_path=Path(current.path),
        staging_path=staging_path,
        added=tuple(sorted(canonical_ids - current_ids)),
        removed=tuple(sorted(current_ids - canonical_ids)),
        verify_command=verify_command,
        timestamp=timestamp,
        default_fixed=default_fixed,
        default_from=default_from,
        default_to=default_to,
    )


def build_sync_plan(
    snapshots: Mapping[str, AppSnapshot],
    *,
    output_dir: Path,
    timestamp: str,
    gateway_base_url: str | None = None,
) -> SyncPlan:
    gateway = gateway_base_url or _gateway_base_url(snapshots)
    router = snapshots.get("router")
    valid_ids = {e.model_id for e in router.entries} if router is not None else None
    groups = _canonical_groups(snapshots, gateway, valid_ids)
    canonical_count = sum(len(entries) for entries in groups.values())
    target = _canonical_default(snapshots, groups)
    actions: list[SyncAction] = []
    if "dsh" in snapshots:
        actions.append(_stage_dsh(snapshots["dsh"], snapshots, groups, gateway,
                                  output_dir / "dsh-settings-synced.yaml", timestamp, target))
    hermes_names = sorted(name for name, snap in snapshots.items()
                           if snap.app is SourceKind.HERMES)
    for name in hermes_names:
        actions.append(_stage_hermes_snapshot(
            snapshots[name], snapshots, groups, gateway,
            output_dir / f"{name.replace(':', '-')}-config-synced.yaml",
            timestamp, target))
    return SyncPlan(actions=tuple(actions), gateway_base_url=gateway,
                     canonical_count=canonical_count, default_target=target)
