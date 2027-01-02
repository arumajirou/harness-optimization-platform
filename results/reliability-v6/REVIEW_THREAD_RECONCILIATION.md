# Review-thread reconciliation — PR #67 (TASK 3)

All 4 threads are from `chatgpt-codex-connector`, all `isOutdated: true`, all
left **UNRESOLVED** — resolution belongs to the reviewer, not to us.
Verified against current code on tree `79ceee1735e331ccf3c1713f2cf9dffee8ed7763`.

## Thread 1 — supervisor.py (P1): drain subprocess output while waiting

- **Original point:** a task command writing > pipe buffer blocks because pipes are
  unread during `proc.wait()`; a successful 1 MiB printer times out → spurious retry/isolation.
- **Code:** `src/optimizer_platform/modules/operations/supervisor.py:388-421` — bounded
  pump threads on both fds, memory cap enforced DURING the run, `killpg` on cap
  exceeded and on timeout, `t.join(timeout=5)`.
- **Fix status:** ADDRESSED (R04).
- **Evidence:** `test_audit_v5.py` pump/drain tests GREEN; judge audit item 3/9 PASS.
- **Recurrence risk:** low; cap path is covered by a dedicated test.

## Thread 2 — writer_lock.py (P1): terminate surviving descendants before release

- **Original point:** descendant ignoring SIGTERM survives `_terminate_group()`; lock
  released with live descendant (reproduced: exit 124 + released lock + live descendant).
- **Code:** `scripts/quality/writer_lock.py:52-100,135` — `_count_group`,
  `_terminate_group` with SIGKILL escalation (`:83`), persisted quarantine
  (`_mark_quarantined`, `:89-100`); quarantined lock never reclaimed on pid alone (`:135`).
- **Fix status:** ADDRESSED (R03/F03).
- **Evidence:** writer_lock quarantine tests GREEN; judge item 7 security PASS.
- **Recurrence risk:** low-medium; zombie-group counting is best-effort by nature
  (judge item 9 notes "best-effort edge only").

## Thread 3 — goal_run.py (P1): check ledger authorization before dispatching

- **Original point:** with a ledger supplied but no/expired approval, `send(prompt)`
  still runs before authorization check; the agent turn executes before ASK_PERMISSION.
- **Code:** `src/optimizer_platform/modules/operations/goal_run.py:174-194` —
  approval check runs BEFORE `send()`; unapproved/expired/scope/sha mismatch never
  reaches transport (send call count 0); `requires_approval` refused without ledger;
  read-only explicitly exempt.
- **Fix status:** ADDRESSED (R01/F01).
- **Evidence:** goal_run ledger tests GREEN (send-count assertions); judge item 3 PASS.
- **Recurrence risk:** low; ordering is asserted by call-count tests.

## Thread 4 — goal_checkpoint.py (P2): rebind executable criteria on load

- **Original point:** every loaded criterion replaced with a callback returning
  `False` forever; restored goal can never complete via `drive()`.
- **Code:** `src/optimizer_platform/modules/operations/goal_checkpoint.py:8,38-86` —
  `CriterionRegistry` rebinds saved names to executable checks from a validated
  manifest; without a registry the loader stays fail-closed.
- **Fix status:** ADDRESSED (R02/F02).
- **Evidence:** goal_checkpoint rebind tests GREEN; judge item 3 PASS.
- **Recurrence risk:** low; fail-closed default when no registry is supplied.
