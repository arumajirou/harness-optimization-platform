"""Strands Evals optimizer contract adapter (real SDK/CLI NOT_RUN)."""

from optimizer_platform.integrations.optimizers.client import ClientOptimizer


class StrandsEvalsOptimizer(ClientOptimizer):
    source = "strands_evals"
