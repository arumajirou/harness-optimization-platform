# ROLLBACK_PLAN — Runtime Reliability Platform

## Current state

This branch has not changed production services, settings, databases, models,
GPU state, or client configuration. No production rollback is required. The
current F18/F23 work is library code and tests.

## Preserve-first recovery

1. Keep the feature branch, PR, and worktree intact while reviewing or
   reverting this implementation. Record the branch HEAD, worktree diff, and
   evidence hashes before any cleanup.
2. If a source rollback is needed, create an ordinary revert commit on this
   feature branch after review. Do not reset or force-push shared history.
3. If the PR should be withdrawn, close the existing PR while retaining the
   remote branch and local worktree for recovery.
4. Remote branch deletion and worktree removal discard recovery points. They
   are separate destructive actions and require explicit authorization after
   an external backup has been verified. They are not part of this plan's
   default rollback.

## Production changes

No production change is authorized by this document. If a later approved
deployment applies a configuration candidate, restore only the recorded
backup after checking its expected SHA-256. The 90-runtime-recovery drop-in
was an existing separate asset and must not be changed as part of this
branch's rollback. After any separately approved recovery, readiness still
requires health and load confirmation; health alone is insufficient.
