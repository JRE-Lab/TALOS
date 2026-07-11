# ui/server.py
"""Camera-prop dashboard: host tiles + SSE event feed + Approve button.
Functional only — CSS beauty is the M3 Codex pass."""
import asyncio
import json
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from sse_starlette.sse import EventSourceResponse

STATIC_DIR = Path(__file__).parent / "static"


class StateStore:
    """Tile state derived from bus events: deploy_finished sets version,
    soak_sample sets health, run_* events track the run header."""

    def __init__(self, hosts: list[dict]):
        self.hosts = [
            {"name": h["name"], "ring": h.get("ring", ""),
             "version": h.get("version", "?"), "health": h.get("health", "unknown")}
            for h in hosts
        ]
        self.run: dict = {}

    def _host(self, name: str | None) -> dict | None:
        return next((h for h in self.hosts if h["name"] == name), None)

    def apply(self, ev: dict) -> None:
        kind, data = ev["kind"], ev.get("data", {})
        if kind == "run_started":
            self.run = {"patch_id": data.get("patch_id"),
                        "target_version": data.get("target_version"),
                        "status": "running"}
        elif kind == "deploy_finished":
            host = self._host(data.get("host"))
            if host:
                host["version"] = data.get("version")
        elif kind == "soak_sample":
            host = self._host(data.get("host"))
            if host:
                gates = data.get("gates", [])
                host["health"] = "healthy" if all(g.get("passed") for g in gates) \
                    else "breached"
        elif kind == "approval_waiting":
            self.run["awaiting_approval"] = data.get("ring")
        elif kind == "approved":
            self.run.pop("awaiting_approval", None)
        elif kind == "run_complete":
            self.run["status"] = "success"
        elif kind == "run_aborted":
            self.run["status"] = "aborted"
            self.run["reason"] = data.get("reason")

    def snapshot(self) -> dict:
        return {"hosts": self.hosts, "run": self.run}


class Broadcaster:
    """Fan-out: one asyncio.Queue per connected SSE client, history replayed
    on connect so a late-joining browser still sees the whole run."""

    def __init__(self):
        self._clients: set[asyncio.Queue] = set()
        self._history: list[dict] = []

    def publish(self, ev: dict) -> None:
        self._history.append(ev)
        for q in list(self._clients):
            q.put_nowait(ev)

    def connect(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue()
        for ev in self._history:
            q.put_nowait(ev)
        self._clients.add(q)
        return q

    def disconnect(self, q: asyncio.Queue) -> None:
        self._clients.discard(q)


def create_app(store: StateStore, gate, broadcaster: Broadcaster | None = None) -> FastAPI:
    app = FastAPI(title="TALOS dashboard")
    bcast = broadcaster or Broadcaster()

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/api/state")
    async def state() -> dict:
        return store.snapshot()

    @app.post("/api/approve/{ring}")
    async def approve(ring: str) -> dict:
        gate.approve(ring)
        return {"approved": ring}

    @app.get("/events")
    async def events():
        q = bcast.connect()

        async def stream():
            try:
                while True:
                    ev = await q.get()
                    yield {"data": json.dumps(ev)}
            finally:
                bcast.disconnect(q)

        return EventSourceResponse(stream())

    return app


def dev_app() -> FastAPI:
    """Manual smoke without a fleet: `uvicorn ui.server:dev_app --factory`
    replays audit/events.jsonl into a fresh store/broadcaster."""
    import yaml

    from talos.orchestrator import ApprovalGate

    hosts: list[dict] = []
    topo_path = Path("lab/topology.yaml")
    if topo_path.exists():
        hosts = yaml.safe_load(topo_path.read_text(encoding="utf-8"))["hosts"]
    store = StateStore(hosts=hosts)
    bcast = Broadcaster()
    events_path = Path("audit/events.jsonl")
    if events_path.exists():
        for line in events_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                ev = json.loads(line)
                store.apply(ev)
                bcast.publish(ev)
    return create_app(store, ApprovalGate(auto=True), bcast)
