# tests/test_run.py
"""run.execute assembly: the audit hash chain must be a live bus sink, so every
run produces a verifiable audit/audit.jsonl (M1 acceptance: `talos audit verify`).
Plus the server-lifecycle edges: Ctrl+C mid-run and port-in-use at startup."""
import asyncio
import json
from pathlib import Path

import pytest


import talos.run as run_mod
from talos.audit.hashchain import HashChain
from talos.events import EventBus
from talos.run import audit_chain_sink, available_versions, execute
from talos.schemas import (CriticVerdict, HealthSample, Objection, Ring,
                           RolloutPlan)
from tests.conftest import TOPOLOGY_YAML


def test_audit_chain_sink_appends_verifiable_records(tmp_path):
    path = tmp_path / "audit.jsonl"
    bus = EventBus()
    bus.subscribe(audit_chain_sink(HashChain(path)))
    bus.emit("run_started", {"patch_id": "s1"})
    bus.emit("deploy_started", {"host": "TALOS-CANARY"})
    reopened = HashChain(path)
    assert reopened.verify() == (True, None)
    actions = [json.loads(l)["action"] for l in path.read_text().splitlines()]
    assert actions == ["run_started", "deploy_started"]


def _wire_run_stubs(tmp_path, monkeypatch, *, soak_s=0, on_get_health=None):
    """Write topology+directive into tmp and stub transport/tools so execute()
    runs fully offline. on_get_health fires on every soak sample. Returns the
    stub agent fns (plan_fn/critic_fn/report_fn) to inject via execute()'s seams
    — the real ones hit the OpenAI API, which tests must never do."""
    monkeypatch.chdir(tmp_path)  # audit/ + reports/ land in tmp
    (tmp_path / "topology.yaml").write_text(TOPOLOGY_YAML)
    (tmp_path / "directive.yaml").write_text(
        "patch_id: s1\nservice: FleetService\ntarget_version: 2.1.4\n")

    plan = RolloutPlan(
        patch_id="s1", target_version="2.1.4",
        rings=[Ring(name="canary", hosts=["TALOS-CANARY"], soak_s=soak_s,
                    approval_required=False)],
        health_gates=[], rollback_to="2.1.3", rollback_max_s=60, rationale="t")

    async def fake_plan(directive, topology, objections=None):
        return plan

    async def fake_critic(plan, topology, directive):
        return CriticVerdict(approved=True)

    async def fake_report(patch_id, events):
        return "# report"

    def sample(host):
        return HealthSample(host=host, ts="t", service_state="Running",
                            http_status=200, http_latency_ms=10,
                            eventlog_errors=0, memory_mb=80)

    class StubDeployer:
        def __init__(self, *a, **kw): ...
        def deploy_version(self, host, version): ...
        def get_version(self, host): return "2.1.3"

    class StubHealth:
        def __init__(self, *a, **kw): ...
        def capture_baseline(self, host):
            return sample(host)
        def get_health(self, host):
            if on_get_health:
                on_get_health()
            return sample(host)

    monkeypatch.setattr(run_mod, "PsrpTransport", lambda: object())
    monkeypatch.setattr(run_mod, "Deployer", StubDeployer)
    monkeypatch.setattr(run_mod, "HealthChecker", StubHealth)
    return {"plan_fn": fake_plan, "critic_fn": fake_critic, "report_fn": fake_report}


def _audit_actions(tmp_path) -> list[str]:
    audit_path = tmp_path / "audit" / "audit.jsonl"
    assert audit_path.exists()
    assert HashChain(audit_path).verify() == (True, None)
    return [json.loads(l)["action"] for l in audit_path.read_text().splitlines()]


async def test_execute_wires_audit_chain_into_bus(tmp_path, monkeypatch):
    """End-to-end through execute() with stubbed transport/tools/agents:
    audit/audit.jsonl must exist afterwards and verify clean."""
    fns = _wire_run_stubs(tmp_path, monkeypatch)

    outcome = await execute("directive.yaml", auto_approve=True, serve_ui=False,
                            topology_path="topology.yaml", **fns)
    assert outcome.status == "success"

    actions = _audit_actions(tmp_path)
    assert actions[0] == "run_started" and actions[-1] == "run_complete"
    assert "deploy_started" in actions


async def test_execute_wires_critic_block_then_revise(tmp_path, monkeypatch):
    """The Critic must be wired into the assembly: with an injected critic that
    blocks once then approves, the run still completes and the audit chain
    records a critic_verdict action (the on-camera S2 payload)."""
    fns = _wire_run_stubs(tmp_path, monkeypatch)

    rounds = {"critic": 0}

    async def stub_critic(plan, topology, directive):
        rounds["critic"] += 1
        if rounds["critic"] == 1:
            return CriticVerdict(approved=False, objections=[
                Objection(severity="block", claim="HA pair simultaneous",
                          evidence="topology.hosts[TALOS-R1A].ha_pair=TALOS-R1B",
                          required_change="split the HA pair across soak")])
        return CriticVerdict(approved=True)

    fns["critic_fn"] = stub_critic
    outcome = await execute("directive.yaml", auto_approve=True, serve_ui=False,
                            topology_path="topology.yaml", **fns)
    assert outcome.status == "success"
    assert rounds["critic"] == 2  # blocked once, then approved on revision

    actions = _audit_actions(tmp_path)
    assert "critic_verdict" in actions
    assert "plan_approved" in actions
    assert actions[-1] == "run_complete"


async def test_execute_defaults_to_real_critic_review_plan(tmp_path, monkeypatch):
    """Without an injected critic_fn, execute() must default to the real
    review_plan so live runs get adversarial review."""
    import talos.run as rm
    from talos.agents.critic import review_plan
    assert rm.execute.__kwdefaults__["critic_fn"] is review_plan


class StubServer:
    """Mimics uvicorn.Server enough for execute(): starts instantly, serves
    until should_exit flips (which is all uvicorn's SIGINT handler does)."""

    def __init__(self):
        self.started = False
        self.should_exit = False

    async def serve(self):
        self.started = True
        while not self.should_exit:
            await asyncio.sleep(0.01)


class FailingServer:
    """Mimics uvicorn when 127.0.0.1:8765 is already bound: startup sys.exit(1)s
    inside the serve() task before `started` ever flips."""
    started = False
    should_exit = False

    async def serve(self):
        raise SystemExit(1)


async def test_ctrl_c_mid_run_aborts_via_should_exit(tmp_path, monkeypatch):
    """uvicorn owns SIGINT while serving, so Ctrl+C only flips server.should_exit;
    execute() must watch it and abort instead of deploying on headless."""
    stub = StubServer()

    def flip():  # simulate Ctrl+C landing during the first soak sample
        stub.should_exit = True

    fns = _wire_run_stubs(tmp_path, monkeypatch, soak_s=30, on_get_health=flip)
    monkeypatch.setattr(run_mod, "_make_server", lambda app: stub)

    outcome = await execute("directive.yaml", auto_approve=True, serve_ui=True,
                            topology_path="topology.yaml", **fns)
    assert outcome.status == "aborted_on_interrupt"
    assert _audit_actions(tmp_path)[-1] == "run_aborted"


async def test_port_in_use_degrades_to_headless_with_auto_approve(
        tmp_path, monkeypatch, capsys):
    """Server startup failure must be surfaced, not masked: warn, skip the URL
    banner, keep the rollout going, and never clobber the run outcome."""
    fns = _wire_run_stubs(tmp_path, monkeypatch)
    monkeypatch.setattr(run_mod, "_make_server", lambda app: FailingServer())

    outcome = await execute("directive.yaml", auto_approve=True, serve_ui=True,
                            topology_path="topology.yaml", **fns)
    assert outcome.status == "success"
    out = capsys.readouterr().out
    assert "dashboard unavailable" in out
    assert f"dashboard: http://{run_mod.UI_HOST}" not in out
    assert _audit_actions(tmp_path)[-1] == "run_complete"


async def test_port_in_use_aborts_when_approval_needs_the_ui(tmp_path, monkeypatch):
    """Without auto-approve the dashboard is the only approve() caller, so a dead
    server means certain deadlock — abort before deploying anything."""
    fns = _wire_run_stubs(tmp_path, monkeypatch)
    monkeypatch.setattr(run_mod, "_make_server", lambda app: FailingServer())

    outcome = await execute("directive.yaml", auto_approve=False, serve_ui=True,
                            topology_path="topology.yaml", **fns)
    assert outcome.status == "aborted_on_error"
    assert "approvals require" in outcome.detail
    assert _audit_actions(tmp_path) == ["run_aborted"]


# --- M3 Task B5: Diagnostician + auto-fix + available-versions wiring ---

def test_available_versions_lists_dist_dirs_stripped_and_sorted(tmp_path):
    """available_versions() lists the build dirs under fleetservice/dist/, strips
    the leading 'v', and returns them sorted — the menu the Diagnostician picks a
    roll-forward target from. Files (not just dirs) are ignored."""
    dist = tmp_path / "fleetservice" / "dist"
    dist.mkdir(parents=True)
    for name in ("v2.1.6", "v2.1.3", "v2.1.5", "v2.1.4"):
        (dist / name).mkdir()
    (dist / "README.txt").write_text("not a build")  # files must be ignored

    assert available_versions(dist) == ["2.1.3", "2.1.4", "2.1.5", "2.1.6"]


def test_available_versions_real_repo_dist():
    """Against the real fleetservice/dist/ the helper yields the four builds the
    demo relies on — including 2.1.6, the patched roll-forward target."""
    if not Path("fleetservice/dist").is_dir():
        pytest.skip("run fleetservice/build-all.ps1 first")
    assert available_versions() == ["2.1.3", "2.1.4", "2.1.5", "2.1.6"]


def test_execute_defaults_diagnose_fn_to_real_diagnose():
    """Without an injected diagnose_fn, execute() must default to the real
    Diagnostician so live rollback paths get root-cause analysis."""
    import talos.run as rm
    from talos.agents.diagnostician import diagnose
    assert rm.execute.__kwdefaults__["diagnose_fn"] is diagnose


async def test_execute_wires_diagnose_available_versions_and_auto_fix(
        tmp_path, monkeypatch):
    """The assembly must thread diagnose_fn, available_versions, and the
    directive's auto_fix flag into the Orchestrator — the seams the autonomous
    loop runs on. Capture the constructor kwargs via a spy Orchestrator that
    still runs the real loop offline."""
    fns = _wire_run_stubs(tmp_path, monkeypatch)
    # directive carries auto_fix: true so we can assert it propagates
    (tmp_path / "directive.yaml").write_text(
        "patch_id: s1\nservice: FleetService\ntarget_version: 2.1.4\n"
        "auto_fix: true\n")
    # a real dist tree under the tmp cwd so available_versions() has something to read
    dist = tmp_path / "fleetservice" / "dist"
    dist.mkdir(parents=True)
    for name in ("v2.1.3", "v2.1.4", "v2.1.5", "v2.1.6"):
        (dist / name).mkdir()

    async def fake_diagnose(**kw):
        return None

    captured = {}
    RealOrchestrator = run_mod.Orchestrator

    def spy_orchestrator(*args, **kwargs):
        captured.update(kwargs)
        orch = RealOrchestrator(*args, **kwargs)
        real_run = orch.run

        async def spy_run(directive):
            captured["run_directive"] = directive
            return await real_run(directive)

        orch.run = spy_run
        return orch

    monkeypatch.setattr(run_mod, "Orchestrator", spy_orchestrator)

    outcome = await execute("directive.yaml", auto_approve=True, serve_ui=False,
                            topology_path="topology.yaml",
                            diagnose_fn=fake_diagnose, **fns)
    assert outcome.status == "success"
    assert captured["diagnose_fn"] is fake_diagnose
    assert captured["available_versions"] == ["2.1.3", "2.1.4", "2.1.5", "2.1.6"]
    # auto_fix rides on the directive into orchestrator.run()
    assert captured["run_directive"].auto_fix is True
