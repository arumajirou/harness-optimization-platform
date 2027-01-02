"""B02/B03 controls: adapter contracts + result normalization (local, no live deps)."""
from __future__ import annotations

import pytest

from optimizer_platform.contracts.benchmark import (
    ADAPTER_CATALOG,
    normalize_adapter_payload,
)


def test_catalog_covers_required_adapters() -> None:
    names = {s.name for s in ADAPTER_CATALOG}
    assert {"evalscope", "aiperf", "inspect_ai", "harbor", "evalplus", "bfcl", "ruler", "helmet"} <= names
    assert len(names) == len(ADAPTER_CATALOG)


def test_adapters_not_claimed_justified_without_investigation() -> None:
    for spec in ADAPTER_CATALOG:
        assert spec.live_required is True
        assert spec.status in {"INVESTIGATION_REQUIRED", "JUSTIFIED"}
        assert spec.offline_supported is False


def test_normalize_rejects_missing_provenance() -> None:
    with pytest.raises(ValueError):
        normalize_adapter_payload({"metrics": {"acc": 0.5}})


def test_normalize_accepts_complete_payload() -> None:
    out = normalize_adapter_payload(
        {
            "provenance": {
                "dataset": {"name": "d", "revision": "1"},
                "model": {"name": "m", "revision": "2"},
                "engine": {"name": "e", "revision": "3"},
                "environment": {"name": "env", "revision": "4"},
            },
            "metrics": {"acc": 0.5, "tokens": 100},
        }
    )
    assert out["metrics"]["acc"] == 0.5
    assert out["provenance"]["dataset"]["revision"] == "1"