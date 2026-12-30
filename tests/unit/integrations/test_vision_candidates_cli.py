"""vision_candidates CLI: generate isolated candidates from a real baseline file."""
import importlib.util
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]


def _load():
    spec = importlib.util.spec_from_file_location(
        "vision_candidates_cli", REPO / "scripts" / "vision_candidates.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


cli = _load()

BASELINE = {
    "version": 2,
    "server": {"host": "127.0.0.1"},
    "engine": {"max-context": 524288, "kv": "nvfp4", "spec": 8, "drafter": "dflash2"},
    "models": [{"alias": "x-512k", "model": "/m/x.basalt",
                "adapter": [{"file": "/a.safetensors", "scale": 1.0, "layers": [0, 9]}]}],
}


def test_cli_writes_candidates_and_manifest(tmp_path):
    baseline_file = tmp_path / "basalt-config.json"
    baseline_file.write_text(json.dumps(BASELINE))
    out = tmp_path / "out"
    rc = cli.main(["--baseline", str(baseline_file), "--output-dir", str(out),
                   "--release-root", str(tmp_path / "rel")])
    assert rc == 0
    names = {p.stem for p in out.glob("*.json") if p.stem != "manifest"}
    assert "text-baseline-512k" in names
    assert "vision-dynamic-512k" in names
    manifest = json.loads((out / "manifest.json").read_text())
    assert manifest["status"] == "METADATA_ONLY"
    assert manifest["baseline_sha256"]
    assert len(manifest["candidates"]) == len(names)
    for entry in manifest["candidates"]:
        assert entry["status"] == "METADATA_ONLY"
        assert entry["sha256"]
    # The baseline file itself is untouched.
    assert json.loads(baseline_file.read_text()) == BASELINE


def test_cli_refuses_missing_baseline(tmp_path):
    rc = cli.main(["--baseline", str(tmp_path / "nope.json"),
                   "--output-dir", str(tmp_path / "out"),
                   "--release-root", str(tmp_path / "rel")])
    assert rc == 1