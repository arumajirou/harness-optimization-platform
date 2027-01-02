"""Read-only host observation plus the two actions recovery needs.

Standard library only: the campaign watchdog runs a frozen copy of this file.
Every probe separates "nothing there" from "could not tell"; the latter raises
``ProbeError`` or returns ``None``/``UNKNOWN`` and is never treated as free.
GPU leases are observed through /proc and never opened for locking, because a
probe that briefly holds the lock would make a concurrent launcher fail.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import signal as signals
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

# POST /api/models/unload/<model> was observed answering 200 on this release.
MIN_UNLOAD_VERSION = 237

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class ProbeError(RuntimeError):
    def __init__(self, code: str, detail: str):
        super().__init__(f"{code}: {detail}")
        self.code, self.detail = code, detail


# ------------------------------------------------------------------ /proc parsing


def stat_fields(stat_text: str) -> list[str] | None:
    """Fields after ``pid (comm)``; rsplit keeps comms with spaces/parens intact."""
    parts = (stat_text or "").rsplit(") ", 1)
    if len(parts) != 2:
        return None
    return parts[1].split() or None


def _int_field(stat_text: str, index: int) -> int | None:
    fields = stat_fields(stat_text)
    if fields is None or len(fields) <= index:
        return None
    try:
        return int(fields[index])
    except ValueError:
        return None


def parse_ppid(stat_text: str) -> int | None:
    """Field 4 of /proc/pid/stat."""
    return _int_field(stat_text, 1)


def parse_starttime(stat_text: str) -> int | None:
    """Field 22 of /proc/pid/stat: start time in clock ticks (PID-reuse guard)."""
    return _int_field(stat_text, 19)


@dataclass(frozen=True)
class ProcessIdentity:
    pid: int
    ppid: int
    starttime: int
    cgroup: str | None
    exe: str | None

    def same_process(self, other: ProcessIdentity | None) -> bool:
        return other is not None and (self.pid, self.starttime) == (
            other.pid,
            other.starttime,
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ProcessIdentity:
        return cls(
            int(d["pid"]),
            int(d["ppid"]),
            int(d["starttime"]),
            d.get("cgroup"),
            d.get("exe"),
        )


def read_process(pid: int) -> ProcessIdentity | None:
    """Identity of a live process; ``None`` when it is gone or a zombie."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    fields = stat_fields(stat)
    ppid, start = parse_ppid(stat), parse_starttime(stat)
    if not fields or fields[0] in "ZX" or ppid is None or start is None:
        return None
    try:
        cgroup: str | None = (
            Path(f"/proc/{pid}/cgroup").read_text().strip().rsplit(":", 1)[-1]
        )
    except OSError:
        cgroup = None
    try:
        exe: str | None = os.readlink(f"/proc/{pid}/exe")
    except OSError:
        exe = None
    return ProcessIdentity(pid, ppid, start, cgroup, exe)


def all_pids() -> list[int]:
    return [int(n) for n in os.listdir("/proc") if n.isdigit()]


def process_tree(root: int) -> tuple[ProcessIdentity, ...]:
    """Live identities of ``root`` and all its descendants, root first."""
    children: dict[int, list[int]] = {}
    for pid in all_pids():
        try:
            ppid = parse_ppid(Path(f"/proc/{pid}/stat").read_text())
        except OSError:
            continue
        if ppid is not None:
            children.setdefault(ppid, []).append(pid)
    out, queue, seen = [], [root], set()
    while queue:
        pid = queue.pop(0)
        if pid in seen:
            continue
        seen.add(pid)
        ident = read_process(pid)
        if ident:
            out.append(ident)
        queue.extend(children.get(pid, ()))
    return tuple(out)


def signal_process(identity: ProcessIdentity, sig: int) -> bool:
    """Signal exactly this process. A pidfd pins it, so PID reuse cannot redirect the signal."""
    opener = getattr(os, "pidfd_open", None)
    sender = getattr(signals, "pidfd_send_signal", None)
    if opener and sender:
        try:
            fd = opener(identity.pid)
        except OSError:
            return False
        try:
            if not identity.same_process(read_process(identity.pid)):
                return False
            sender(fd, sig)
            return True
        except ProcessLookupError:
            return False
        finally:
            os.close(fd)
    if not identity.same_process(read_process(identity.pid)):
        return False
    try:
        os.kill(identity.pid, sig)
        return True
    except ProcessLookupError:
        return False


# ------------------------------------------------------------------ leases and GPU


@dataclass(frozen=True)
class LeaseState:
    path: str
    state: str  # FREE | HELD | UNKNOWN
    holders: tuple[int, ...] = ()


def lease_state(path: str | Path, proc_locks: str = "/proc/locks") -> LeaseState:
    """Who holds the flock on ``path``. Never creates, opens or locks the file."""
    name = str(path)
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return LeaseState(name, "FREE")
    except OSError:
        return LeaseState(name, "UNKNOWN")
    try:
        locks = Path(proc_locks).read_text()
    except OSError:
        return LeaseState(name, "UNKNOWN")
    # The device in /proc/locks differs from st_dev on some filesystems, so an
    # inode match alone already counts as held: wrong in the safe direction.
    if not re.search(rf"FLOCK .*:{st.st_ino} ", locks):
        return LeaseState(name, "FREE")
    holders = []
    for pid in all_pids():
        try:
            fds = os.listdir(f"/proc/{pid}/fd")
        except OSError:
            continue
        for fd in fds:
            try:
                fst = os.stat(f"/proc/{pid}/fd/{fd}")
                if (fst.st_dev, fst.st_ino) != (st.st_dev, st.st_ino):
                    continue
                # fdinfo lists a lock only for the open file description that owns it.
                if re.search(
                    r"^lock:.*FLOCK", Path(f"/proc/{pid}/fdinfo/{fd}").read_text(), re.M
                ):
                    holders.append(pid)
                    break
            except OSError:
                continue
    return LeaseState(name, "HELD", tuple(sorted(holders)))


def gpu_busy(probe=subprocess.run) -> list[tuple[int, int]] | None:
    """Compute apps on the GPU. ``None`` means UNKNOWN (probe failed) and must
    never be treated as FREE; ``[]`` means genuinely free (rc==0, no rows)."""
    try:
        r = probe(
            [
                "nvidia-smi",
                "--query-compute-apps=pid,used_memory",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except Exception:
        return None
    if getattr(r, "returncode", 0) != 0:
        return None
    rows = []
    for line in (r.stdout or "").splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].lstrip("-").isdigit():
            rows.append((int(parts[0]), int(parts[1])))
        elif parts and parts[0]:
            return None  # unparseable output: UNKNOWN, never FREE
    return rows


def sha256_file(path: str | Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


# ------------------------------------------------------------------ router


@dataclass(frozen=True)
class RouterCapabilities:
    version: str | None
    running: bool
    unload: bool
    reasons: tuple[str, ...] = ()


class HostProbe:
    """Live implementation of the interface ``service_recovery`` works against."""

    def __init__(
        self, *, router_url: str, router_unit: str, lease_paths, run=subprocess.run
    ):
        self.router_url = router_url.rstrip("/")
        self.router_unit = router_unit
        self.lease_paths = tuple(str(p) for p in lease_paths)
        self._run = run

    monotonic = staticmethod(time.monotonic)
    sleep = staticmethod(time.sleep)
    process = staticmethod(read_process)
    tree = staticmethod(process_tree)
    signal = staticmethod(signal_process)
    lease = staticmethod(lease_state)

    def gpu_apps(self) -> list[tuple[int, int]] | None:
        return gpu_busy(self._run)

    def _http(
        self,
        url: str,
        *,
        body: dict | None = None,
        method: str = "GET",
        timeout: float = 10.0,
    ) -> bytes:
        data = (
            json.dumps(body).encode()
            if body is not None
            else (b"" if method == "POST" else None)
        )
        req = urllib.request.Request(
            url, data=data, method=method, headers={"Content-Type": "application/json"}
        )
        with _OPENER.open(req, timeout=max(0.1, timeout)) as r:
            return r.read()

    def router_running(self) -> list[dict]:
        try:
            running = json.loads(self._http(self.router_url + "/running"))["running"]
            if not isinstance(running, list):
                raise TypeError("running is not a list")
            return running
        except Exception as exc:
            raise ProbeError(
                "ROUTER_UNREACHABLE", f"GET /running: {exc!r}"[:300]
            ) from exc

    def router_capabilities(self) -> RouterCapabilities:
        """Detected from read-only GETs. ``GET /unload`` has side effects and is never probed."""
        try:
            self.router_running()
            running = True
        except ProbeError:
            running = False
        version = None
        reason = ""
        try:
            version = str(
                json.loads(self._http(self.router_url + "/api/version"))["version"]
            )
        except Exception as exc:
            reason = f"GET /api/version: {exc!r}"[:200]
        m = re.fullmatch(r"v(\d+)", version or "")
        unload = running and m is not None and int(m.group(1)) >= MIN_UNLOAD_VERSION
        if not unload and not reason:
            reason = f"unload endpoint unverified for router version {version!r} (running={running})"
        return RouterCapabilities(version, running, unload, () if unload else (reason,))

    def router_unload(self, model: str, timeout: float) -> None:
        path = "/api/models/unload/" + urllib.parse.quote(model, safe="")
        try:
            self._http(self.router_url + path, method="POST", timeout=timeout)
        except Exception as exc:
            raise ProbeError("UNLOAD_FAILED", f"POST {path}: {exc!r}"[:300]) from exc

    def chat(self, model: str, timeout: float) -> dict:
        body = {
            "model": model,
            "max_tokens": 64,
            "temperature": 0,
            "messages": [
                {
                    "role": "user",
                    "content": "What is 17+25? Reply with the number only.",
                }
            ],
        }
        try:
            return json.loads(
                self._http(
                    self.router_url + "/v1/chat/completions",
                    body=body,
                    method="POST",
                    timeout=timeout,
                )
            )
        except Exception as exc:
            detail = repr(exc)
            if isinstance(exc, urllib.error.HTTPError):
                detail += " " + exc.read(200).decode("utf-8", "replace")
            raise ProbeError("INFERENCE_FAILED", detail[:300]) from exc

    def engine_metrics(self, base_url: str) -> dict:
        try:
            metrics = json.loads(self._http(base_url.rstrip("/") + "/metrics"))
            if not isinstance(metrics.get("engine"), dict):
                raise TypeError("no engine section")
            return metrics
        except Exception as exc:
            raise ProbeError(
                "METRICS_UNAVAILABLE", f"{base_url}/metrics: {exc!r}"[:300]
            ) from exc

    def router_identity(self) -> ProcessIdentity | None:
        """The managed router from systemd's MainPID, not from a port guess."""
        try:
            out = self._run(
                [
                    "systemctl",
                    "--user",
                    "show",
                    self.router_unit,
                    "-p",
                    "MainPID",
                    "--value",
                ],
                capture_output=True,
                text=True,
                timeout=10,
            ).stdout.strip()
        except Exception:
            return None
        return read_process(int(out)) if out.isdigit() and int(out) > 0 else None

    def listener_pid(self, port: int) -> int | None:
        try:
            out = self._run(
                ["ss", "-H", "-lntp", f"sport = :{int(port)}"],
                capture_output=True,
                text=True,
                timeout=10,
            ).stdout
        except Exception:
            return None
        m = re.search(r"pid=(\d+)", out)
        return int(m.group(1)) if m else None

    def config_hash(self, path: str) -> str | None:
        try:
            return sha256_file(path)
        except OSError:
            return None
