"""CLI for the unified local model gateway.

Subcommands: build / analyze / stage / apply / rollback / desktop-state /
gpu-status / matrix.  Read-only by default; only ``apply`` (with --approve)
and ``rollback`` touch user configuration, and both go through timestamped
backups.  Hermes Desktop agent profiles (``~/.hermes/profiles/*/config.yaml``)
are staged, applied and rolled back through the same gated machinery as the
main config; ``desktop-state`` reports the persisted consumer state (composer
pick, session bindings, per-agent default health) without touching anything.
"""
from __future__ import annotations

import argparse
import json
import socket
import sqlite3
import subprocess
import sys
import urllib.parse
import urllib.request
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from optimizer_platform.integrations.model_gateway.sources import (
    AppSnapshot,
    DesktopSelection,
    SessionModelRef,
    read_dsh_settings,
    read_hermes_config,
    read_hermes_desktop_selection,
    read_hermes_sessions,
    read_opencode_config,
    read_router_models,
)
from optimizer_platform.modules.model_gateway.analysis import (
    analyze,
    unresolvable_session_refs,
)
from optimizer_platform.modules.model_gateway.domain import (
    ModelEntry,
    Registry,
    SourceKind,
)
from optimizer_platform.modules.model_gateway.gpu import gpu_verdict
from optimizer_platform.modules.model_gateway.matrix import build_matrix
from optimizer_platform.modules.model_gateway.syncplan import (
    _default_resolvable,
    _gateway_base_url,
    build_sync_plan,
    plan_for_app,
)

DEFAULT_OPENCODE = "~/.config/opencode/opencode.json"
DEFAULT_DSH = "~/.dsh/settings.yaml"
DEFAULT_HERMES = "~/.hermes/config.yaml"
DEFAULT_ROUTER = "http://127.0.0.1:19091/v1/models"
DEFAULT_HERMES_PROFILES = "~/.hermes/profiles"
DEFAULT_HERMES_DESKTOP = "~/.config/Hermes/Local Storage/leveldb"
DEFAULT_HERMES_STATE_DB = "~/.hermes/state.db"
# Registry entries cover the app family; per-profile Hermes configs mirror the
# same catalog and are staged/validated, not re-listed as separate sources.
_FAMILY_SNAPSHOTS = ("opencode", "dsh", "hermes", "router")
CAMPAIGN_UNITS = ("adapter-campaign",)
LEASE_PATHS = (
    "~/.local/state/loto-harness/leases/gpu_0.lock",
    "~/.local/state/dedicated-engine-validation/gpu.lock",
)


def _http_fetch(url: str) -> str:
    with urllib.request.urlopen(url, timeout=5) as response:
        return response.read().decode("utf-8")


def _load_snapshots(args: argparse.Namespace) -> tuple[dict[str, AppSnapshot], list[str]]:
    snapshots: dict[str, AppSnapshot] = {}
    problems: list[str] = []
    readers = (
        ("opencode", read_opencode_config, args.opencode_config),
        ("dsh", read_dsh_settings, args.dsh_config),
        ("hermes", read_hermes_config, args.hermes_config),
    )
    for name, reader, raw_path in readers:
        path = Path(raw_path).expanduser()
        try:
            snapshots[name] = reader(path)
        except (FileNotFoundError, ValueError) as exc:
            problems.append(f"{name}: {exc}")
    profiles_dir = Path(args.hermes_profiles_dir).expanduser()
    if profiles_dir.is_dir():
        for profile in sorted(p for p in profiles_dir.iterdir() if p.is_dir()):
            config = profile / "config.yaml"
            if not config.is_file():
                problems.append(f"hermes:{profile.name}: no config.yaml; skipped")
                continue
            try:
                snapshots[f"hermes:{profile.name}"] = read_hermes_config(config)
            except (FileNotFoundError, ValueError) as exc:
                problems.append(f"hermes:{profile.name}: {exc}")
    if not args.no_network:
        try:
            snapshots["router"] = read_router_models(args.router_url, fetch=_http_fetch)
        except (ValueError, OSError) as exc:
            problems.append(f"router: {exc}")
    return snapshots, problems


def _load_consumer_state(args: argparse.Namespace) -> tuple[
        DesktopSelection | None, tuple[SessionModelRef, ...], list[str]]:
    """Read the Desktop composer pick and session bindings (best effort)."""
    problems: list[str] = []
    desktop: DesktopSelection | None = None
    try:
        desktop = read_hermes_desktop_selection(
            Path(args.hermes_desktop_dir).expanduser())
    except OSError as exc:
        problems.append(f"desktop-state: {exc}")
    sessions: tuple[SessionModelRef, ...] = ()
    db = Path(args.hermes_state_db).expanduser()
    try:
        if db.is_file():
            sessions = read_hermes_sessions(db)
    except (FileNotFoundError, OSError) as exc:
        problems.append(f"sessions: {exc}")
    return desktop, sessions, problems


def _port_open(url: str) -> bool:
    parsed = urllib.parse.urlparse(url)
    if not parsed.hostname:
        return False
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        with socket.create_connection((parsed.hostname, port), timeout=0.5):
            return True
    except OSError:
        return False


def _probe_liveness(snapshots: dict[str, AppSnapshot]) -> dict[str, bool]:
    urls: set[str] = set()
    for name, snap in snapshots.items():
        if name == "router":
            continue
        for entry in snap.entries:
            urls.add(entry.base_url)
        if snap.top_level_base_url:
            urls.add(snap.top_level_base_url)
    return {url: _port_open(url) for url in sorted(urls)}


def _registry(snapshots: dict[str, AppSnapshot]) -> tuple[Registry, list[str]]:
    """Canonical registry: deduplicated by (source, model_id); dupes reported."""
    seen: set[tuple[str, str]] = set()
    entries = []
    duplicates: list[str] = []
    for name in sorted(snapshots):
        if name not in _FAMILY_SNAPSHOTS:
            continue
        snap = snapshots[name]
        for entry in snap.entries:
            key = (entry.source.value, entry.model_id)
            if key in seen:
                duplicates.append(f"{entry.source.value}:{entry.model_id} (provider {entry.provider_id})")
                continue
            seen.add(key)
            entries.append(entry)
    sources = [{"path": snap.path, "sha256": snap.source_sha256, "app": snap.app.value}
               for snap in snapshots.values()]
    return Registry(entries=tuple(entries), sources=tuple(sources)), duplicates


def _state_path(output_dir: Path) -> Path:
    return output_dir / "apply-state.json"


def _cmd_build(args: argparse.Namespace) -> int:
    snapshots, problems = _load_snapshots(args)
    registry, duplicates = _registry(snapshots)
    out = Path(args.output).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(registry.to_json() + "\n", encoding="utf-8")
    summary = {
        "registry": str(out),
        "registry_hash": registry.canonical_hash(),
        "entries": len(registry.entries),
        "duplicates_deduplicated": duplicates,
        "by_source": {src.value: sum(1 for e in registry.entries if e.source is src)
                      for src in SourceKind},
        "loaded": sorted(e.model_id for e in registry.entries
                         if e.source is SourceKind.ROUTER and e.availability.value == "loaded"),
        "problems": problems,
    }
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


def _cmd_analyze(args: argparse.Namespace) -> int:
    snapshots, problems = _load_snapshots(args)
    desktop, sessions, consumer_problems = _load_consumer_state(args)
    problems += consumer_problems
    liveness = None if args.no_network else _probe_liveness(snapshots)
    findings = analyze(snapshots, desktop=desktop, sessions=sessions,
                       liveness=liveness)
    payload = {"problems": problems,
               "findings": [f.__dict__ | {"kind": f.kind} for f in findings]}
    out = Path(args.output).expanduser() if args.output else None
    if out:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    counts: dict[str, int] = {}
    for finding in findings:
        counts[finding.kind] = counts.get(finding.kind, 0) + 1
    print(json.dumps({"counts": counts, "problems": problems,
                      "output": str(out) if out else None}, indent=2, ensure_ascii=False))
    return 0


def _cmd_stage(args: argparse.Namespace) -> int:
    snapshots, problems = _load_snapshots(args)
    output_dir = Path(args.output_dir).expanduser()
    plan = build_sync_plan(snapshots, output_dir=output_dir, timestamp=args.timestamp or _stamp(),
                           agent_defaults=_parse_agent_defaults(args.agent_default or ()))
    summary = {"gateway_base_url": plan.gateway_base_url,
               "canonical_models": plan.canonical_count,
               "default_target": list(plan.default_target) if plan.default_target else None,
               "agents": sorted(name for name, snap in snapshots.items()
                                if snap.app is SourceKind.HERMES),
               "actions": [{"app": a.app, "config": str(a.config_path),
                            "staging": str(a.staging_path),
                            "added": list(a.added), "removed": list(a.removed),
                            "default_fixed": a.default_fixed,
                            "default_from": list(a.default_from) if a.default_from else None,
                            "default_to": list(a.default_to) if a.default_to else None,
                            "verify": list(a.verify_command)} for a in plan.actions],
               "problems": problems}
    (output_dir / "sync-plan.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


def _parse_agent_defaults(pairs: Sequence[str]) -> dict[str, tuple[str, str]]:
    """Parse ``--agent-default name=provider/model`` into a mapping."""
    out: dict[str, tuple[str, str]] = {}
    for pair in pairs:
        name, sep, ref = pair.partition("=")
        provider_id, sep2, model_id = ref.partition("/")
        if not sep or not sep2 or not name or not provider_id or not model_id:
            raise ValueError(
                f"--agent-default expects name=provider/model, got {pair!r}")
        out[name] = (provider_id, model_id)
    return out


def _stamp() -> str:
    from datetime import datetime
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def _cmd_apply(args: argparse.Namespace) -> int:
    snapshots, problems = _load_snapshots(args)
    output_dir = Path(args.output_dir).expanduser()
    plan = build_sync_plan(snapshots, output_dir=output_dir, timestamp=args.timestamp or _stamp(),
                           agent_defaults=_parse_agent_defaults(args.agent_default or ()))
    action = plan_for_app(plan, args.app)
    if action is None:
        print(json.dumps({"applied": False, "message": f"no sync action for {args.app}"}))
        return 1
    result = action.apply(approved=args.approve)
    state_file = _state_path(output_dir)
    state = json.loads(state_file.read_text(encoding="utf-8")) if state_file.is_file() else {}
    if result.applied:
        state[args.app] = {"backup": result.backup_path, "config": str(action.config_path),
                           "applied_at": _stamp()}
        state_file.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result.__dict__ | {"problems": problems}, indent=2, ensure_ascii=False))
    return 0 if result.applied else 1


def _cmd_rollback(args: argparse.Namespace) -> int:
    output_dir = Path(args.output_dir).expanduser()
    state_file = _state_path(output_dir)
    if not state_file.is_file():
        print(json.dumps({"rolled_back": False, "message": "no apply state recorded"}))
        return 1
    state = json.loads(state_file.read_text(encoding="utf-8"))
    record = state.get(args.app)
    if not record:
        print(json.dumps({"rolled_back": False, "message": f"no apply record for {args.app}"}))
        return 1
    backup = Path(record["backup"])
    config = Path(record["config"])
    if not backup.is_file():
        print(json.dumps({"rolled_back": False, "message": f"backup missing: {backup}"}))
        return 1
    config.write_bytes(backup.read_bytes())
    del state[args.app]
    state_file.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"rolled_back": True, "config": str(config), "backup": str(backup)}))
    return 0


def _cmd_desktop_state(args: argparse.Namespace) -> int:
    """Read-only report: agent fleet default health + persisted consumer state."""
    snapshots, problems = _load_snapshots(args)
    desktop, sessions, consumer_problems = _load_consumer_state(args)
    problems += consumer_problems
    liveness = None if args.no_network else _probe_liveness(snapshots)
    gateway = _gateway_base_url(snapshots)
    hermes_main = snapshots.get("hermes")
    agents = []
    for name in sorted(snapshots):
        snap = snapshots[name]
        if snap.app is not SourceKind.HERMES:
            continue
        agents.append({
            "app": name,
            "config": snap.path,
            "default": list(snap.default_model) if snap.default_model else None,
            "default_resolvable": _default_resolvable(snap),
            "declared_providers": list(snap.provider_ids),
            "gateway_models": sum(1 for e in snap.entries if e.base_url == gateway),
            "external_models": sum(1 for e in snap.entries if e.base_url != gateway),
        })
    from optimizer_platform.modules.model_gateway.analysis import (
        _desktop_pick_findings,
    )
    stale_picks = _desktop_pick_findings(hermes_main, desktop)
    unresolvable = unresolvable_session_refs(hermes_main, sessions)
    report = {
        "agents": agents,
        "gateway_base_url": gateway,
        "desktop_selection": None if desktop is None else {
            "provider": desktop.provider,
            "model": desktop.model,
            "source": desktop.source,
            "stale": bool(stale_picks),
            "sha256": desktop.source_sha256,
        },
        "sessions": {
            "total": len(sessions),
            "unresolvable": len(unresolvable),
            "by_provider": sorted({(r.provider or "?") for r in unresolvable}),
        },
        "liveness": liveness,
        "problems": problems,
    }
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


def _cmd_repair_sessions(args: argparse.Namespace) -> int:
    """Remap persisted session bindings the registry can no longer resolve.

    Dry run by default; ``--approve`` rewrites only the unresolvable
    ``model``/``model_config`` bindings to the main config's resolvable
    default, through a consistent SQLite backup (WAL-safe) of ``state.db``.
    Sessions, messages and resolvable bindings are never touched.
    """
    snapshots, problems = _load_snapshots(args)
    _desktop, sessions, consumer_problems = _load_consumer_state(args)
    problems += consumer_problems
    output_dir = Path(args.output_dir).expanduser()
    output_dir.mkdir(parents=True, exist_ok=True)
    db = Path(args.hermes_state_db).expanduser()
    hermes_main = snapshots.get("hermes")
    target = None
    if hermes_main is not None and _default_resolvable(hermes_main):
        target = hermes_main.default_model  # the default must resolve itself
    report: dict[str, Any] = {"repaired": False, "targets": [], "target_default": None,
                             "backup": None, "db": str(db), "problems": problems}
    if not db.is_file():
        report["message"] = f"state db not found: {db}"
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0
    if target is None:
        report["message"] = "no resolvable main-config default to repair towards"
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0
    provider_id, model_id = target
    refs = unresolvable_session_refs(hermes_main, sessions)
    report["targets"] = sorted(ref.session_id for ref in refs)
    report["target_default"] = [provider_id, model_id]
    if not refs:
        report["message"] = "no unresolvable session bindings"
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0
    if not args.approve:
        report["message"] = "dry run: pass --approve to rewrite the bindings"
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0
    stamp = args.timestamp or _stamp()
    backup = output_dir / f"state.db.bak-repair-sessions-{stamp}"
    counter = 1
    while backup.exists():
        backup = output_dir / f"state.db.bak-repair-sessions-{stamp}-{counter}"
        counter += 1
    source = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        destination = sqlite3.connect(backup)
        try:
            source.backup(destination)
        finally:
            destination.close()
    finally:
        source.close()
    try:
        con = sqlite3.connect(db, timeout=30)
        try:
            for ref in refs:
                config: dict[str, Any] = {}
                if ref.model_config_raw:
                    try:
                        parsed = json.loads(ref.model_config_raw)
                        if isinstance(parsed, dict):
                            config = parsed
                    except (json.JSONDecodeError, TypeError):
                        config = {}
                config["model"] = model_id
                config["provider"] = provider_id
                config.pop("base_url", None)  # dead-endpoint binding must not survive
                con.execute(
                    "update sessions set model=?, model_config=? where id=?",
                    (model_id, json.dumps(config), ref.session_id))
            con.commit()
        finally:
            con.close()
    except sqlite3.Error as exc:
        report["message"] = f"repair refused/failed (db locked?): {exc}"
        report["backup"] = str(backup)
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 1
    report["repaired"] = True
    report["backup"] = str(backup)
    report["message"] = f"remapped {len(refs)} session binding(s) to {provider_id}/{model_id}"
    state_file = output_dir / "repair-state.json"
    state = json.loads(state_file.read_text(encoding="utf-8")) if state_file.is_file() else {}
    state["sessions"] = {"backup": str(backup), "db": str(db), "repaired_at": _stamp(),
                         "targets": report["targets"]}
    state_file.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


def _cmd_gpu_status(args: argparse.Namespace) -> int:
    loaded: list[str] = []
    router_problem = None
    if not args.no_network:
        try:
            payload = json.loads(_http_fetch(args.router_url))
            loaded = [m["id"] for m in payload.get("data", [])
                      if ((m.get("status") or {}).get("value") == "loaded")]
        except (OSError, ValueError, KeyError) as exc:
            router_problem = str(exc)
    campaign_active = False
    for unit in CAMPAIGN_UNITS:
        proc = subprocess.run(["systemctl", "--user", "is-active", unit],
                              capture_output=True, text=True, check=False)
        if proc.stdout.strip() == "active":
            campaign_active = True
    lease_held_by = None
    for raw in LEASE_PATHS:
        lock = Path(raw).expanduser()
        if lock.exists():
            lease_held_by = lease_held_by or str(lock)
    processes: list[dict] = []
    proc = subprocess.run(["pgrep", "-f", "basalt --serve"], capture_output=True, text=True, check=False)
    for pid in proc.stdout.split():
        processes.append({"pid": int(pid)})
    external = loaded[0] if loaded and not campaign_active else None
    verdict = gpu_verdict(campaign_active=campaign_active, loaded_models=loaded,
                          lease_held_by=lease_held_by, other_gpu_processes=processes,
                          external_client_loaded=external)
    print(json.dumps(verdict.__dict__ | {"router_problem": router_problem,
                                          "gpu_processes": processes},
                     indent=2, ensure_ascii=False))
    return 0 if verdict.free else 1


def _cmd_matrix(args: argparse.Namespace) -> int:
    snapshots, problems = _load_snapshots(args)
    catalog_source = snapshots.get("router") or snapshots.get("opencode")
    if catalog_source is None:
        print(json.dumps({"error": "no catalog source available", "problems": problems}))
        return 1
    apps: dict[str, list[ModelEntry]] = {name: list(snapshots[name].entries)
                                         for name in ("opencode", "dsh", "hermes")
                                         if name in snapshots}
    live = _parse_live(args.live_results)
    matrix = build_matrix(catalog=catalog_source.entries, apps=apps, live_results=live)
    out = Path(args.output).expanduser() if args.output else None
    text = json.dumps(matrix, indent=2, ensure_ascii=False) + "\n"
    if out:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
    else:
        print(text)
    if problems:
        print(json.dumps({"problems": problems}), file=sys.stderr)
    return 0


def _parse_live(pairs: Sequence[str]) -> dict[tuple[str, str, str], dict[str, Any]]:
    result: dict[tuple[str, str, str], dict[str, Any]] = {}
    for pair in pairs:
        key_raw, _, value = pair.partition("=")
        key = json.loads(key_raw)
        if (not isinstance(key, list) or len(key) != 3
                or not all(isinstance(part, str) for part in key)):
            raise ValueError(f"--live-results key must be a 3-string JSON list: {key_raw!r}")
        result[(key[0], key[1], key[2])] = json.loads(value)
    return result


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="model-gateway")
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--opencode-config", default=DEFAULT_OPENCODE)
        p.add_argument("--dsh-config", default=DEFAULT_DSH)
        p.add_argument("--hermes-config", default=DEFAULT_HERMES)
        p.add_argument("--hermes-profiles-dir", default=DEFAULT_HERMES_PROFILES)
        p.add_argument("--hermes-desktop-dir", default=DEFAULT_HERMES_DESKTOP)
        p.add_argument("--hermes-state-db", default=DEFAULT_HERMES_STATE_DB)
        p.add_argument("--router-url", default=DEFAULT_ROUTER)
        p.add_argument("--no-network", action="store_true")

    p_build = sub.add_parser("build")
    common(p_build)
    p_build.add_argument("--output", default="var/runs/gateway-registry.json")
    p_build.set_defaults(func=_cmd_build)

    p_analyze = sub.add_parser("analyze")
    common(p_analyze)
    p_analyze.add_argument("--output", default=None)
    p_analyze.set_defaults(func=_cmd_analyze)

    p_stage = sub.add_parser("stage")
    common(p_stage)
    p_stage.add_argument("--output-dir", default="var/runs/gateway-staging")
    p_stage.add_argument("--timestamp", default=None)
    p_stage.add_argument("--agent-default", action="append", default=None,
                         metavar="NAME=PROVIDER/MODEL",
                         help="force a profile's default selection "
                              "(repeatable; validated post-sync)")
    p_stage.set_defaults(func=_cmd_stage)

    p_apply = sub.add_parser("apply")
    common(p_apply)
    p_apply.add_argument("--app", required=True,
                         help="dsh | hermes | hermes:<profile> (any staged app)")
    p_apply.add_argument("--approve", action="store_true")
    p_apply.add_argument("--output-dir", default="var/runs/gateway-staging")
    p_apply.add_argument("--timestamp", default=None)
    p_apply.add_argument("--agent-default", action="append", default=None,
                         metavar="NAME=PROVIDER/MODEL",
                         help="must match the staged plan (repeatable)")
    p_apply.set_defaults(func=_cmd_apply)

    p_roll = sub.add_parser("rollback")
    p_roll.add_argument("--app", required=True,
                        help="dsh | hermes | hermes:<profile> (any applied app)")
    p_roll.add_argument("--output-dir", default="var/runs/gateway-staging")
    p_roll.set_defaults(func=_cmd_rollback)

    p_desktop = sub.add_parser("desktop-state")
    common(p_desktop)
    p_desktop.set_defaults(func=_cmd_desktop_state)
    p_repair = sub.add_parser("repair-sessions")
    common(p_repair)
    p_repair.add_argument("--approve", action="store_true")
    p_repair.add_argument("--output-dir", default="var/runs/gateway-staging")
    p_repair.add_argument("--timestamp", default=None)
    p_repair.set_defaults(func=_cmd_repair_sessions)
    p_gpu = sub.add_parser("gpu-status")
    p_gpu.add_argument("--router-url", default=DEFAULT_ROUTER)
    p_gpu.add_argument("--no-network", action="store_true")
    p_gpu.set_defaults(func=_cmd_gpu_status)

    p_matrix = sub.add_parser("matrix")
    common(p_matrix)
    p_matrix.add_argument("--output", default=None)
    p_matrix.add_argument("--live-results", nargs="*", default=(),
                          help='JSON key=value pairs, e.g. \'["opencode","swift-base","inference"]="{"status":"VERIFIED"}"\'')
    p_matrix.set_defaults(func=_cmd_matrix)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())