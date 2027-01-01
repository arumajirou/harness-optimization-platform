"""Runtime reliability platform (mission: Universal LLM Runtime Reliability & Self-Recovery).

CPU-only core modules: model identity, GPU lease, active-request protection,
recovery state machine, loop guard, boot recovery, config reconciliation,
signal attribution. GPU-bound paths stay behind explicit approval gates.
"""