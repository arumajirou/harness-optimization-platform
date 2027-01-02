from __future__ import annotations

import base64
import json

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from optimizer_platform.modules.runtime_reliability.evidence import (
    EvidenceTrustStore,
    sign_manifest,
    verify_authenticated_manifest,
)


def _private_key() -> Ed25519PrivateKey:
    return Ed25519PrivateKey.generate()


def _public_bytes(key: Ed25519PrivateKey) -> bytes:
    return key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )


def _signed(tmp_path, key=None, sequence=1):
    artifact = tmp_path / "report.json"
    artifact.write_text('{"result":"ok"}', encoding="utf-8")
    key = key or _private_key()
    manifest = tmp_path / "manifest.json"
    signature = tmp_path / "manifest.json.sig"
    sign_manifest([artifact], manifest, key, key_id="ops-2027-a", sequence=sequence)
    trust = EvidenceTrustStore({"ops-2027-a": _public_bytes(key)})
    return artifact, manifest, signature, key, trust


def test_ed25519_manifest_verifies_with_external_trust_anchor(tmp_path):
    _artifact, manifest, signature, _, trust = _signed(tmp_path)
    assert signature.exists()
    assert verify_authenticated_manifest(
        manifest, trust, expected_entries={"report.json"}, minimum_sequence=1
    ) == []


def test_modified_evidence_is_rejected(tmp_path):
    artifact, manifest, _, _, trust = _signed(tmp_path)
    artifact.write_text("modified", encoding="utf-8")
    assert any("tampered: report.json" in item for item in verify_authenticated_manifest(manifest, trust))


def test_modified_manifest_is_rejected(tmp_path):
    _, manifest, _, _, trust = _signed(tmp_path)
    manifest.write_bytes(manifest.read_bytes().replace(b'"sequence":1', b'"sequence":2'))
    assert any("signature-invalid" in item for item in verify_authenticated_manifest(manifest, trust))


def test_modified_signature_is_rejected(tmp_path):
    _, _, signature, _, trust = _signed(tmp_path)
    envelope = json.loads(signature.read_text(encoding="utf-8"))
    raw = bytearray(base64.b64decode(envelope["signature"]))
    raw[0] ^= 1
    envelope["signature"] = base64.b64encode(raw).decode("ascii")
    signature.write_text(json.dumps(envelope, sort_keys=True, separators=(",", ":")), encoding="utf-8")
    assert any("signature-invalid" in item for item in verify_authenticated_manifest(tmp_path / "manifest.json", trust))


def test_wrong_public_key_is_rejected(tmp_path):
    _, manifest, _, _, _ = _signed(tmp_path)
    wrong = _private_key()
    trust = EvidenceTrustStore({"ops-2027-a": _public_bytes(wrong)})
    assert any("signature-invalid" in item for item in verify_authenticated_manifest(manifest, trust))


def test_missing_signature_is_rejected(tmp_path):
    _, manifest, signature, _, trust = _signed(tmp_path)
    signature.unlink()
    assert any("missing-signature" in item for item in verify_authenticated_manifest(manifest, trust))


def test_missing_artifact_is_rejected(tmp_path):
    artifact, manifest, _, _, trust = _signed(tmp_path)
    artifact.unlink()
    assert any("missing: report.json" in item for item in verify_authenticated_manifest(manifest, trust))


def test_removed_signed_entry_is_rejected(tmp_path):
    _, manifest, _, _, trust = _signed(tmp_path)
    body = json.loads(manifest.read_text(encoding="utf-8"))
    body["entries"] = []
    manifest.write_text(json.dumps(body, sort_keys=True, separators=(",", ":")), encoding="utf-8")
    assert any("signature-invalid" in item for item in verify_authenticated_manifest(manifest, trust))


def test_independent_inventory_detects_omission_from_signed_manifest(tmp_path):
    artifact, manifest, _, key, trust = _signed(tmp_path)
    second = tmp_path / "second.json"
    second.write_text("{}", encoding="utf-8")
    sign_manifest([artifact], manifest, key, key_id="ops-2027-a", sequence=2)
    assert any("inventory-missing: second.json" in item for item in verify_authenticated_manifest(
        manifest, trust, expected_entries={"report.json", "second.json"}
    ))


def test_replayed_older_manifest_is_rejected_by_external_high_water_mark(tmp_path):
    _, manifest, _, key, trust = _signed(tmp_path, sequence=1)
    old_manifest = manifest.read_bytes()
    sign_manifest([tmp_path / "report.json"], manifest, key, key_id="ops-2027-a", sequence=2)
    sign_manifest([tmp_path / "report.json"], manifest, key, key_id="ops-2027-a", sequence=1)
    manifest.write_bytes(old_manifest)
    assert any("rollback:" in item for item in verify_authenticated_manifest(manifest, trust, minimum_sequence=2))


def test_untrusted_and_revoked_keys_are_rejected(tmp_path):
    _, manifest, _, _, _ = _signed(tmp_path)
    untrusted = EvidenceTrustStore({})
    revoked = EvidenceTrustStore({"ops-2027-a": _public_bytes(_private_key())}, revoked_key_ids={"ops-2027-a"})
    assert any("untrusted-key" in item for item in verify_authenticated_manifest(manifest, untrusted))
    assert any("revoked-key" in item for item in verify_authenticated_manifest(manifest, revoked))


def test_key_rotation_accepts_new_key_and_preserves_explicit_revocation(tmp_path):
    artifact = tmp_path / "report.json"
    artifact.write_text("ok", encoding="utf-8")
    old_key = _private_key()
    new_key = _private_key()
    manifest = tmp_path / "manifest.json"
    sign_manifest([artifact], manifest, old_key, key_id="ops-old", sequence=1)
    old_manifest = manifest.read_bytes()
    old_signature = (tmp_path / "manifest.json.sig").read_bytes()
    sign_manifest([artifact], manifest, new_key, key_id="ops-new", sequence=2)
    rotated = EvidenceTrustStore({"ops-old": _public_bytes(old_key), "ops-new": _public_bytes(new_key)})
    assert verify_authenticated_manifest(manifest, rotated, minimum_sequence=2) == []
    assert verify_authenticated_manifest(manifest, EvidenceTrustStore(
        {"ops-new": _public_bytes(new_key)}, revoked_key_ids=frozenset({"ops-old"})
    ), minimum_sequence=2) == []
    manifest.write_bytes(old_manifest)
    (tmp_path / "manifest.json.sig").write_bytes(old_signature)
    assert any("revoked-key" in item for item in verify_authenticated_manifest(
        manifest,
        EvidenceTrustStore(
            {"ops-old": _public_bytes(old_key), "ops-new": _public_bytes(new_key)},
            revoked_key_ids=frozenset({"ops-old"}),
        ),
        minimum_sequence=1,
    ))


def test_authenticated_mode_never_falls_back_to_legacy_manifest(tmp_path):
    artifact = tmp_path / "report.json"
    artifact.write_text("ok", encoding="utf-8")
    manifest = tmp_path / "manifest.json"
    manifest.write_text("0" * 64 + "  report.json\n", encoding="utf-8")
    assert any("missing-signature" in item for item in verify_authenticated_manifest(
        manifest, EvidenceTrustStore({"ops-2027-a": _public_bytes(_private_key())})
    ))
