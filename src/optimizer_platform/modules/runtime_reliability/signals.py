"""C7 — Signal Attribution: parse systemd journal records of signals sent on
client request. The journal does not record the D-Bus requester; we never
guess it (limitation is recorded explicitly)."""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

_LINE = re.compile(
    r"(?P<unit>[\w.@-]+): Sent signal (?P<signal>\w+) to main process "
    r"(?P<pid>\d+) \((?P<exe>[^)]+)\) on client request"
)

_LIMITATION = (
    "journal does not record the requesting D-Bus client; retroactive "
    "attribution requires auditd rules (separate candidate, not applied)"
)
_TIMESTAMP = re.compile(r"^(?P<timestamp>[^ ]+\s+\d{1,2}\s+\d{2}:\d{2}:\d{2})")


class SignalParseError(ValueError):
    pass


@dataclass(frozen=True)
class SignalRecord:
    signal: str
    pid: int
    unit: str
    executable: str
    attribution: str
    requester: str | None
    limitation: str
    timestamp: str | None = None


def attribute_signals(
    lines: list[str],
    unparsed_sink: Callable[[str], None] | None = None,
) -> list[SignalRecord]:
    records: list[SignalRecord] = []
    for line in lines:
        m = _LINE.search(line)
        if not m:
            if "Sent signal" in line:
                if unparsed_sink is None:
                    raise SignalParseError(f"unrecognized signal record: {line}")
                unparsed_sink(line)
            continue
        timestamp = _TIMESTAMP.search(line)
        records.append(
            SignalRecord(
                signal=m.group("signal"),
                pid=int(m.group("pid")),
                unit=m.group("unit"),
                executable=m.group("exe"),
                attribution="client-request",
                requester=None,
                limitation=_LIMITATION,
                timestamp=timestamp.group("timestamp") if timestamp else None,
            )
        )
    return records
