# Authenticated evidence manifests

## Format and signer boundary

`evidence.sign_manifest` writes a canonical JSON manifest and a detached
`.sig` JSON envelope. The manifest contains a format version, monotonically
increasing sequence, key ID, sorted artifact paths, and SHA-256 digests. The
Ed25519 signature covers a domain separator plus the exact canonical manifest
bytes. Signature and manifest serialization must be canonical; verification
rejects noncanonical or malformed data.

The signing function accepts an `Ed25519PrivateKey` object and never writes
private key material. Production signing keys belong in an external signer or
protected secret store. Tests generate ephemeral keys in memory.

## External trust and anti-rollback state

`EvidenceTrustStore` is supplied by the verifier and contains raw Ed25519
public keys keyed by stable key ID plus revoked key IDs. It must be loaded from
an independently protected location. Rotation adds a new key ID before use;
revocation removes trust in the compromised ID. A verifier rejects unknown or
revoked IDs, wrong keys, missing signatures, invalid signatures, and malformed
manifests.

The verifier accepts an external `minimum_sequence` high-water mark and an
`expected_entries` inventory. These values must live outside the evidence
directory and be updated by an independent, durable control plane. A valid
signature authenticates what the signer signed; it cannot prove that the
signer included every expected artifact or that a signed manifest is newest
without those external values. The caller must advance the high-water mark
only after accepting a newer signed manifest. Older replay is rejected.

## Backward compatibility

`verify_manifest` and `SHA256SUMS` remain available for legacy integrity
checking. They detect content changes relative to the listed hashes but do
not authenticate the manifest, detect a jointly rewritten manifest and
artifact, or prove that a valid subset is complete. Callers that require
authenticity must call `verify_authenticated_manifest` with an external trust
store. That function never falls back to unsigned SHA256 verification.

## Verification and current boundary

`tests/unit/modules/test_runtime_evidence_auth.py` uses only ephemeral keys
and covers modified evidence, manifest and signature, wrong key, missing
signature and artifact, removed entries, independent inventory omissions,
replay, untrusted key, revoked key, and unsigned input in authenticated mode.
No production key, trust-store provisioning, or durable external inventory is
included in this repository. The authenticated verifier is implemented and
tested; end-to-end production evidence authentication remains blocked until
those external trust services are provisioned.
