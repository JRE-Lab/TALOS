# src/talos/run.py
"""Assembly: directive -> topology + PsrpTransport + Deployer + HealthChecker +
EventBus sinks (console, JSONL, audit hash chain, dashboard state, SSE broadcast)
+ ApprovalGate + agent plan/report fns -> Orchestrator.run, with the dashboard
served on 127.0.0.1:8765 as an asyncio task in the same loop."""
import asyncio
from pathlib import Path

from talos.agents.critic import review_plan
from talos.agents.diagnostician import diagnose
from talos.agents.operator import author_plan, write_report
from talos.audit.hashchain import HashChain
from talos.events import Event, EventBus, JsonlSink
from talos.orchestrator import ApprovalGate, Orchestrator, RunOutcome
from talos.schemas import load_directive
from talos.tools.deploy import Deployer
from talos.tools.fleet import load_topology
from talos.tools.health import HealthChecker
from talos.tools.winrm import PsrpTransport

UI_HOST = "127.0.0.1"
UI_PORT = 8765
DIST_DIR = Path("fleetservice/dist")


def available_versions(dist_dir: str | Path = DIST_DIR) -> list[str]:
    """The build menu the Diagnostician picks a roll-forward target from: the
    sorted directory names under fleetservice/dist/ with the leading 'v' stripped
    (e.g. ['2.1.3','2.1.4','2.1.5','2.1.6']). Plain filesystem listing — no model,
    no network. Missing dir yields []; non-directory entries are ignored."""
    root = Path(dist_dir)
    if not root.is_dir():
        return []
    return sorted(d.name[1:] if d.name.startswith("v") else d.name
                  for d in root.iterdir() if d.is_dir())


def _console_sink(ev: Event) -> None:
    print(f"[{ev.ts}] {ev.kind} {ev.data}")


def _make_server(app):
    import uvicorn
    return uvicorn.Server(uvicorn.Config(
        app, host=UI_HOST, port=UI_PORT, log_level="warning"))


async def _serve_guarded(server) -> BaseException | None:
    """Run uvicorn, returning (not raising) whatever kills it — startup failures
    sys.exit(1) inside the task and must never clobber the run outcome."""
    try:
        await server.serve()
    except BaseException as exc:  # SystemExit on port-in-use, etc.
        return exc
    return None


async def _watch_interrupt(server) -> None:
    """uvicorn captures SIGINT in the main thread for the whole run; Ctrl+C only
    flips server.should_exit. Poll it so the rollout aborts instead of running on
    headless after the dashboard dies."""
    while not server.should_exit:
        await asyncio.sleep(0.1)


def audit_chain_sink(chain: HashChain):
    """Bus sink that appends every event to the tamper-evident hash chain."""
    return lambda ev: chain.append(actor="orchestrator", action=ev.kind, payload=ev.data)


async def execute(directive_path: str | Path, *, auto_approve: bool, serve_ui: bool,
                  topology_path: str | Path = "lab/topology.yaml",
                  plan_fn=author_plan, critic_fn=review_plan,
                  report_fn=write_report, diagnose_fn=diagnose) -> RunOutcome:
    directive = load_directive(directive_path)
    topology = load_topology(topology_path)
    transport = PsrpTransport()

    bus = EventBus()
    bus.subscribe(_console_sink)
    bus.subscribe(JsonlSink("audit/events.jsonl"))
    bus.subscribe(audit_chain_sink(HashChain("audit/audit.jsonl")))
    approval = ApprovalGate(auto=auto_approve)

    orchestrator = Orchestrator(
        topology=topology,
        deployer=Deployer(topology, transport),
        health=HealthChecker(topology, transport),
        bus=bus,
        approval=approval,
        plan_fn=plan_fn,
        critic_fn=critic_fn,
        report_fn=report_fn,
        # M3: the autonomous loop. diagnose_fn + available_versions are the only
        # new injection seams; auto_fix rides on the directive into run().
        diagnose_fn=diagnose_fn,
        available_versions=available_versions(),
    )

    server = None
    server_task = None
    if serve_ui:
        from ui.server import Broadcaster, StateStore, create_app

        store = StateStore(hosts=[h.model_dump() for h in topology.hosts])
        broadcaster = Broadcaster()
        bus.subscribe(lambda ev: store.apply(ev.model_dump()))
        bus.subscribe(lambda ev: broadcaster.publish(ev.model_dump()))
        app = create_app(store, approval, broadcaster)
        server = _make_server(app)
        server_task = asyncio.create_task(_serve_guarded(server))
        while not server.started and not server_task.done():
            await asyncio.sleep(0.05)
        if server_task.done():  # startup failed, e.g. port 8765 already bound
            err = server_task.result()
            print(f"warning: dashboard unavailable on {UI_HOST}:{UI_PORT} ({err!r})")
            server = server_task = None
            if not auto_approve:
                reason = ("dashboard failed to start and approvals require it; "
                          "free the port or rerun with --auto-approve")
                bus.emit("run_aborted", {"ring": "", "reason": reason})
                return RunOutcome("aborted_on_error", None, reason)
            print("continuing headless (auto-approve)")
        else:
            print(f"dashboard: http://{UI_HOST}:{UI_PORT}")

    try:
        run_task = asyncio.create_task(orchestrator.run(directive))
        if server is None:
            return await run_task
        interrupt_task = asyncio.create_task(_watch_interrupt(server))
        await asyncio.wait({run_task, interrupt_task},
                           return_when=asyncio.FIRST_COMPLETED)
        if run_task.done():
            interrupt_task.cancel()
            await asyncio.gather(interrupt_task, return_exceptions=True)
            return run_task.result()
        run_task.cancel()  # Ctrl+C: uvicorn caught SIGINT and set should_exit
        await asyncio.gather(run_task, return_exceptions=True)
        reason = "interrupted (Ctrl+C)"
        bus.emit("run_aborted", {"ring": "", "reason": reason})
        return RunOutcome("aborted_on_interrupt", None, reason)
    finally:
        if server is not None:
            server.should_exit = True
            await server_task
