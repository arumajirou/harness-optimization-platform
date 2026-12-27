"""Cisco FAPO optimizer contract adapter (real CLI NOT_RUN)."""

from optimizer_platform.integrations.optimizers.client import ClientOptimizer


class CiscoFAPOOptimizer(ClientOptimizer):
    source = "cisco_fapo"
