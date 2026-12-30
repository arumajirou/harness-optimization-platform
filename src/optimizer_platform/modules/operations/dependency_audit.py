"""F07 (Issue #20): offline dependency/license audit boundary (pure domain).

SDK-, DB-, and network-independent: lock data (as loaded by ``tomllib``),
the SBOM, and the audit fixture are plain mappings; results are frozen
dataclasses.  Version matching is exact-version based — there is no range
parser and no advisory fetch.  A missing or expired audit database yields
``UNDETERMINED``; it is never reported as PASS or FAIL.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

SCHEMA_VERSION = 1

_UNDETERMINED = "UNDETERMINED"
_DETERMINED = "DETERMINED"
_CONFIRMED = "CONFIRMED"
_UNCONFIRMED = "UNCONFIRMED"
_RESTRICTED = "RESTRICTED"


@dataclass(frozen=True)
class AuditFinding:
    """One simulated advisory matched against the SBOM."""

    entry_id: str
    package: str
    version: str
    severity: str
    summary: str


@dataclass(frozen=True)
class AuditResult:
    """Verdict of one SBOM audit run.  UNDETERMINED never means PASS."""

    status: str
    reason: str
    db_id: str | None
    db_expires_at: str | None
    findings: tuple[AuditFinding, ...]


@dataclass(frozen=True)
class LicenseFinding:
    """Licence status of one SBOM package against recorded determinations."""

    package: str
    status: str
    license: str | None


def _source_label(source: Any) -> str:
    if isinstance(source, Mapping):
        registry = source.get("registry")
        if isinstance(registry, str) and registry:
            return f"registry:{registry}"
        return "unknown"
    return "unknown"


def sbom_from_lock(lock: Mapping[str, Any], lock_digest: str) -> dict[str, Any]:
    """Resolve every extra of the root project into an offline SBOM mapping.

    ``lock`` is the parsed ``uv.lock`` structure.  Per-extra membership is the
    transitive closure over the lock's dependency edges from the root
    ``requires-dist`` entries carrying that extra's marker (the universal
    closure: marker-conditional edges are included, never interpreter-filtered).
    The lock carries no licence data, so SBOM entries hold name/version/source
    only; licences come from recorded determinations, not from the lock.
    """

    packages: dict[str, Mapping[str, Any]] = {}
    for entry in lock.get("package", []):
        name = entry.get("name")
        if isinstance(name, str) and name:
            packages[name] = entry
    root = packages.get("optimizer-platform")
    if root is None:
        raise ValueError("lock does not contain the optimizer-platform root package")
    metadata = root.get("metadata", {})
    requires_dist = metadata.get("requires-dist", [])
    provides_extras = metadata.get("provides-extras", [])
    if not isinstance(requires_dist, list) or not isinstance(provides_extras, list):
        raise ValueError("lock root metadata is malformed")  # noqa: TRY004

    def seeds(extra: str | None) -> list[str]:
        wanted: list[str] = []
        for requirement in requires_dist:
            if not isinstance(requirement, Mapping):
                raise ValueError("lock requires-dist entry is malformed")  # noqa: TRY004
            name = requirement.get("name")
            marker = requirement.get("marker", "")
            if extra is None:
                if "extra ==" not in marker:
                    wanted.append(str(name))
            elif f"extra == '{extra}'" in marker:
                wanted.append(str(name))
        return wanted

    def closure(names: Iterable[str]) -> list[dict[str, str]]:
        seen: set[str] = set()
        queue = list(names)
        while queue:
            name = queue.pop(0)
            if name in seen:
                continue
            seen.add(name)
            package = packages.get(name)
            if package is None:
                continue  # honest skip: the lock does not resolve this edge
            for dependency in package.get("dependencies", []):
                if isinstance(dependency, Mapping) and isinstance(
                    dependency.get("name"), str
                ):
                    queue.append(dependency["name"])
        reported: list[dict[str, str]] = []
        for name in sorted(seen):
            package = packages[name]
            reported.append(
                {
                    "name": name,
                    "version": str(package.get("version", "")),
                    "source": _source_label(package.get("source")),
                }
            )
        return reported

    return {
        "schema_version": SCHEMA_VERSION,
        "lock_digest": lock_digest,
        "base": closure(seeds(None)),
        "extras": {str(extra): closure(seeds(extra)) for extra in provides_extras},
    }


def sbom_entries(sbom: Mapping[str, Any]) -> tuple[Mapping[str, Any], ...]:
    """Every SBOM entry across base and all extras, in stable order."""

    entries: list[Mapping[str, Any]] = [
        entry
        for entry in sbom.get("base", [])
        if isinstance(entry, Mapping) and isinstance(entry.get("name"), str)
    ]
    for extra_packages in sbom.get("extras", {}).values():
        entries.extend(
            entry
            for entry in extra_packages
            if isinstance(entry, Mapping) and isinstance(entry.get("name"), str)
        )
    return tuple(entries)


def sbom_package_names(sbom: Mapping[str, Any]) -> frozenset[str]:
    """Union of every package name reported across base and all extras."""

    return frozenset(str(entry["name"]) for entry in sbom_entries(sbom))


def _validate_audit_db(audit_db: Mapping[str, Any]) -> None:
    for key in ("db_id", "generated_at", "expires_at"):
        if not isinstance(audit_db.get(key), str) or not audit_db[key]:
            raise ValueError(f"audit db field is required: {key}")
    entries = audit_db.get("entries")
    if not isinstance(entries, list):
        raise ValueError("audit db entries must be a list")  # noqa: TRY004
    for entry in entries:
        if not isinstance(entry, Mapping):
            raise ValueError("audit db entry is malformed")  # noqa: TRY004
        for key in ("id", "package", "severity", "summary"):
            if not isinstance(entry.get(key), str) or not entry[key]:
                raise ValueError(f"audit db entry field is required: {key}")
        versions = entry.get("versions")
        if not isinstance(versions, list) or not all(
            isinstance(v, str) for v in versions
        ):
            raise ValueError("audit db entry versions must be a list of strings")


def audit_sbom(
    sbom: Mapping[str, Any], audit_db: Mapping[str, Any] | None, *, now: str
) -> AuditResult:
    """Match the fixture audit DB against the SBOM with an injected clock.

    A missing database, a missing expiry, or an expiry before ``now`` (ISO
    dates compare lexicographically) yields ``UNDETERMINED`` — never PASS.
    """

    if audit_db is None:
        return AuditResult(_UNDETERMINED, "audit db missing", None, None, ())
    _validate_audit_db(audit_db)
    expires_at = str(audit_db["expires_at"])
    if not now or now > expires_at:
        return AuditResult(
            _UNDETERMINED, "audit db expired", str(audit_db["db_id"]), expires_at, ()
        )

    sbom_versions: dict[str, str] = {
        str(entry["name"]): str(entry.get("version", ""))
        for entry in sbom_entries(sbom)
    }

    findings: list[AuditFinding] = []
    for entry in audit_db["entries"]:
        version = sbom_versions.get(str(entry["package"]))
        if version is not None and version in entry["versions"]:
            findings.append(
                AuditFinding(
                    entry_id=str(entry["id"]),
                    package=str(entry["package"]),
                    version=version,
                    severity=str(entry["severity"]),
                    summary=str(entry["summary"]),
                )
            )
    findings.sort(key=lambda finding: (finding.entry_id, finding.package))
    return AuditResult(
        _DETERMINED,
        "",
        str(audit_db["db_id"]),
        expires_at,
        tuple(findings),
    )


def license_audit(
    package_names: Iterable[str],
    determinations: Mapping[str, str],
    *,
    restricted: Iterable[str] = (),
) -> tuple[LicenseFinding, ...]:
    """Report CONFIRMED / UNCONFIRMED / RESTRICTED per package, honestly.

    Packages without a recorded determination stay ``UNCONFIRMED`` (the lock
    carries no licence data and no allow-list is defined in this repo yet);
    they are never fabricated as confirmed.  ``restricted`` is injected by
    callers that maintain an explicit restricted-licence list; the default is
    empty, so nothing is banned by default.
    """

    restricted_set = set(restricted)
    findings: list[LicenseFinding] = []
    for name in sorted(package_names):
        licence = determinations.get(name)
        if licence is not None and licence in restricted_set:
            findings.append(LicenseFinding(name, _RESTRICTED, licence))
        elif licence is not None:
            findings.append(LicenseFinding(name, _CONFIRMED, licence))
        else:
            findings.append(LicenseFinding(name, _UNCONFIRMED, None))
    return tuple(findings)
