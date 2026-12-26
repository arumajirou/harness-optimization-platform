"""Pinned candidate registry for the isolated compression audit.

No third-party candidate is enabled for execution here.  A command is added only
after its install/build path, offline behavior, and stdin/stdout contract have
been reviewed; the current entries intentionally remain NOT_RUN/INCONCLUSIVE.
"""

from __future__ import annotations

from optimizer_platform.integrations.context_compression.audit import CandidateSpec


_COMMON_MUST_KEEP = {
    "task_id": b"TASK-123",
    "error": b"ERROR: login failed",
    "traceback": b"Traceback (most recent call last):",
}


def local_executable_specs() -> tuple[CandidateSpec, ...]:
    """Return candidates that may run only from a locally installed binary.

    ``rtk log`` fits the reviewed stdin/stdout contract.  It is executable only
    under the explicit ``--execute`` flag, and the CLI marks it INCONCLUSIVE when
    no ``rtk`` binary is found on PATH.  ``rtk test`` wraps a command instead of
    filtering stdin, so it is intentionally not registered here.
    """

    return (
        CandidateSpec(
            name="rtk-log",
            url="https://github.com/rtk-ai/rtk",
            commit="bfdbcec4153fbd69da7845c66802ebdac757c631",
            license="Apache-2.0 AND BUSL-1.1",
            command=("rtk", "log"),
            must_keep=_COMMON_MUST_KEEP,
            executable=True,
            status="NOT_RUN",
            reason="local rtk binary on PATH; stdin filter contract",
            next_step="Install the pinned rtk build on PATH and run --execute",
        ),
    )


def candidate_specs() -> tuple[CandidateSpec, ...]:
    """Return the eight reviewed source snapshots, all disabled by default."""

    return (
        CandidateSpec(
            name="rtk",
            url="https://github.com/rtk-ai/rtk",
            commit="bfdbcec4153fbd69da7845c66802ebdac757c631",
            license="Apache-2.0 AND BUSL-1.1",
            must_keep=_COMMON_MUST_KEEP,
            status="NOT_RUN",
            reason="Rust binary was not built; command-wrapper and BUSL-1.1 engine inclusion require review",
            next_step="Review the CLI wrapper and license, then add an isolated stdin/stdout adapter",
        ),
        CandidateSpec(
            name="headroom",
            url="https://github.com/headroomlabs-ai/headroom",
            commit="43cfe556b3717d78876c742ef6a031c52b29ff55",
            license="Apache-2.0",
            must_keep=_COMMON_MUST_KEEP,
            status="NOT_RUN",
            reason="Python/maturin dependencies are not installed; its message API needs fixture adaptation",
            next_step="Create a reviewed offline Python environment and a message-based contract test",
        ),
        CandidateSpec(
            name="context-mode",
            url="https://github.com/mksglu/context-mode",
            commit="106312f99e1075497b35e962c95f485ec3b1ade1",
            license="Elastic-2.0",
            must_keep=_COMMON_MUST_KEEP,
            status="INCONCLUSIVE",
            reason="Requires host hooks/MCP and Node >=24.15; it is not a standalone stdin compressor",
            next_step="Use a separate isolated agent fixture; do not enable the existing global hooks",
        ),
        CandidateSpec(
            name="claude-mem",
            url="https://github.com/thedotmack/claude-mem",
            commit="f84429dbf537040e98ea6d906b67a925ec8e444c",
            license="Apache-2.0",
            capability="session_memory",
            status="INCONCLUSIVE",
            reason="Persistent session memory is a different measurement target from tool-output compression",
            next_step="Define a separate persistent-memory fixture and quality contract",
        ),
        CandidateSpec(
            name="billion-context",
            url="https://github.com/ranxianglei/billion-context",
            commit="c0bd4372fac22a8b932b310a60d7ba04bb1e13b3",
            license="MIT",
            capability="model_mediated_compression",
            status="INCONCLUSIVE",
            reason="Real model/proxy integration is immature; no model or external API call is permitted in this run",
            next_step="Review the real-model integration and obtain explicit model/API authorization",
        ),
        CandidateSpec(
            name="tare",
            url="https://github.com/mstuart/tare",
            commit="b4c82db001407c582f41e54c27ba8cf0ecc036ae",
            license="MIT",
            must_keep=_COMMON_MUST_KEEP,
            status="NOT_RUN",
            reason="Rust binary was not built; the reviewed stdin command contract is not enabled yet",
            next_step="Build with an isolated CARGO_TARGET_DIR and run the local CLI contract test",
        ),
        CandidateSpec(
            name="context-compress",
            url="https://github.com/Open330/context-compress",
            commit="59fae35a7b383876a34f84090f6da978e230795a",
            license="MIT",
            must_keep=_COMMON_MUST_KEEP,
            status="NOT_RUN",
            reason="TypeScript dependencies/build are not installed; filter/wrap offline behavior is unverified",
            next_step="Build in a temporary prefix and verify conservative/offline filter behavior before execution",
        ),
        CandidateSpec(
            name="lclm",
            url="https://github.com/LeonLixyz/LCLM",
            commit="45de65087d910c7d6e5e478e0930a716c34d4d10",
            license="NOASSERTION",
            capability="latent_model_compression",
            status="INCONCLUSIVE",
            reason="Root LICENSE is absent; model checkpoints, GPU, and external datasets are required",
            next_step="Confirm licensing and model requirements before any execution or download",
        ),
    )
