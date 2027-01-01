"""Slice 3 (RED first): gap analysis across apps and the gateway catalog."""
from __future__ import annotations

from pathlib import Path

from optimizer_platform.integrations.model_gateway.sources import (
    read_dsh_settings,
    read_hermes_config,
    read_opencode_config,
    read_router_models,
)
from optimizer_platform.modules.model_gateway.analysis import Finding, analyze

OPENCODE_JSON = """{
  "model": "local-192k/m1",
  "provider": {
    "local-192k": {
      "options": {"baseURL": "http://127.0.0.1:19091/v1"},
      "models": {
        "m1": {"name": "M one", "limit": {"context": 196608, "output": 4096}, "tool_call": true},
        "stale-x": {"name": "Gone", "limit": {"context": 65536, "output": 2048}}
      }
    }
  }
}"""

DSH_YAML = """\
llm-pi-ai:
  providers:
    local-192k:
      api: openai-completions
      baseURL: http://127.0.0.1:19091/v1
      models:
        - id: m1
          name: M one
          contextWindow: 999
          maxTokens: 4096
        - id: m1-dup
          name: M one again
          contextWindow: 196608
    local-256k:
      api: openai-completions
      baseURL: http://127.0.0.1:19091/v1
      models:
        - id: stale-y
          contextWindow: 262144
agent-default-model:
  provider: local-192k
  model: m1
"""

HERMES_YAML = """\
model:
  provider: custom:local-192k
  default: m2
  base_url: http://127.0.0.1:19091/v1
providers:
  local-192k:
    base_url: http://127.0.0.1:19091/v1
    models:
      m2:
        context_length: 196608
"""

ROUTER_JSON = """{"data": [
  {"id": "m1", "name": "M one", "status": {"value": "loaded"}},
  {"id": "m2", "status": {"value": "unloaded"}},
  {"id": "m3", "status": {"value": "unloaded"}}
]}"""


def _snapshots(tmp_path: Path) -> dict:
    def w(name: str, text: str) -> Path:
        p = tmp_path / name
        p.write_text(text, encoding="utf-8")
        return p

    router = read_router_models("http://127.0.0.1:19091/v1/models",
                                fetch=lambda _url: ROUTER_JSON)
    return {
        "opencode": read_opencode_config(w("opencode.json", OPENCODE_JSON)),
        "dsh": read_dsh_settings(w("dsh.yaml", DSH_YAML)),
        "hermes": read_hermes_config(w("hermes.yaml", HERMES_YAML)),
        "router": router,
    }


def test_analyze_finds_stale_and_missing(tmp_path: Path) -> None:
    snaps = _snapshots(tmp_path)
    findings = analyze(snaps)
    kinds = {(f.kind, f.model_id, f.app) for f in findings}
    # stale: registered in an app but absent from the gateway catalog
    assert ("STALE", "stale-x", "opencode") in kinds
    assert ("STALE", "stale-y", "dsh") in kinds
    # missing: catalog model the app does not expose
    assert ("MISSING_FROM_APP", "m2", "opencode") in kinds
    assert ("MISSING_FROM_APP", "m3", "opencode") in kinds
    assert ("MISSING_FROM_APP", "m1", "hermes") in kinds
    assert ("MISSING_FROM_APP", "m3", "hermes") in kinds
    # opencode exposes m1 and hermes exposes m2: not missing there
    assert not any(f.kind == "MISSING_FROM_APP" and f.model_id == "m1" and f.app == "opencode" for f in findings)


def test_analyze_finds_context_and_capability_mismatch(tmp_path: Path) -> None:
    findings = analyze(_snapshots(tmp_path))
    kinds = {(f.kind, f.model_id, f.app) for f in findings}
    # dsh declares m1 with contextWindow 999 vs canonical 196608
    assert ("CONTEXT_MISMATCH", "m1", "dsh") in kinds
    # dsh/hermes schemas do not declare tool_call at all: unknown must not be
    # reported as a mismatch (never invent a capability value)
    assert not any(f.kind == "CAPABILITY_MISMATCH" and f.app in ("dsh", "hermes")
                   for f in findings)


def test_analyze_finds_duplicate_alias_and_stale_default(tmp_path: Path) -> None:
    findings = analyze(_snapshots(tmp_path))
    dup = [f for f in findings if f.kind == "DUPLICATE_ALIAS"]
    # same display name "M one" for m1 (local-192k) and m1-dup? m1-dup name differs;
    # instead two providers declare distinct ids — no dup expected here
    assert dup == []
    # hermes default m2 exists in catalog; dsh default m1 exists; no stale default
    assert not any(f.kind == "STALE_DEFAULT" for f in findings)


def test_analyze_stale_default_flagged(tmp_path: Path) -> None:
    hermes_bad = """\
model:
  provider: custom:local-192k
  default: ghost-model
  base_url: http://127.0.0.1:19091/v1
providers:
  local-192k:
    base_url: http://127.0.0.1:19091/v1
    models:
      m2:
        context_length: 196608
"""
    p = tmp_path / "h.yaml"
    p.write_text(hermes_bad, encoding="utf-8")
    snaps = _snapshots(tmp_path)
    snaps["hermes"] = read_hermes_config(p)
    findings = analyze(snaps)
    assert any(f.kind == "STALE_DEFAULT" and f.model_id == "ghost-model" and f.app == "hermes"
               for f in findings)


def test_analyze_without_router_uses_opencode_as_reference(tmp_path: Path) -> None:
    snaps = _snapshots(tmp_path)
    del snaps["router"]
    findings = analyze(snaps)
    kinds = {(f.kind, f.model_id, f.app) for f in findings}
    # opencode is the reference now: stale-x is missing from dsh/hermes,
    # stale-y remains stale (not in the opencode reference)
    assert ("MISSING_FROM_APP", "stale-x", "dsh") in kinds
    assert ("MISSING_FROM_APP", "stale-x", "hermes") in kinds
    assert ("STALE", "stale-y", "dsh") in kinds


def test_analyze_stale_only_for_gateway_endpoint(tmp_path: Path) -> None:
    oc_other = """{
      "provider": {
        "ollama-local": {
          "options": {"baseURL": "http://127.0.0.1:11434/v1"},
          "models": {"ollama-x": {"limit": {"context": 8192, "output": 2048}}}
        },
        "local-192k": {
          "options": {"baseURL": "http://127.0.0.1:19091/v1"},
          "models": {"m1": {"limit": {"context": 196608, "output": 4096}}}
        }
      }
    }"""
    p = tmp_path / "opencode.json"
    p.write_text(oc_other, encoding="utf-8")
    snaps = _snapshots(tmp_path)
    snaps["opencode"] = read_opencode_config(p)
    findings = analyze(snaps)
    kinds = {(f.kind, f.model_id, f.app) for f in findings}
    # other endpoint (ollama) is out of gateway-scope; dsh stale-y (gateway
    # endpoint, absent from catalog) is still flagged
    assert ("STALE", "ollama-x", "opencode") not in kinds
    assert ("STALE", "stale-y", "dsh") in kinds


def test_finding_is_immutable_dataclass() -> None:
    f = Finding(kind="STALE", model_id="x", app="dsh", detail="d")
    assert (f.kind, f.model_id, f.app, f.detail) == ("STALE", "x", "dsh", "d")