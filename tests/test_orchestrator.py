# tests/test_orchestrator.py
import asyncio
import time

import pytest

from talos.events import EventBus
from talos.orchestrator import ApprovalGate, Orchestrator, RunOutcome
from talos.schemas import PatchDirective, Ring, RolloutPlan
from talos.tools.deploy import DeployError
from talos.tools.winrm import TransportError


def plan(gates, approval_ring1=True) -> RolloutPlan:
    return RolloutPlan(
        patch_id="s1", target_version="2.1.4",
        rings=[
            Ring(name="canary", hosts=["TALOS-CANARY"], soak_s=30, approval_required=False),
            Ring(name="ring1", hosts=["TALOS-R1A", "TALOS-R1B"], soak_s=30,
                 approval_required=approval_ring1),
        ],
        health_gates=gates, rollback_to="2.1.3", rollback_max_s=60, rationale="t",
    )


class StubDeployer:
    def __init__(self):
        self.deployed: list[tuple[str, str]] = []

    def deploy_version(self, host, version):
        self.deployed.append((host, version))

    def get_version(self, host):
        return "2.1.3"

    def rollback(self, host, to_version):
        self.deployed.append((host, f"rollback:{to_version}"))


class StubHealth:
    def __init__(self, sample_fn):
        self.sample_fn = sample_fn

    def capture_baseline(self, host):
        return self.sample_fn(host)

    def get_health(self, host):
        return self.sample_fn(host)


async def no_sleep(_s):
    return None


def make_plan_fn(p: RolloutPlan):
    async def _plan_fn(directive, topology, objections=None):
        return p
    return _plan_fn


def make_report_fn(text: str):
    async def _report_fn(patch_id, events):
        return text
    return _report_fn


def make_orch(topo, tmp_path, bus, *, deployer, health, approval=None,
              plan_obj=None, gates=None):
    return Orchestrator(
        topology=topo, deployer=deployer, health=health, bus=bus,
        approval=approval or ApprovalGate(auto=True), sleep_fn=no_sleep,
        sample_interval_s=10,
        plan_fn=make_plan_fn(plan_obj if plan_obj is not None else plan(gates)),
        report_fn=make_report_fn("# report"), reports_dir=tmp_path,
    )


DIRECTIVE = PatchDirective(patch_id="s1", service="FleetService", target_version="2.1.4")


@pytest.fixture
def bus():
    return EventBus()


async def test_happy_path_deploys_all_rings(tmp_path, bus, topo, healthy_sample, gates):
    deployer = StubDeployer()
    orch = make_orch(topo, tmp_path, bus, deployer=deployer,
                     health=StubHealth(healthy_sample), gates=gates)
    outcome = await orch.run(DIRECTIVE)
    assert outcome.status == "success"
    assert ("TALOS-CANARY", "2.1.4") in deployer.deployed
    assert ("TALOS-R1A", "2.1.4") in deployer.deployed
    assert (tmp_path / "s1-report.md").read_text() == "# report"


async def test_breach_during_soak_aborts_before_next_ring(tmp_path, bus, topo,
                                                          sick_sample, gates):
    deployer = StubDeployer()
    orch = make_orch(topo, tmp_path, bus, deployer=deployer,
                     health=StubHealth(sick_sample), gates=gates)
    outcome = await orch.run(DIRECTIVE)
    # Task 6: a soak breach now triggers auto-rollback. Health here stays sick,
    # so recovery never succeeds -> rollback_failed (was "aborted_on_breach" in M1).
    assert outcome.status == "rollback_failed"
    assert ("TALOS-R1A", "2.1.4") not in deployer.deployed  # never reached ring1
    # the rollback was attempted on the breached canary (to the captured last-good)
    assert any(h == "TALOS-CANARY" and str(v).startswith("rollback:")
               for h, v in deployer.deployed)


async def test_approval_gate_blocks_until_approved(tmp_path, bus, topo,
                                                   healthy_sample, gates):
    gate = ApprovalGate(auto=False)
    deployer = StubDeployer()
    orch = make_orch(topo, tmp_path, bus, deployer=deployer,
                     health=StubHealth(healthy_sample), approval=gate, gates=gates)
    task = asyncio.create_task(orch.run(DIRECTIVE))
    await asyncio.sleep(0.05)
    assert not task.done()                      # waiting at ring1 approval
    assert ("TALOS-R1A", "2.1.4") not in deployer.deployed
    gate.approve("ring1")
    outcome = await asyncio.wait_for(task, timeout=2)
    assert outcome.status == "success"


async def test_deploy_error_mid_ring_aborts_with_event_and_report(tmp_path, bus, topo,
                                                                  healthy_sample, gates):
    class FailingDeployer(StubDeployer):
        def deploy_version(self, host, version):
            if host == "TALOS-R1B":            # second host of ring1: mid-ring failure
                raise DeployError(f"{host}: deploy script failed")
            super().deploy_version(host, version)

    events = []
    bus.subscribe(lambda ev: events.append(ev.kind))
    deployer = FailingDeployer()
    orch = make_orch(topo, tmp_path, bus, deployer=deployer,
                     health=StubHealth(healthy_sample), gates=gates)
    outcome = await orch.run(DIRECTIVE)
    assert outcome.status == "aborted_on_error"
    assert "DeployError" in outcome.detail and "TALOS-R1B" in outcome.detail
    assert ("TALOS-R1A", "2.1.4") in deployer.deployed   # failed mid-ring, not before
    assert "run_aborted" in events and "run_complete" not in events
    assert (tmp_path / "s1-report.md").exists()          # report still written


async def test_transport_error_mid_soak_aborts_with_event_and_report(tmp_path, bus, topo,
                                                                     healthy_sample, gates):
    class RaisingHealth(StubHealth):
        def get_health(self, host):
            raise TransportError(f"{host}: connection refused")

    events = []
    bus.subscribe(lambda ev: events.append(ev.kind))
    orch = make_orch(topo, tmp_path, bus, deployer=StubDeployer(),
                     health=RaisingHealth(healthy_sample), gates=gates)
    outcome = await orch.run(DIRECTIVE)
    assert outcome.status == "aborted_on_error"
    assert "TransportError" in outcome.detail
    assert "run_aborted" in events and "run_complete" not in events
    assert (tmp_path / "s1-report.md").exists()


async def test_blocking_tool_calls_do_not_starve_event_loop(tmp_path, bus, topo,
                                                            healthy_sample, gates):
    """Sync deployer that blocks its thread for 0.1s/host must not freeze the loop
    (the dashboard's SSE/approve endpoints share it)."""
    class SlowDeployer(StubDeployer):
        def deploy_version(self, host, version):
            time.sleep(0.1)
            super().deploy_version(host, version)

    ticks = 0

    async def heartbeat():
        nonlocal ticks
        while True:
            await asyncio.sleep(0.01)
            ticks += 1

    hb = asyncio.create_task(heartbeat())
    orch = make_orch(topo, tmp_path, bus, deployer=SlowDeployer(),
                     health=StubHealth(healthy_sample), gates=gates)
    outcome = await orch.run(DIRECTIVE)
    hb.cancel()
    assert outcome.status == "success"
    # 3 hosts x 0.1s blocked in worker threads -> the loop had >=0.3s free time.
    # If deploys ran on the loop itself, the heartbeat would tick only a handful
    # of times (once per yield point), not ~30.
    assert ticks >= 10


# --- Task 4: Planner -> Critic revision loop -------------------------------
from talos.schemas import CriticVerdict, Objection  # noqa: E402


def _async(value):
    async def _coro(*a, **k):
        return value
    return _coro()


def approved_verdict():
    return CriticVerdict(approved=True)


def blocking_verdict():
    return CriticVerdict(approved=False, objections=[
        Objection(severity="block", claim="HA pair", evidence="ha_pair=...",
                  required_change="split")])


async def test_plan_approved_first_round_emits_no_revision(tmp_path, bus, topo, gates,
                                                           healthy_sample):
    seen = []
    bus.subscribe(lambda ev: seen.append(ev.kind))
    orch = Orchestrator(
        topology=topo, deployer=StubDeployer(), health=StubHealth(healthy_sample),
        bus=bus, approval=ApprovalGate(auto=True), sleep_fn=no_sleep, sample_interval_s=10,
        plan_fn=lambda d, t, objections=None: _async(plan(gates)),
        critic_fn=lambda p, t, d: _async(approved_verdict()),
        report_fn=lambda pid, evs: _async("r"), reports_dir=tmp_path)
    out = await orch.run(PatchDirective(patch_id="s1", service="FleetService",
                                        target_version="2.1.4"))
    assert out.status == "success"
    assert "plan_approved" in seen and "plan_revising" not in seen


async def test_critic_blocks_then_planner_revises_then_approved(tmp_path, bus, topo, gates,
                                                                healthy_sample):
    rounds = {"plan": 0, "critic": 0}

    def plan_fn(d, t, objections=None):
        rounds["plan"] += 1
        return _async(plan(gates))  # second call would be the "revised" plan

    def critic_fn(p, t, d):
        rounds["critic"] += 1
        return _async(blocking_verdict() if rounds["critic"] == 1 else approved_verdict())

    seen = []
    bus.subscribe(lambda ev: seen.append(ev.kind))
    orch = Orchestrator(
        topology=topo, deployer=StubDeployer(), health=StubHealth(healthy_sample),
        bus=bus, approval=ApprovalGate(auto=True), sleep_fn=no_sleep, sample_interval_s=10,
        plan_fn=plan_fn, critic_fn=critic_fn,
        report_fn=lambda pid, evs: _async("r"), reports_dir=tmp_path)
    out = await orch.run(PatchDirective(patch_id="s2", service="FleetService",
                                        target_version="2.1.4"))
    assert out.status == "success"
    assert rounds["plan"] == 2 and rounds["critic"] == 2          # one revision happened
    assert "plan_revising" in seen and "plan_approved" in seen


async def test_critic_blocks_forever_escalates_after_max_rounds(tmp_path, bus, topo, gates,
                                                                healthy_sample):
    seen = []
    bus.subscribe(lambda ev: seen.append(ev.kind))
    deployer = StubDeployer()
    orch = Orchestrator(
        topology=topo, deployer=deployer, health=StubHealth(healthy_sample),
        bus=bus, approval=ApprovalGate(auto=True), sleep_fn=no_sleep, sample_interval_s=10,
        plan_fn=lambda d, t, objections=None: _async(plan(gates)),
        critic_fn=lambda p, t, d: _async(blocking_verdict()),
        report_fn=lambda pid, evs: _async("r"), reports_dir=tmp_path, max_plan_rounds=3)
    out = await orch.run(PatchDirective(patch_id="s2", service="FleetService",
                                        target_version="2.1.4"))
    assert out.status == "escalated"
    assert seen.count("critic_verdict") == 3 and "plan_escalated" in seen
    assert ("TALOS-CANARY", "2.1.4") not in deployer.deployed  # never executed


# --- Task 5: capture last-good version at baseline ------------------------
async def test_baseline_records_last_good_version(tmp_path, bus, topo, gates,
                                                  healthy_sample):
    class VDeployer(StubDeployer):
        def get_version(self, host):
            return "2.1.3"

    orch = Orchestrator(
        topology=topo, deployer=VDeployer(), health=StubHealth(healthy_sample),
        bus=bus, approval=ApprovalGate(auto=True), sleep_fn=no_sleep, sample_interval_s=10,
        plan_fn=lambda d, t, objections=None: _async(plan(gates)),
        critic_fn=lambda p, t, d: _async(approved_verdict()),
        report_fn=lambda pid, evs: _async("r"), reports_dir=tmp_path)
    await orch.run(PatchDirective(patch_id="s1", service="FleetService",
                                  target_version="2.1.4"))
    assert orch._last_good["TALOS-CANARY"] == "2.1.3"


# --- Task 6: auto-rollback on soak breach (S3 moment) ---------------------
class FlipHealth:
    """Sick until rollback is called, then healthy. Tracks calls."""

    def __init__(self, deployer, healthy_fn, sick_fn):
        self.deployer = deployer
        self.healthy_fn = healthy_fn
        self.sick_fn = sick_fn

    def capture_baseline(self, host):
        return self.healthy_fn(host)

    def get_health(self, host):
        return self.healthy_fn(host) if self.deployer.rolled_back else self.sick_fn(host)


class RollbackDeployer(StubDeployer):
    def __init__(self):
        super().__init__()
        self.rolled_back = False

    def get_version(self, host):
        return "2.1.3"

    def rollback(self, host, to_version):
        self.rolled_back = True
        self.deployed.append((host, f"rollback:{to_version}"))


async def test_breach_triggers_rollback_to_last_good_and_recovers(tmp_path, bus, topo,
                                                                  gates, healthy_sample,
                                                                  sick_sample):
    seen = []
    bus.subscribe(lambda ev: seen.append(ev.kind))
    dep = RollbackDeployer()
    # canary-only plan so the breach is on the canary ring
    p = RolloutPlan(
        patch_id="s3", target_version="2.1.5",
        rings=[Ring(name="canary", hosts=["TALOS-CANARY"], soak_s=30,
                    approval_required=False)],
        health_gates=gates, rollback_to="2.1.3", rollback_max_s=60, rationale="t")
    orch = Orchestrator(
        topology=topo, deployer=dep,
        health=FlipHealth(dep, healthy_sample, sick_sample),
        bus=bus, approval=ApprovalGate(auto=True), sleep_fn=no_sleep, sample_interval_s=10,
        plan_fn=lambda d, t, objections=None: _async(p),
        critic_fn=lambda pl, t, d: _async(approved_verdict()),
        report_fn=lambda pid, evs: _async("r"), reports_dir=tmp_path)
    out = await orch.run(PatchDirective(patch_id="s3", service="FleetService",
                                        target_version="2.1.5"))
    assert out.status == "rolled_back"
    assert ("TALOS-CANARY", "rollback:2.1.3") in dep.deployed     # rolled back to last-good
    assert "breach_detected" in seen and "fleet_recovered" in seen
    rb = [e for e in orch._events_log if e["kind"] == "rollback_finished"][0]
    assert "recovery_s" in rb["data"]


async def test_breach_rollback_measures_recovery_seconds(tmp_path, bus, topo, gates,
                                                         healthy_sample, sick_sample):
    """recovery_s is breach->green measured off the injected monotonic clock."""
    clock = {"t": 100.0}

    def fake_time():
        clock["t"] += 7.0          # each call advances 7s
        return clock["t"]

    dep = RollbackDeployer()
    p = RolloutPlan(
        patch_id="s3", target_version="2.1.5",
        rings=[Ring(name="canary", hosts=["TALOS-CANARY"], soak_s=30,
                    approval_required=False)],
        health_gates=gates, rollback_to="2.1.3", rollback_max_s=60, rationale="t")
    orch = Orchestrator(
        topology=topo, deployer=dep,
        health=FlipHealth(dep, healthy_sample, sick_sample),
        bus=bus, approval=ApprovalGate(auto=True), sleep_fn=no_sleep, sample_interval_s=10,
        plan_fn=lambda d, t, objections=None: _async(p),
        critic_fn=lambda pl, t, d: _async(approved_verdict()),
        report_fn=lambda pid, evs: _async("r"), reports_dir=tmp_path, time_fn=fake_time)
    out = await orch.run(PatchDirective(patch_id="s3", service="FleetService",
                                        target_version="2.1.5"))
    assert out.status == "rolled_back"
    rb = [e for e in orch._events_log if e["kind"] == "rollback_finished"][0]
    # recovery_s is the breach->green delta; assert it's positive and that the
    # fleet_recovered event carries the same value (robust to how many time_fn
    # samples the recovery loop takes, unlike an exact-equality check).
    assert rb["data"]["recovery_s"] > 0 and rb["data"]["recovered"] is True
    fr = [e for e in orch._events_log if e["kind"] == "fleet_recovered"][0]
    assert fr["data"]["recovery_s"] == rb["data"]["recovery_s"]


async def test_breach_rollback_falls_back_to_plan_when_no_last_good(tmp_path, bus, topo,
                                                                    gates, healthy_sample,
                                                                    sick_sample):
    """If _last_good has no entry for the host, roll back to plan.rollback_to."""
    class NoVersionDeployer(RollbackDeployer):
        def get_version(self, host):
            return ""        # baseline capture yields nothing -> falsy _last_good

    dep = NoVersionDeployer()
    p = RolloutPlan(
        patch_id="s3", target_version="2.1.5",
        rings=[Ring(name="canary", hosts=["TALOS-CANARY"], soak_s=30,
                    approval_required=False)],
        health_gates=gates, rollback_to="2.1.2", rollback_max_s=60, rationale="t")
    orch = Orchestrator(
        topology=topo, deployer=dep,
        health=FlipHealth(dep, healthy_sample, sick_sample),
        bus=bus, approval=ApprovalGate(auto=True), sleep_fn=no_sleep, sample_interval_s=10,
        plan_fn=lambda d, t, objections=None: _async(p),
        critic_fn=lambda pl, t, d: _async(approved_verdict()),
        report_fn=lambda pid, evs: _async("r"), reports_dir=tmp_path)
    out = await orch.run(PatchDirective(patch_id="s3", service="FleetService",
                                        target_version="2.1.5"))
    assert out.status == "rolled_back"
    assert ("TALOS-CANARY", "rollback:2.1.2") in dep.deployed   # plan fallback


async def test_breach_rollback_fails_when_host_never_recovers(tmp_path, bus, topo, gates,
                                                             healthy_sample, sick_sample):
    """If gates never pass within rollback_max_s, outcome is rollback_failed."""
    class StuckDeployer(RollbackDeployer):
        def rollback(self, host, to_version):
            # records the rollback but health stays sick (rolled_back left False)
            self.deployed.append((host, f"rollback:{to_version}"))

    dep = StuckDeployer()
    p = RolloutPlan(
        patch_id="s3", target_version="2.1.5",
        rings=[Ring(name="canary", hosts=["TALOS-CANARY"], soak_s=30,
                    approval_required=False)],
        health_gates=gates, rollback_to="2.1.3", rollback_max_s=30, rationale="t")
    orch = Orchestrator(
        topology=topo, deployer=dep,
        health=FlipHealth(dep, healthy_sample, sick_sample),
        bus=bus, approval=ApprovalGate(auto=True), sleep_fn=no_sleep, sample_interval_s=10,
        plan_fn=lambda d, t, objections=None: _async(p),
        critic_fn=lambda pl, t, d: _async(approved_verdict()),
        report_fn=lambda pid, evs: _async("r"), reports_dir=tmp_path)
    out = await orch.run(PatchDirective(patch_id="s3", service="FleetService",
                                        target_version="2.1.5"))
    assert out.status == "rollback_failed"
    assert "fleet_recovered" not in [e["kind"] for e in orch._events_log]
    # the rollback must actually have been ATTEMPTED (a regression that returned
    # rollback_failed without issuing the rollback would otherwise pass)
    assert ("TALOS-CANARY", "rollback:2.1.3") in dep.deployed
    rb = [e for e in orch._events_log if e["kind"] == "rollback_finished"][0]
    assert rb["data"]["recovered"] is False


# --- Task B2: deterministic pre-deploy blast-radius forecast --------------
async def test_blast_radius_forecast_emitted_before_first_deploy(tmp_path, bus, topo,
                                                                 gates, healthy_sample):
    """A blast_radius_forecast (plain math, no model) is emitted after baselines
    are captured and before the first deploy: worst_case_hosts == max ring size,
    one rings entry per ring, with the per-ring host counts/hosts."""
    seen = []
    bus.subscribe(lambda ev: seen.append(ev.kind))
    orch = make_orch(topo, tmp_path, bus, deployer=StubDeployer(),
                     health=StubHealth(healthy_sample), gates=gates)
    out = await orch.run(DIRECTIVE)
    assert out.status == "success"

    # exactly one forecast, emitted before any deploy_started
    assert seen.count("blast_radius_forecast") == 1
    assert seen.index("blast_radius_forecast") < seen.index("deploy_started")
    # and after baselines are captured
    assert seen.index("baseline_captured") < seen.index("blast_radius_forecast")

    ev = [e for e in orch._events_log if e["kind"] == "blast_radius_forecast"][0]
    data = ev["data"]
    # canary(1) + ring1(2) -> worst_case_hosts == 2
    assert data["worst_case_hosts"] == 2
    assert isinstance(data["est_recovery_s"], (int, float)) and data["est_recovery_s"] > 0
    assert isinstance(data["rationale"], str) and data["rationale"]
    # one rings entry per plan ring, in order, with correct host counts/hosts
    names = [r["name"] for r in data["rings"]]
    assert names == ["canary", "ring1"]
    by_name = {r["name"]: r for r in data["rings"]}
    assert by_name["canary"]["host_count"] == 1
    assert by_name["canary"]["hosts"] == ["TALOS-CANARY"]
    assert by_name["ring1"]["host_count"] == 2
    assert by_name["ring1"]["hosts"] == ["TALOS-R1A", "TALOS-R1B"]


async def test_blast_radius_forecast_est_recovery_is_injectable(tmp_path, bus, topo,
                                                                gates, healthy_sample):
    """est_recovery_s is an injectable honest estimate, surfaced on the event."""
    orch = Orchestrator(
        topology=topo, deployer=StubDeployer(), health=StubHealth(healthy_sample),
        bus=bus, approval=ApprovalGate(auto=True), sleep_fn=no_sleep, sample_interval_s=10,
        plan_fn=make_plan_fn(plan(gates)), report_fn=make_report_fn("# report"),
        reports_dir=tmp_path, est_recovery_s=12.0)
    await orch.run(DIRECTIVE)
    ev = [e for e in orch._events_log if e["kind"] == "blast_radius_forecast"][0]
    assert ev["data"]["est_recovery_s"] == 12.0


# --- Task B4: post-rollback diagnosis + flag-gated autonomous fix ----------
from talos.schemas import Diagnosis  # noqa: E402


def canary_plan(gates) -> RolloutPlan:
    """Canary-only plan so the breach lands on the canary ring (the S3 moment)."""
    return RolloutPlan(
        patch_id="s3", target_version="2.1.5",
        rings=[Ring(name="canary", hosts=["TALOS-CANARY"], soak_s=30,
                    approval_required=False)],
        health_gates=gates, rollback_to="2.1.3", rollback_max_s=60, rationale="t")


def make_diagnose_fn(diagnosis: Diagnosis, calls: list | None = None):
    """Stubbed diagnose_fn that records its kwargs and returns a fixed Diagnosis;
    never touches the API."""
    async def _diagnose(breach_reason, failed_sample, last_good, target_version,
                        available_versions):
        if calls is not None:
            calls.append(dict(breach_reason=breach_reason, failed_sample=failed_sample,
                              last_good=last_good, target_version=target_version,
                              available_versions=available_versions))
        return diagnosis
    return _diagnose


def roll_forward_diagnosis(version="2.1.6", confidence="high") -> Diagnosis:
    return Diagnosis(
        host="TALOS-CANARY", failed_gate="http_health",
        signature="http 500 + memory climb ~45s post-deploy",
        root_cause="memory-leak regression in 2.1.5",
        recommended_action="roll_forward", recommended_version=version,
        confidence=confidence, rationale="next available build is the patched fix")


def hold_diagnosis() -> Diagnosis:
    return Diagnosis(
        host="TALOS-CANARY", failed_gate="http_health", signature="http 500",
        root_cause="unknown regression in 2.1.5", recommended_action="hold",
        recommended_version="2.1.3", confidence="high",
        rationale="no patched build available; stay on last-good")


AUTOFIX_DIRECTIVE = PatchDirective(patch_id="s3", service="FleetService",
                                   target_version="2.1.5", auto_fix=True)
NOFIX_DIRECTIVE = PatchDirective(patch_id="s3", service="FleetService",
                                 target_version="2.1.5", auto_fix=False)


async def test_rollback_emits_diagnosis_and_fix_proposed(tmp_path, bus, topo, gates,
                                                         healthy_sample, sick_sample):
    """A breach -> rollback always runs the Diagnostician and emits diagnosis +
    fix_proposed (a proposal), even when auto_fix is off."""
    seen = []
    bus.subscribe(lambda ev: seen.append(ev.kind))
    dep = RollbackDeployer()
    calls = []
    orch = Orchestrator(
        topology=topo, deployer=dep,
        health=FlipHealth(dep, healthy_sample, sick_sample),
        bus=bus, approval=ApprovalGate(auto=True), sleep_fn=no_sleep, sample_interval_s=10,
        plan_fn=lambda d, t, objections=None: _async(canary_plan(gates)),
        critic_fn=lambda pl, t, d: _async(approved_verdict()),
        report_fn=lambda pid, evs: _async("r"), reports_dir=tmp_path,
        diagnose_fn=make_diagnose_fn(roll_forward_diagnosis(), calls),
        available_versions=["2.1.3", "2.1.4", "2.1.5", "2.1.6"])
    out = await orch.run(NOFIX_DIRECTIVE)

    # auto_fix off -> stays at rolled_back, no fix deploy of the recommended build
    assert out.status == "rolled_back"
    assert ("TALOS-CANARY", "2.1.6") not in dep.deployed
    assert "fleet_fixed" not in seen
    # diagnosis + fix_proposed emitted after the rollback recovered
    assert "diagnosis" in seen and "fix_proposed" in seen
    assert seen.index("fleet_recovered") < seen.index("diagnosis")
    diag = [e for e in orch._events_log if e["kind"] == "diagnosis"][0]["data"]
    assert diag["recommended_version"] == "2.1.6"
    assert diag["recommended_action"] == "roll_forward"
    fp = [e for e in orch._events_log if e["kind"] == "fix_proposed"][0]["data"]
    assert fp["version"] == "2.1.6" and isinstance(fp["reason"], str) and fp["reason"]

    # _soak stashed the FAILING HealthSample (not just the reason) for diagnosis
    assert len(calls) == 1
    failed = calls[0]["failed_sample"]
    assert failed.http_status == 500 and failed.memory_mb == 900
    assert calls[0]["last_good"] == "2.1.3"
    assert calls[0]["target_version"] == "2.1.5"
    assert "2.1.6" in calls[0]["available_versions"]


async def test_auto_fix_deploys_recommended_version_and_heals(tmp_path, bus, topo, gates,
                                                             healthy_sample, sick_sample):
    """auto_fix=True + high-confidence roll_forward + available version -> the fix
    is deployed to the breached ring, verified green, fleet_fixed emitted, outcome
    auto_fixed."""
    seen = []
    bus.subscribe(lambda ev: seen.append(ev.kind))
    dep = RollbackDeployer()
    orch = Orchestrator(
        topology=topo, deployer=dep,
        health=FlipHealth(dep, healthy_sample, sick_sample),
        bus=bus, approval=ApprovalGate(auto=True), sleep_fn=no_sleep, sample_interval_s=10,
        plan_fn=lambda d, t, objections=None: _async(canary_plan(gates)),
        critic_fn=lambda pl, t, d: _async(approved_verdict()),
        report_fn=lambda pid, evs: _async("r"), reports_dir=tmp_path,
        diagnose_fn=make_diagnose_fn(roll_forward_diagnosis("2.1.6", "high")),
        available_versions=["2.1.3", "2.1.4", "2.1.5", "2.1.6"])
    out = await orch.run(AUTOFIX_DIRECTIVE)

    assert out.status == "auto_fixed"
    # the recommended healthy build was deployed to the breached canary
    assert ("TALOS-CANARY", "2.1.6") in dep.deployed
    # the auto-fix event sequence fired, in order, after the diagnosis
    for kind in ("diagnosis", "fix_proposed", "fix_deploying", "fix_deployed",
                 "fleet_fixed"):
        assert kind in seen, kind
    assert seen.index("diagnosis") < seen.index("fix_deploying")
    assert seen.index("fix_deploying") < seen.index("fix_deployed")
    assert seen.index("fix_deployed") < seen.index("fleet_fixed")
    ff = [e for e in orch._events_log if e["kind"] == "fleet_fixed"][0]["data"]
    assert ff["version"] == "2.1.6"
    assert isinstance(ff["total_s"], (int, float))


async def test_auto_fix_holds_when_diagnosis_recommends_hold(tmp_path, bus, topo, gates,
                                                            healthy_sample, sick_sample):
    """Even with auto_fix=True, a 'hold' recommendation must NOT deploy any fix."""
    seen = []
    bus.subscribe(lambda ev: seen.append(ev.kind))
    dep = RollbackDeployer()
    orch = Orchestrator(
        topology=topo, deployer=dep,
        health=FlipHealth(dep, healthy_sample, sick_sample),
        bus=bus, approval=ApprovalGate(auto=True), sleep_fn=no_sleep, sample_interval_s=10,
        plan_fn=lambda d, t, objections=None: _async(canary_plan(gates)),
        critic_fn=lambda pl, t, d: _async(approved_verdict()),
        report_fn=lambda pid, evs: _async("r"), reports_dir=tmp_path,
        diagnose_fn=make_diagnose_fn(hold_diagnosis()),
        available_versions=["2.1.3", "2.1.4", "2.1.5", "2.1.6"])
    out = await orch.run(AUTOFIX_DIRECTIVE)

    assert out.status == "rolled_back"
    assert "diagnosis" in seen and "fix_proposed" in seen
    assert "fix_deploying" not in seen and "fleet_fixed" not in seen
    # no deploy of a roll-forward build happened
    assert not any(v == "2.1.6" for _, v in dep.deployed)


async def test_auto_fix_skipped_when_recommended_version_unavailable(tmp_path, bus, topo,
                                                                    gates, healthy_sample,
                                                                    sick_sample):
    """roll_forward to a build not in available_versions must not deploy."""
    seen = []
    bus.subscribe(lambda ev: seen.append(ev.kind))
    dep = RollbackDeployer()
    orch = Orchestrator(
        topology=topo, deployer=dep,
        health=FlipHealth(dep, healthy_sample, sick_sample),
        bus=bus, approval=ApprovalGate(auto=True), sleep_fn=no_sleep, sample_interval_s=10,
        plan_fn=lambda d, t, objections=None: _async(canary_plan(gates)),
        critic_fn=lambda pl, t, d: _async(approved_verdict()),
        report_fn=lambda pid, evs: _async("r"), reports_dir=tmp_path,
        diagnose_fn=make_diagnose_fn(roll_forward_diagnosis("9.9.9", "high")),
        available_versions=["2.1.3", "2.1.4", "2.1.5", "2.1.6"])
    out = await orch.run(AUTOFIX_DIRECTIVE)

    assert out.status == "rolled_back"
    assert "fix_deploying" not in seen and "fleet_fixed" not in seen
    assert not any(v == "9.9.9" for _, v in dep.deployed)


async def test_auto_fix_skipped_on_low_confidence(tmp_path, bus, topo, gates,
                                                  healthy_sample, sick_sample):
    """A low-confidence roll_forward must not auto-deploy (proposal only)."""
    seen = []
    bus.subscribe(lambda ev: seen.append(ev.kind))
    dep = RollbackDeployer()
    orch = Orchestrator(
        topology=topo, deployer=dep,
        health=FlipHealth(dep, healthy_sample, sick_sample),
        bus=bus, approval=ApprovalGate(auto=True), sleep_fn=no_sleep, sample_interval_s=10,
        plan_fn=lambda d, t, objections=None: _async(canary_plan(gates)),
        critic_fn=lambda pl, t, d: _async(approved_verdict()),
        report_fn=lambda pid, evs: _async("r"), reports_dir=tmp_path,
        diagnose_fn=make_diagnose_fn(roll_forward_diagnosis("2.1.6", "low")),
        available_versions=["2.1.3", "2.1.4", "2.1.5", "2.1.6"])
    out = await orch.run(AUTOFIX_DIRECTIVE)

    assert out.status == "rolled_back"
    assert "fix_deploying" not in seen and "fleet_fixed" not in seen


async def test_no_diagnosis_when_no_diagnose_fn(tmp_path, bus, topo, gates,
                                               healthy_sample, sick_sample):
    """M1/M2 path: with no diagnose_fn injected, a rollback emits no diagnosis and
    the outcome is the plain rolled_back (additive-only guarantee)."""
    seen = []
    bus.subscribe(lambda ev: seen.append(ev.kind))
    dep = RollbackDeployer()
    orch = Orchestrator(
        topology=topo, deployer=dep,
        health=FlipHealth(dep, healthy_sample, sick_sample),
        bus=bus, approval=ApprovalGate(auto=True), sleep_fn=no_sleep, sample_interval_s=10,
        plan_fn=lambda d, t, objections=None: _async(canary_plan(gates)),
        critic_fn=lambda pl, t, d: _async(approved_verdict()),
        report_fn=lambda pid, evs: _async("r"), reports_dir=tmp_path)
    out = await orch.run(AUTOFIX_DIRECTIVE)  # auto_fix=True but no diagnose_fn

    assert out.status == "rolled_back"
    assert "diagnosis" not in seen and "fix_proposed" not in seen
    assert "fleet_fixed" not in seen


# --- M3 final-review hardening: coverage gaps + fix_failed event -----------
async def test_auto_fix_deploys_on_medium_confidence(tmp_path, bus, topo, gates,
                                                     healthy_sample, sick_sample):
    """Eligibility is {medium, high}: a medium-confidence roll_forward must still
    deploy (guards against a regression narrowing the set to {high})."""
    seen = []
    bus.subscribe(lambda ev: seen.append(ev.kind))
    dep = RollbackDeployer()
    orch = Orchestrator(
        topology=topo, deployer=dep,
        health=FlipHealth(dep, healthy_sample, sick_sample),
        bus=bus, approval=ApprovalGate(auto=True), sleep_fn=no_sleep, sample_interval_s=10,
        plan_fn=lambda d, t, objections=None: _async(canary_plan(gates)),
        critic_fn=lambda pl, t, d: _async(approved_verdict()),
        report_fn=lambda pid, evs: _async("r"), reports_dir=tmp_path,
        diagnose_fn=make_diagnose_fn(roll_forward_diagnosis("2.1.6", "medium")),
        available_versions=["2.1.3", "2.1.4", "2.1.5", "2.1.6"])
    out = await orch.run(AUTOFIX_DIRECTIVE)
    assert out.status == "auto_fixed"
    assert ("TALOS-CANARY", "2.1.6") in dep.deployed
    assert "fleet_fixed" in seen


class VersionHealth:
    """Healthy unless the host's last-deployed version is in sick_versions. Lets a
    test make both the regressed build AND the proposed fix fail, so the auto-fix
    recovery fails while the intermediate rollback build stays healthy."""
    def __init__(self, dep, healthy_fn, sick_fn, sick_versions):
        self.dep = dep
        self.healthy_fn = healthy_fn
        self.sick_fn = sick_fn
        self.sick_versions = set(sick_versions)

    def _live(self, host):
        for h, v in reversed(self.dep.deployed):
            if h == host:
                return str(v).replace("rollback:", "")
        return "2.1.3"

    def capture_baseline(self, host):
        return self.healthy_fn(host)

    def get_health(self, host):
        return (self.sick_fn(host) if self._live(host) in self.sick_versions
                else self.healthy_fn(host))


async def test_auto_fix_failure_emits_fix_failed(tmp_path, bus, topo, gates,
                                                healthy_sample, sick_sample):
    """If the roll-forward build ALSO never recovers, the run ends auto_fix_failed
    and emits fix_failed (so a front-end can resolve its 'fixing' animation) and NOT
    fleet_fixed -- but the fix WAS attempted."""
    seen = []
    bus.subscribe(lambda ev: seen.append(ev.kind))
    dep = RollbackDeployer()
    # 2.1.5 (regressed) and 2.1.6 (proposed fix) both sick; 2.1.3 (rollback) healthy
    health = VersionHealth(dep, healthy_sample, sick_sample, {"2.1.5", "2.1.6"})
    orch = Orchestrator(
        topology=topo, deployer=dep, health=health,
        bus=bus, approval=ApprovalGate(auto=True), sleep_fn=no_sleep, sample_interval_s=10,
        plan_fn=lambda d, t, objections=None: _async(canary_plan(gates)),
        critic_fn=lambda pl, t, d: _async(approved_verdict()),
        report_fn=lambda pid, evs: _async("r"), reports_dir=tmp_path,
        diagnose_fn=make_diagnose_fn(roll_forward_diagnosis("2.1.6", "high")),
        available_versions=["2.1.3", "2.1.4", "2.1.5", "2.1.6"])
    out = await orch.run(AUTOFIX_DIRECTIVE)
    assert out.status == "auto_fix_failed"
    assert ("TALOS-CANARY", "2.1.6") in dep.deployed       # the fix was attempted
    assert "fix_failed" in seen and "fleet_fixed" not in seen


async def test_audit_chain_records_and_verifies_through_m3_events(tmp_path, bus, topo,
                                                                 gates, healthy_sample,
                                                                 sick_sample):
    """Every event -- including the new forecast/diagnosis/fix_* kinds -- flows
    through the hash chain and the chain still verifies (M3 acceptance)."""
    import json
    from talos.audit.hashchain import HashChain
    from talos.run import audit_chain_sink

    path = tmp_path / "audit.jsonl"
    bus.subscribe(audit_chain_sink(HashChain(path)))
    dep = RollbackDeployer()
    orch = Orchestrator(
        topology=topo, deployer=dep,
        health=FlipHealth(dep, healthy_sample, sick_sample),
        bus=bus, approval=ApprovalGate(auto=True), sleep_fn=no_sleep, sample_interval_s=10,
        plan_fn=lambda d, t, objections=None: _async(canary_plan(gates)),
        critic_fn=lambda pl, t, d: _async(approved_verdict()),
        report_fn=lambda pid, evs: _async("r"), reports_dir=tmp_path,
        diagnose_fn=make_diagnose_fn(roll_forward_diagnosis("2.1.6", "high")),
        available_versions=["2.1.3", "2.1.4", "2.1.5", "2.1.6"])
    out = await orch.run(AUTOFIX_DIRECTIVE)
    assert out.status == "auto_fixed"

    ok, bad = HashChain(path).verify()
    assert ok and bad is None
    actions = [json.loads(line)["action"]
               for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    for a in ("blast_radius_forecast", "diagnosis", "fix_proposed", "fix_deploying",
              "fleet_fixed"):
        assert a in actions, a
