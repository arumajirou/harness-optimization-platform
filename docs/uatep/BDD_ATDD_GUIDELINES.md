# BDD_ATDD_GUIDELINES (UTEP v1.0)

Status: DESIGN_ONLY.

## BDD

- Scenario source: PRD personas. Given/When/Then scenarios are written from operator/security/maintainer viewpoints, e.g.:
  - Given a registry snapshot, when the router selects for `text_search`, then `rg` is chosen and a DecisionTrace exists (UTEP-R-RT-01).
  - Given a denied policy, when execute is called, then exit 2 + PolicyVerdict evidence, no spawn (UTEP-R-EX-01).
- Scenarios live with tests in implementation (pytest-bdd optional; plain pytest given/when/then helpers preferred to avoid new deps — dependency installs need approval).

## ATDD

- Acceptance tests are written before implementation per vertical slice (repo TDD rule).
- Each ACCEPTANCE_MATRIX.csv row names the acceptance test file (implementation phase) and evidence path convention.
- Independent acceptance: a different actor (or clean re-run) executes acceptance; author self-attestation is not acceptance.

Limitation: no BDD framework dependency is added in this documentation mission; guidelines only.