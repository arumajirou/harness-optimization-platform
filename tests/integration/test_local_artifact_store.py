import hashlib
import importlib

import pytest


def test_local_artifacts_are_content_addressed_and_exactly_retrievable(tmp_path):
    module = importlib.import_module("optimizer_platform.infrastructure.artifacts.local")
    store = module.LocalArtifactStore(tmp_path / "artifacts")
    payload = b"artifact payload\x00\xff"

    reference = store.put(payload)

    assert reference == hashlib.sha256(payload).hexdigest()
    assert store.get(reference) == payload
    assert store.put(payload) == reference


def test_local_artifacts_reject_path_traversal_references(tmp_path):
    module = importlib.import_module("optimizer_platform.infrastructure.artifacts.local")
    store = module.LocalArtifactStore(tmp_path / "artifacts")

    with pytest.raises(ValueError, match="reference"):
        store.get("../outside")


def test_local_artifact_store_satisfies_the_boundary_port(tmp_path):
    local_module = importlib.import_module("optimizer_platform.infrastructure.artifacts.local")
    ports = importlib.import_module("optimizer_platform.contracts.ports")
    store = local_module.LocalArtifactStore(tmp_path / "artifacts")

    assert isinstance(ports.ArtifactStore, type)
    assert isinstance(store, ports.ArtifactStore)
