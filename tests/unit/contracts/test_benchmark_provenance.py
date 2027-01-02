"""B01 RED controls: benchmark provenance + reproducible run manifest (extends existing contracts)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from optimizer_platform.contracts.benchmark import (
    BenchmarkConfig,
    BenchmarkProvenance,
    ProvenanceRecord,
    RunManifest,
)


def _config() -> BenchmarkConfig:
    return BenchmarkConfig(
        suite="s", run_id="run1", revision="r1", model="m", task_ids=("t1",), output_dir="/tmp"
    )


def _prov(rev: str = "d1") -> BenchmarkProvenance:
    return BenchmarkProvenance(
        records=(
            ProvenanceRecord("dataset", "ds", rev),
            ProvenanceRecord("model", "mdl", "m1"),
            ProvenanceRecord("engine", "eng", "e1"),
            ProvenanceRecord("environment", "env", "py3.13"),
        )
    )


def test_all_four_provenance_kinds_required() -> None:
    with pytest.raises(ValueError):
        BenchmarkProvenance(records=(ProvenanceRecord("dataset", "d", "1"),))


def test_manifest_sha_stable_and_bound() -> None:
    m1 = RunManifest(config=_config(), provenance=_prov("d1"))
    m2 = RunManifest(config=_config(), provenance=_prov("d2"))
    assert m1.manifest_sha256() == RunManifest(config=_config(), provenance=_prov("d1")).manifest_sha256()
    assert m1.manifest_sha256() != m2.manifest_sha256()


def test_manifest_embeds_existing_schema(tmp_path: Path) -> None:
    m = RunManifest(config=_config(), provenance=_prov())
    payload = m.payload()
    assert payload["schema_version"] == 2
    assert payload["config"]["suite"] == "s"
    assert payload["provenance"]["records"][0]["kind"] == "dataset"


def test_atomic_write(tmp_path: Path) -> None:
    m = RunManifest(config=_config(), provenance=_prov())
    p = tmp_path / "manifest.json"
    m.write_atomic(p)
    m.write_atomic(p)
    data = json.loads(p.read_text())
    assert data["schema_version"] == 2
    assert not list(tmp_path.glob("*.tmp*"))