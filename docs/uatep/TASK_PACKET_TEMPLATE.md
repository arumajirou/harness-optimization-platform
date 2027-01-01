# TASK_PACKET_TEMPLATE (UTEP v1.0)

Schema: `schemas/task-packet.schema.json`. Copy this template per task; every field required (mission §13).

```markdown
# Task Packet UTEP-T-<NN>: <title>

- task_id: UTEP-T-<NN>
- phase: <0-13>
- status: NOT_RUN | IN_PROGRESS | BLOCKED | DONE
- requirement_ids: [UTEP-R-..., UTEP-R-...]
- domain_references: DOMAIN_MODEL.md#<aggregate>, BOUNDED_CONTEXTS.md#<context>
- architecture_references: SYSTEM_ARCHITECTURE.md#<component>, API_SPECIFICATION.md#<endpoint>, CLI_SPECIFICATION.md#<command>
- implementation_scope: <what changes; what must not change>
- test_requirements: <RED evidence plan; negative controls; regression>
- acceptance_criteria: <measurable; ties to ACCEPTANCE_MATRIX.csv row>
- dependencies: [UTEP-T-...]
- security_classification: <standard | privileged | correctness-critical>
- evidence_requirements: <evidence paths; hashes>
- estimated_effort: <S|M|L>
- risks: [UTEP-RISK-...]
- exit_condition: <executable evidence that completes the task>
- notes: <assumptions; uncertainty markers>
```

Rules: status DONE requires linked evidence paths that exist and validate; BLOCKED requires a RISK_REGISTER entry and independent-work continuation note; no task is closed on documentation alone when it is an implementation task.