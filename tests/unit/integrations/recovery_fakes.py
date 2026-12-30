"""In-memory host used by the recovery tests: fake processes, leases, GPU and router.

Time is simulated. Nothing here touches a live service, a real lease or a GPU.
"""

from __future__ import annotations

from optimizer_platform.integrations.benchmarks.host_probe import (
    LeaseState,
    ProbeError,
    ProcessIdentity,
    RouterCapabilities,
)

ROUTER_CGROUP = "/user.slice/router.service"
LEASES = ("/leases/gpu_0.lock", "/leases/gpu.lock")
MODELS = {
    "orig-512k": {"port": 19216, "context": 524288, "engine_model": "Orig"},
    "other-512k": {"port": 19199, "context": 524288, "engine_model": "Other"},
}


class FakeHost:
    def __init__(self, *, unload_api: bool = True):
        self.now = 0.0
        self.router = ProcessIdentity(500, 1, 1000, ROUTER_CGROUP, "/bin/router")
        self.procs = {500: self.router}
        self.models = {k: dict(v) for k, v in MODELS.items()}
        self.serving: dict | None = None
        self.gpu: list[tuple[int, int]] | None = []
        self.lease_holders: dict[str, tuple[int, ...]] = {p: () for p in LEASES}
        self.capabilities = RouterCapabilities("v237", True, unload_api, ())
        self.router_error: str | None = None
        self.metrics_error: str | None = None
        self.activity = {"state": "idle", "requests": 0}
        self.reply = "42"
        self.chat_error: str | None = None
        self.events: list[tuple[float, object]] = []
        self.chats: list[str] = []
        self.unloads: list[str] = []
        self.signals: list[tuple[int, int]] = []
        self.ignore_stop = False
        self.next_pid = 1000

    # -- world manipulation -------------------------------------------------
    def load(self, model: str) -> None:
        self.evict()
        spec = self.models[model]
        pid = self.next_pid = self.next_pid + 10
        start = 5000 + pid
        self.procs[pid] = ProcessIdentity(pid, 500, start, ROUTER_CGROUP, "/bin/serve")
        self.procs[pid + 1] = ProcessIdentity(
            pid + 1, pid, start + 1, ROUTER_CGROUP, "/bin/engine"
        )
        self.serving = {
            "model": model,
            "state": "ready",
            "pid": pid,
            "proxy": f"http://127.0.0.1:{spec['port']}",
            "cmd": f"/bin/lease {spec['port']} -- /bin/serve --port {spec['port']}",
        }
        self.gpu = [(pid + 1, 12000)]
        self.lease_holders = {p: (pid,) for p in LEASES}

    def evict(self) -> None:
        if self.serving:
            self.procs.pop(self.serving["pid"], None)
            self.procs.pop(self.serving["pid"] + 1, None)
        self.serving, self.gpu = None, []
        self.lease_holders = {p: () for p in LEASES}

    def at(self, when: float, action) -> None:
        self.events.append((when, action))

    # -- HostProbe interface -------------------------------------------------
    lease_paths = LEASES

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        due = [e for e in self.events if e[0] <= self.now]
        self.events = [e for e in self.events if e[0] > self.now]
        for _, action in due:
            action()

    def router_running(self) -> list[dict]:
        if self.router_error:
            raise ProbeError("ROUTER_UNREACHABLE", self.router_error)
        return [dict(self.serving)] if self.serving else []

    def router_capabilities(self) -> RouterCapabilities:
        return self.capabilities

    def router_identity(self) -> ProcessIdentity | None:
        return self.procs.get(500)

    def router_unload(self, model: str, timeout: float) -> None:
        self.unloads.append(model)
        if not self.ignore_stop:
            self.evict()

    def chat(self, model: str, timeout: float) -> dict:
        self.chats.append(model)
        if self.chat_error:
            raise ProbeError("INFERENCE_FAILED", self.chat_error)
        if not self.serving or self.serving["model"] != model:
            self.load(model)
        return {"choices": [{"message": {"content": self.reply}}]}

    def engine_metrics(self, base_url: str) -> dict:
        if self.metrics_error:
            raise ProbeError("METRICS_UNAVAILABLE", self.metrics_error)
        spec = self.models[self.serving["model"]]
        return {
            "engine": {"model": spec["engine_model"], "max_context": spec["context"]},
            "live": {"state": self.activity["state"]},
            "requests": [{}] * self.activity["requests"],
        }

    def listener_pid(self, port: int) -> int | None:
        if self.serving and self.serving["proxy"].endswith(f":{port}"):
            return self.serving["pid"]
        return None

    def process(self, pid: int) -> ProcessIdentity | None:
        return self.procs.get(pid)

    def tree(self, pid: int) -> tuple[ProcessIdentity, ...]:
        out = [self.procs[pid]] if pid in self.procs else []
        for p in list(self.procs.values()):
            if p.ppid == pid:
                out.extend(self.tree(p.pid))
        return tuple(out)

    def gpu_apps(self):
        return None if self.gpu is None else list(self.gpu)

    def lease(self, path) -> LeaseState:
        holders = self.lease_holders[str(path)]
        return LeaseState(str(path), "HELD" if holders else "FREE", holders)

    def signal(self, identity: ProcessIdentity, sig: int) -> bool:
        if not identity.same_process(self.procs.get(identity.pid)):
            return False
        self.signals.append((identity.pid, int(sig)))
        if not self.ignore_stop:
            if self.serving and self.serving["pid"] == identity.pid:
                self.evict()
            self.procs.pop(identity.pid, None)
        return True

    def config_hash(self, path: str) -> str | None:
        return "h"
