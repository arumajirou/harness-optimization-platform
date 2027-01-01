"""C7 — Signal Attribution: parse systemd journal records of signals sent on
client request. The journal does not record the D-Bus requester; we never
guess it (limitation is recorded explicitly)."""
from __future__ import annotations

import re
from dataclasses import dataclass

_LINE = re.compile(
    r"(?P<unit>[\w.@-]+): Sent signal (?P<signal>\w+) to main process "
    r"(?P<pid>\d+) \((?P<exe>[^)]+)\) on client request"
)

_LIMITATION = (
    "journal does not record the requesting D-Bus client; retroactive "
    "attribution requires auditd rules (separate candidate, not applied)"
)


@dataclass(frozen=True)
class SignalRecord:
    signal: str
    pid: int
    unit: str
    executable: str
    attribution: str
    requester: str | None
    limitation: str


def attribute_signals(lines: list[str]) -> list[SignalRecord]:
    records: list[SignalRecord] = []
    for line in lines:
        m = _LINE.search(line)
        if not m:
            continue
        records.append(
            SignalRecord(
                signal=m.group("signal"),
                pid=int(m.group("pid")),
                unit=m.group("unit"),
                executable=m.group("exe"),
                attribution="client-request",
                requester=None,
                limitation=_LIMITATION,
            )
        )
    return records