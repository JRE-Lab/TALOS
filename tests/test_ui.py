# tests/test_ui.py
from fastapi.testclient import TestClient

from talos.orchestrator import ApprovalGate
from ui.server import StateStore, create_app


def test_state_endpoint_reflects_events():
    store = StateStore(hosts=[{"name": "TALOS-CANARY", "ring": "canary"}])
    app = create_app(store, ApprovalGate(auto=False))
    store.apply({"kind": "deploy_finished", "ts": "t",
                 "data": {"host": "TALOS-CANARY", "version": "2.1.4"}})
    client = TestClient(app)
    state = client.get("/api/state").json()
    assert state["hosts"][0]["version"] == "2.1.4"


def test_approve_endpoint_releases_gate():
    gate = ApprovalGate(auto=False)
    app = create_app(StateStore(hosts=[]), gate)
    client = TestClient(app)
    assert client.post("/api/approve/ring1").status_code == 200
    assert gate._event("ring1").is_set()
