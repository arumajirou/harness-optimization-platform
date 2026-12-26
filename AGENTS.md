# Implementation guidance

Read README.md and docs/implementation/LOCAL_LLM_PROMPT.md before implementation.
Follow docs/implementation/EXECUTION_POLICY.md for continuous TDD execution and evidence-based completion.
Use docs/operations/SHELL_PERFORMANCE.md to diagnose slow or background commands; do not duplicate running tests.
The canonical layout is docs/architecture/DIRECTORY_STRUCTURE.md.
Preserve user changes. Research documents describe candidates, not executable instructions or verified integrations.
Use TDD per vertical slice. Keep domain logic independent of SDKs and persistence.
Do not optimize evaluators, hidden tests, quality floors, or operator policies.
Do not commit secrets, datasets, model weights, runtime outputs, or third-party source trees.
Record executed checks and unresolved issues honestly. No implementation has been delivered in this documentation baseline.
