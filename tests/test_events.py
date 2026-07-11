import json

from talos.events import Event, EventBus, JsonlSink


def test_emit_fans_out_to_subscribers():
    bus = EventBus()
    seen = []
    bus.subscribe(seen.append)
    bus.emit("deploy_started", {"host": "TALOS-CANARY"})
    assert seen[0].kind == "deploy_started"
    assert seen[0].data["host"] == "TALOS-CANARY"
    assert seen[0].ts


def test_jsonl_sink_writes_events(tmp_path):
    bus = EventBus()
    sink = JsonlSink(tmp_path / "events.jsonl")
    bus.subscribe(sink)
    bus.emit("plan_created", {"patch_id": "s1"})
    bus.emit("deploy_started", {"host": "h"})
    lines = (tmp_path / "events.jsonl").read_text().splitlines()
    assert len(lines) == 2
    assert json.loads(lines[0])["kind"] == "plan_created"
