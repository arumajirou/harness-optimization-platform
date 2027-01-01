# C4_ARCHITECTURE (UTEP v1.0)

Status: DESIGN_ONLY. Mermaid diagrams; validated by validation/validate_package.py (block presence + ID references only — Mermaid rendering not machine-checked in this environment; marked as limitation).

## Level 1 — System context

```mermaid
flowchart TB
  OP[OpenCode agent] --> UTEP
  HM[Hermes agent] --> UTEP
  CX[Codex agent] --> UTEP
  UTEP[UTEP platform] --> TOOLS[Installed CLI tools: rg, fd, pytest, cargo, rtk, trs, ...]
  UTEP --> FS[(Evidence + registry store)]
  OPT[Optimizer platform H01-H16] -.-> UTEP
```

## Level 2 — Containers

```mermaid
flowchart TB
  AD[Agent adapters] --> API[Loopback API / CLI]
  API --> RT[Router]
  RT --> POL[Policy engine + approvals]
  POL --> SUP[Supervisor: process groups]
  SUP --> EV[Evidence writer: hash chain]
  RT --> REG[(Registry)]
  SUP --> CACHE[(Cache index)]
  EV --> BM[Benchmark harness + independent verifier]
```

## Level 3 — Execution component (key states)

```mermaid
stateDiagram-v2
  [*] --> submitted
  submitted --> policy_checked
  submitted --> policy_denied
  policy_checked --> approval_blocked
  policy_checked --> spawned
  spawned --> running
  running --> finished
  running --> timeout
  timeout --> running: retry within budget
  timeout --> [*]
  finished --> recorded
  recorded --> [*]
  policy_denied --> [*]
  approval_blocked --> [*]
```

## Level 4 — code boundaries

Domain modules must not import infrastructure/integrations; enforced by import-linter-class contract test (repo pattern).