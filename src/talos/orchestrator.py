# src/talos/orchestrator.py
"""Run loop: agent authors plan -> deterministic execution ring-by-ring with
soak sampling + gate evaluation -> agent writes report. Approval gates halt
ring transitions until a human (dashboard) or AUTO_APPROVE releases them."""
import asyncio
import time
from pathlib import Path
from typing import Awaitable, Callable

from talos.events import EventBus
from talos.gates import evaluate_gates
from talos.schemas import (BlastRadiusForecast, CriticVerdict, Diagnosis,
                           HealthSample, PatchDirective, RingForecast,
                           RolloutPlan)
from talos.tools.fleet import FleetTopology


class ApprovalGate:
    def __init__(self, auto: bool = False):
        self.auto = auto
        self._events: dict[str, asyncio.Event] = {}

    def _event(self, ring: str) -> asyncio.Event:
        return self._events.setdefault(ring, asyncio.Event())

    def approve(self, ring: str) -> None:
        self._event(ring).set()

    async def wait(self, ring: str) -> str:
        if self.auto:
            return "auto"
        await self._event(ring).wait()
        return "human"


class RunOutcome:
    def __init__(self, status: str, plan: RolloutPlan | None = None, detail: str = ""):
        self.status = status
        self.plan = plan
        self.detail = detail


class Orchestrator:
    def __init__(self, *, topology: FleetTopology, deployer, health, bus: EventBus,
                 approval: ApprovalGate,
                 plan_fn: Callable[..., Awaitable[RolloutPlan]],
                 report_fn: Callable[..., Awaitable[str]],
                 critic_fn: Callable[..., Awaitable["CriticVerdict"]] | None = None,
                 diagnose_fn: Callable[..., Awaitable["Diagnosis"]] | None = None,
                 available_versions: list[str] | None = None,
                 sleep_fn=asyncio.sleep, sample_interval_s: int = 10,
                 reports_dir: str | Path = "reports",
                 max_plan_rounds: int = 3,
                 est_recovery_s: float = 12.0,
                 time_fn: Callable[[], float] = time.monotonic):
        self.topology = topology
        self.deployer = deployer
        self.health = health
        self.bus = bus
        self.approval = approval
        self.plan_fn = plan_fn
        self.critic_fn = critic_fn
        self.diagnose_fn = diagnose_fn
        self.available_versions = list(available_versions) if available_versions else []
        self.report_fn = report_fn
        self.sleep_fn = sleep_fn
        self.sample_interval_s = sample_interval_s
        self.reports_dir = Path(reports_dir)
        self.max_plan_rounds = max_plan_rounds
        self.est_recovery_s = est_recovery_s
        self.time_fn = time_fn
        self._last_good: dict[str, str] = {}
        # the failing HealthSample that tripped the soak gate (host -> sample),
        # stashed so the post-rollback Diagnostician can read the real telemetry.
        self._breach_samples: dict[str, HealthSample] = {}
        self._events_log: list[dict] = []
        bus.subscribe(lambda ev: self._events_log.append(ev.model_dump()))

    async def run(self, directive: PatchDirective) -> RunOutcome:
        self.bus.emit("run_started", {"patch_id": directive.patch_id,
                                      "target_version": directive.target_version})
        plan = await self._plan_with_review(directive)
        if plan is None:
            await self._write_report(directive.patch_id)
            return RunOutcome("escalated", None,
                              "Critic did not approve within max rounds; human escalation required")
        self.bus.emit("plan_created", {"plan": plan.model_dump()})

        # Tool calls are synchronous (WinRM + HTTP I/O); run them in worker threads
        # so the shared event loop (dashboard SSE/approve) stays responsive.
        ring_name = ""
        try:
            for host in {h for ring in plan.rings for h in ring.hosts}:
                await asyncio.to_thread(self.health.capture_baseline, host)
                self._last_good[host] = await asyncio.to_thread(
                    self.deployer.get_version, host)
            self.bus.emit("baseline_captured", {
                "hosts": [h.name for h in self.topology.hosts],
                "last_good": dict(self._last_good)})

            self._emit_forecast(plan)

            for ring in plan.rings:
                ring_name = ring.name
                if ring.approval_required:
                    self.bus.emit("approval_waiting", {"ring": ring.name})
                    approver = await self.approval.wait(ring.name)
                    self.bus.emit("approved", {"ring": ring.name, "by": approver})

                for host in ring.hosts:
                    self.bus.emit("deploy_started",
                                  {"host": host, "version": plan.target_version})
                    await asyncio.to_thread(
                        self.deployer.deploy_version, host, plan.target_version)
                    self.bus.emit("deploy_finished",
                                  {"host": host, "version": plan.target_version})

                breach = await self._soak(ring, plan)
                if breach:
                    outcome = await self._rollback(ring, plan, breach)
                    if outcome.status == "rolled_back":
                        outcome = await self._diagnose_and_maybe_fix(
                            ring, plan, breach, directive, outcome)
                    await self._write_report(directive.patch_id)
                    return outcome
                self.bus.emit("ring_complete", {"ring": ring.name})
        except Exception as exc:  # DeployError, TransportError, ... — abort cleanly
            reason = f"{type(exc).__name__}: {exc}"
            self.bus.emit("run_aborted", {"ring": ring_name, "reason": reason})
            await self._write_report(directive.patch_id)
            return RunOutcome("aborted_on_error", plan, reason)

        await self._write_report(directive.patch_id)
        self.bus.emit("run_complete", {"patch_id": directive.patch_id})
        return RunOutcome("success", plan)

    def _emit_forecast(self, plan: RolloutPlan) -> BlastRadiusForecast:
        """Deterministic pre-deploy blast-radius forecast — plain math, no model.
        Per-ring host counts, worst_case_hosts = largest ring, and a fixed honest
        (labeled 'estimated') recovery estimate. Emitted at plan-approval, before
        any deploy ripples the fleet."""
        rings = [RingForecast(name=r.name, host_count=len(r.hosts), hosts=list(r.hosts))
                 for r in plan.rings]
        worst_case_hosts = max((rf.host_count for rf in rings), default=0)
        forecast = BlastRadiusForecast(
            rings=rings,
            worst_case_hosts=worst_case_hosts,
            est_recovery_s=self.est_recovery_s,
            rationale=(f"worst-case {worst_case_hosts} host(s) affected at once "
                       f"(largest ring); estimated ~{self.est_recovery_s}s to roll back "
                       f"to last-good if a gate breaches"),
        )
        self.bus.emit("blast_radius_forecast", forecast.model_dump())
        return forecast

    async def _plan_with_review(self, directive: PatchDirective):
        """Planner authors; Critic reviews; Planner revises up to max_plan_rounds.
        Returns the approved plan, or None if escalated (still blocked)."""
        objections = None
        for round_no in range(1, self.max_plan_rounds + 1):
            plan = await self.plan_fn(directive, self.topology, objections)
            self.bus.emit("plan_proposed", {"round": round_no, "plan": plan.model_dump()})
            if self.critic_fn is None:
                return plan
            verdict = await self.critic_fn(plan, self.topology, directive)
            self.bus.emit("critic_verdict", {
                "round": round_no, "approved": verdict.approved,
                "objections": [o.model_dump() for o in verdict.objections]})
            if verdict.approved:
                self.bus.emit("plan_approved", {"round": round_no, "plan": plan.model_dump()})
                return plan
            objections = verdict.objections
            if round_no < self.max_plan_rounds:
                self.bus.emit("plan_revising", {"round": round_no,
                                                "objection_count": len(objections)})
        self.bus.emit("plan_escalated", {"rounds": self.max_plan_rounds,
                                         "objections": [o.model_dump() for o in (objections or [])]})
        return None

    async def _soak(self, ring, plan: RolloutPlan) -> str | None:
        """Sample every sample_interval_s for ring.soak_s; deterministic gate eval."""
        elapsed = 0
        while elapsed < ring.soak_s:
            for host in ring.hosts:
                s = await asyncio.to_thread(self.health.get_health, host)
                evals = evaluate_gates(plan.health_gates, s)
                self.bus.emit("soak_sample", {
                    "host": host, "sample": s.model_dump(),
                    "gates": [e.model_dump() for e in evals],
                })
                failed = [e for e in evals if not e.passed]
                if failed:
                    f = failed[0]
                    # Stash the failing HealthSample (not just the reason) so the
                    # post-rollback Diagnostician can read the real breach telemetry.
                    self._breach_samples[host] = s
                    return (f"gate breach on {host}: {f.gate.metric} "
                            f"{f.gate.comparator} {f.gate.threshold}, observed {f.observed}")
            await self.sleep_fn(self.sample_interval_s)
            elapsed += self.sample_interval_s
        return None

    async def _rollback(self, ring, plan: RolloutPlan, breach: str) -> RunOutcome:
        """On soak breach: roll every host in the ring back to its last-good
        version (fallback plan.rollback_to), then re-sample until all gates pass
        or rollback_max_s elapses. recovery_s is the breach->green time."""
        t0 = self.time_fn()
        self.bus.emit("breach_detected", {"ring": ring.name, "reason": breach})
        for host in ring.hosts:
            target = self._last_good.get(host) or plan.rollback_to
            self.bus.emit("rollback_started", {"host": host, "to_version": target})
            await asyncio.to_thread(self.deployer.rollback, host, target)
            self.bus.emit("rollback_finished_host", {"host": host, "to_version": target})
        recovered = await self._await_recovery(ring, plan)
        recovery_s = round(self.time_fn() - t0, 1)
        self.bus.emit("rollback_finished", {"ring": ring.name, "recovery_s": recovery_s,
                                            "recovered": recovered})
        if recovered:
            self.bus.emit("fleet_recovered", {"ring": ring.name, "recovery_s": recovery_s})
            return RunOutcome("rolled_back", plan, f"recovered in {recovery_s}s")
        return RunOutcome("rollback_failed", plan,
                          f"hosts did not return healthy within {plan.rollback_max_s}s")

    async def _diagnose_and_maybe_fix(self, ring, plan: RolloutPlan, breach: str,
                                      directive: PatchDirective,
                                      outcome: RunOutcome) -> RunOutcome:
        """After a successful rollback, the Diagnostician reads the REAL breach
        telemetry (the failing HealthSample stashed during soak) and the available
        builds, then recommends an action. Diagnosis + fix_proposed are always
        emitted as a proposal. The corrective deploy runs ONLY when every guard
        holds: directive.auto_fix AND roll_forward AND medium/high confidence AND
        the recommended_version is actually available. Models reason; this
        deterministic code enforces and deploys (through the existing typed
        Deployer). No diagnose_fn injected -> the M1/M2 path is untouched."""
        if self.diagnose_fn is None:
            return outcome

        breached_host = ring.hosts[0]
        failed_sample = self._breach_samples.get(breached_host)
        last_good = self._last_good.get(breached_host) or plan.rollback_to
        diagnosis: Diagnosis = await self.diagnose_fn(
            breach_reason=breach,
            failed_sample=failed_sample,
            last_good=last_good,
            target_version=plan.target_version,
            available_versions=list(self.available_versions),
        )
        self.bus.emit("diagnosis", diagnosis.model_dump())
        self.bus.emit("fix_proposed", {
            "version": diagnosis.recommended_version,
            "reason": diagnosis.rationale,
        })

        eligible = (
            directive.auto_fix
            and diagnosis.recommended_action == "roll_forward"
            and diagnosis.confidence in {"medium", "high"}
            and diagnosis.recommended_version in self.available_versions
        )
        if not eligible:
            return outcome  # proposal only — stay at rolled_back
        return await self._auto_fix(ring, plan, diagnosis)

    async def _auto_fix(self, ring, plan: RolloutPlan,
                        diagnosis: Diagnosis) -> RunOutcome:
        """Deploy the diagnosed roll-forward build to the breached ring's hosts via
        the existing Deployer, then reuse _await_recovery to verify the fleet goes
        green. Emits fix_deploying/fix_deployed per host and fleet_fixed on success;
        on failure (never recovers) the run stays in rollback territory."""
        version = diagnosis.recommended_version
        t0 = self.time_fn()
        for host in ring.hosts:
            self.bus.emit("fix_deploying", {"host": host, "version": version})
            await asyncio.to_thread(self.deployer.deploy_version, host, version)
            self.bus.emit("fix_deployed", {"host": host, "version": version})
        fixed = await self._await_recovery(ring, plan)
        total_s = round(self.time_fn() - t0, 1)
        if fixed:
            self.bus.emit("fleet_fixed", {"version": version, "total_s": total_s})
            return RunOutcome("auto_fixed", plan,
                              f"auto-healed to {version} in {total_s}s")
        # terminal failure state — emit so the dashboard/front-end can resolve the
        # "fixing" animation instead of pulsing forever.
        self.bus.emit("fix_failed", {"version": version, "total_s": total_s})
        return RunOutcome("auto_fix_failed", plan,
                          f"fix {version} did not return healthy within "
                          f"{plan.rollback_max_s}s")

    async def _await_recovery(self, ring, plan: RolloutPlan) -> bool:
        elapsed = 0
        while elapsed <= plan.rollback_max_s:
            ok = True
            for host in ring.hosts:
                s = await asyncio.to_thread(self.health.get_health, host)
                evals = evaluate_gates(plan.health_gates, s)
                self.bus.emit("recovery_sample", {
                    "host": host, "gates": [e.model_dump() for e in evals]})
                if any(not e.passed for e in evals):
                    ok = False
            if ok:
                return True
            await self.sleep_fn(self.sample_interval_s)
            elapsed += self.sample_interval_s
        return False

    async def _write_report(self, patch_id: str) -> None:
        report = await self.report_fn(patch_id, self._events_log)
        self.reports_dir.mkdir(parents=True, exist_ok=True)
        path = self.reports_dir / f"{patch_id}-report.md"
        path.write_text(report, encoding="utf-8")
        self.bus.emit("report_written", {"path": str(path)})
