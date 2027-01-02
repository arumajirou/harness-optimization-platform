"""Campaign v5 §11: integrated CPU failure-injection scenarios."""

from optimizer_platform.modules.injection_scenarios.scenarios import (
    SCENARIOS,
    ScenarioResult,
    run_all,
    run_scenario,
)

__all__ = ["SCENARIOS", "ScenarioResult", "run_all", "run_scenario"]
