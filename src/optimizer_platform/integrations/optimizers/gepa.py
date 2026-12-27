"""GEPA optimizer contract adapter (real SDK NOT_RUN)."""

from optimizer_platform.integrations.optimizers.client import ClientOptimizer


class GEPAOptimizer(ClientOptimizer):
    source = "gepa"
