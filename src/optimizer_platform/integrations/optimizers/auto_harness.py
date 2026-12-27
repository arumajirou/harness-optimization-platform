"""AutoHarness optimizer contract adapter (repository/API NOT_RUN)."""

from optimizer_platform.integrations.optimizers.client import ClientOptimizer


class AutoHarnessOptimizer(ClientOptimizer):
    source = "auto_harness"
