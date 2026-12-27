"""Google Harness² optimizer contract adapter (real CLI NOT_RUN)."""

from optimizer_platform.integrations.optimizers.client import ClientOptimizer


class Harness2Optimizer(ClientOptimizer):
    source = "harness2"
