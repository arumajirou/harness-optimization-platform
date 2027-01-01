"""Model Identity Normalization (Phase 8 Step A).

Three-tier identity (audit phase7/MODEL_IDENTITY_THREE_LAYER.md):
- Tier 1 Physical/Weight Identity: distinct weights files stay distinct (32/3/4).
- Tier 2 Logical Model Identity: Tier 1 + adapter set (weight composition).
- Tier 3 Runtime Configuration Identity: Tier 2 + ctx/kv/engine/launch params.

Alias mapping forbids cross-tier1 aliases; compatibility validation never
merges different weights and never guesses unknown compatibility.
Domain logic only: no SDK, DB, GPU, network dependencies.
"""