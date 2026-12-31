"""E1 canonical execution envelope — contract tests (RED first).

The envelope is the single validated record connecting an executed command to
its raw and transformed outputs, transformation provenance, and retrieval
references.  Invariants (docs/... TERMINAL_OUTPUT_CONTRACT scope):

* exit code / signal / timeout status survive every transformation untouched;
* raw and transformed outputs stay logically separate (raw is referenced, not
  replaced);
* every transformation appends provenance (hook identity + revision + input
  and output digests) and is idempotent: re-recording the same transformation
  for the same input digest is a no-op, never a double compression;
* validation rejects missing identities, digest mismatches, and token/byte
  accounting that was never measured (None, not 0).
"""

from __future__ import annotations

import pytest

from optimizer_platform.integrations.context_compression.envelope import (
    EnvelopeError,
    ExecutionEnvelope,
    TransformationRecord,
)


def _base(**overrides):
    fields = {
        "run_id": "run-0001",
        "original_command": ("git", "status", "--short"),
        "executed_command": ("git", "status", "--short"),
        "cwd_identity": "/repo",
        "exit_code": 0,
        "signal": None,
        "timed_out": False,
        "duration_s": 0.5,
        "stdout": b"M src/a.py\n",
        "stderr": b"",
    }
    fields.update(overrides)
    return ExecutionEnvelope(**fields)


def test_envelope_preserves_exit_code_and_signal():
    env = _base(exit_code=128, signal=None, timed_out=False)
    assert env.exit_code == 128
    env2 = _base(exit_code=None, signal=9, timed_out=False)
    assert env2.signal == 9 and env2.exit_code is None


def test_transformation_provenance_appended_with_digests():
    env = _base()
    rec = env.record_transformation(
        hook="rtk-rewrite",
        revision="53db0fe8",
        transformed=b"M src/a.py (1 file)\n",
        output_type="git-status-compact",
    )
    assert isinstance(rec, TransformationRecord)
    assert rec.hook == "rtk-rewrite"
    assert rec.input_sha256 == env.raw_stdout_sha256()
    assert len(env.transformation_history) == 1
    assert env.transformed_stdout() == b"M src/a.py (1 file)\n"
    # raw stays logically separate and untouched
    assert env.stdout == b"M src/a.py\n"
    assert env.raw_stdout_sha256() == rec.input_sha256


def test_idempotent_same_transformation_is_noop():
    env = _base()
    first = env.record_transformation("rtk-rewrite", "r1", b"X\n", "t")
    second = env.record_transformation("rtk-rewrite", "r1", b"X\n", "t")
    assert second is first or second.duplicate is True
    assert len([r for r in env.transformation_history if not r.duplicate]) == 1


def test_different_transformation_chained():
    env = _base()
    env.record_transformation("rtk-rewrite", "r1", b"X\n", "t")
    env.record_transformation("context-guard", "r2", b"X (reduced)\n", "t2")
    assert [r.hook for r in env.transformation_history] == ["rtk-rewrite", "context-guard"]
    assert env.transformation_history[1].input_sha256 == env.transformation_history[0].output_sha256


def test_validation_rejects_missing_run_id():
    with pytest.raises(EnvelopeError):
        _base(run_id="")


def test_validation_rejects_unmeasured_token_counts_as_zero():
    # token counts were never measured -> must stay None; forcing 0 is rejected
    env = _base()
    with pytest.raises(EnvelopeError):
        env.set_token_counts(original_tokens=0, transformed_tokens=None)
    env.set_token_counts(original_tokens=120, transformed_tokens=30)
    assert env.original_tokens == 120


def test_transformed_bytes_must_match_actual():
    env = _base()
    env.record_transformation("h", "r", b"abc\n", "t")
    with pytest.raises(EnvelopeError):
        env.validate(transformed_bytes=999)
    env.validate(transformed_bytes=4)


def test_roundtrip_lossless_core_fields():
    env = _base(exit_code=3, stderr=b"E: warn\n")
    env.record_transformation("h", "r", b"M src/a.py\n", "t")
    data = env.to_dict()
    revived = ExecutionEnvelope.from_dict(data)
    assert revived.exit_code == 3
    assert revived.stderr == b"E: warn\n"
    assert revived.transformed_stdout() == b"M src/a.py\n"
    assert revived.to_dict()["run_id"] == "run-0001"


def test_shell_string_command_rejected():
    # argv-only identity: a raw shell string is not a command identity
    with pytest.raises(EnvelopeError):
        _base(original_command="git status --short; rm -rf /")  # type: ignore[arg-type]
    with pytest.raises(EnvelopeError):
        _base(original_command=("git", "status; rm"))  # type: ignore[arg-type]