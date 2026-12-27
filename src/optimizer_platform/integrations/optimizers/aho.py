"""Airbnb Agent Harness Optimizer contract adapter (real CLI NOT_RUN)."""

from optimizer_platform.integrations.optimizers.client import ClientOptimizer


class AHOOptimizer(ClientOptimizer):
    source = "airbnb_aho"
