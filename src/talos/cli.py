# src/talos/cli.py
import asyncio
import os
from pathlib import Path

import typer
from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parents[2]  # src/talos/cli.py -> repo root

app = typer.Typer(no_args_is_help=True)
audit_app = typer.Typer()
app.add_typer(audit_app, name="audit")


@app.command()
def run(directive: Path,
        auto_approve: bool = typer.Option(None, help="Override AUTO_APPROVE env"),
        ui: bool = typer.Option(True, help="Serve the dashboard during the run"),
        topology: Path = typer.Option(
            Path("lab/topology.yaml"), "--topology",
            help="Fleet topology file. Use lab/topology-noha.yaml for the S2 "
                 "evidence-contrast (same directive, no HA-pair tag -> Critic approves).")):
    """Execute a patch directive end-to-end against the fleet."""
    load_dotenv()
    if not directive.exists():
        typer.echo(f"directive not found: {directive}")
        raise typer.Exit(2)
    auto = auto_approve if auto_approve is not None \
        else os.environ.get("AUTO_APPROVE", "false").lower() == "true"
    if not ui and not auto:
        typer.echo("error: --no-ui without auto-approve would deadlock at the first "
                   "approval gate (approvals only arrive via the dashboard). "
                   "Keep the UI enabled, or pass --auto-approve / AUTO_APPROVE=true.")
        raise typer.Exit(2)
    if not topology.exists():
        typer.echo(f"topology not found: {topology}")
        raise typer.Exit(2)
    from talos.run import execute  # assembled in Task 12 (wires UI + orchestrator)
    outcome = asyncio.run(execute(directive, auto_approve=auto, serve_ui=ui,
                                  topology_path=topology))
    typer.echo(f"outcome: {outcome.status} {outcome.detail}")
    raise typer.Exit(0 if outcome.status == "success" else 1)


@audit_app.command("verify")
def audit_verify(path: Path = typer.Argument(Path("audit/audit.jsonl"))):
    """Recompute the hash chain; FAIL if any byte was tampered."""
    from talos.audit.hashchain import HashChain
    if not path.exists():
        typer.echo(f"FAIL - audit log not found: {path}")
        raise typer.Exit(1)
    ok, bad_seq = HashChain(path).verify()
    if ok:
        typer.echo(f"OK - chain intact ({path})")
        raise typer.Exit(0)
    typer.echo(f"FAIL - chain broken at seq {bad_seq} ({path})")
    raise typer.Exit(1)


@app.command("verify-lab")
def verify_lab(topology: Path = typer.Argument(Path("lab/topology.yaml"))):
    """Live WinRM + HTTP reachability check for every host in the topology."""
    load_dotenv()
    from talos.tools.fleet import load_topology
    from talos.tools.health import HealthChecker
    from talos.tools.winrm import PsrpTransport, TransportError
    topo = load_topology(topology)
    hc = HealthChecker(topo, PsrpTransport())
    failures = 0
    for h in topo.hosts:
        try:
            s = hc.get_health(h.name)
            typer.echo(f"{h.name:14} {h.ip:15} svc={s.service_state:10} "
                       f"http={s.http_status} mem={s.memory_mb}MB")
        except TransportError as exc:
            typer.echo(f"{h.name:14} {h.ip:15} UNREACHABLE: {exc}")
            failures += 1
    raise typer.Exit(1 if failures else 0)


@app.command()
def reset():
    """Restore all VMs to the pre-demo checkpoint (lab/reset-fleet.ps1)."""
    import subprocess
    script = REPO_ROOT / "lab" / "reset-fleet.ps1"
    r = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                        "-File", str(script)])
    raise typer.Exit(r.returncode)
