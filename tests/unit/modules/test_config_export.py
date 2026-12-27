from __future__ import annotations

import pytest

from optimizer_platform.contracts.candidate import (
    CandidateVersion,
    export_candidate_config,
    import_candidate_config,
)


def test_complete_config_export_import_preserves_hash() -> None:
    original = CandidateVersion(
        config={
            "model_ref": "m",
            "task_decomposition": {"max_subtasks": 2, "order": [1, 0]},
        }
    )

    exported = export_candidate_config(original)
    restored = import_candidate_config(exported)

    assert restored.hash == original.hash
    assert restored.to_payload() == original.to_payload()
    with pytest.raises(ValueError, match="hash"):
        import_candidate_config(exported, expected_hash="0" * 64)
