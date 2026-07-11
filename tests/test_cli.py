# tests/test_cli.py
import subprocess
from pathlib import Path
from types import SimpleNamespace

from typer.testing import CliRunner

from talos.cli import app

runner = CliRunner()


def test_audit_verify_ok(tmp_path):
    from talos.audit.hashchain import HashChain
    p = tmp_path / "audit.jsonl"
    HashChain(p).append(actor="a", action="x", payload={})
    result = runner.invoke(app, ["audit", "verify", str(p)])
    assert result.exit_code == 0
    assert "OK" in result.output


def test_audit_verify_detects_tamper(tmp_path):
    from talos.audit.hashchain import HashChain
    p = tmp_path / "audit.jsonl"
    HashChain(p).append(actor="a", action="x", payload={"k": "value"})
    p.write_text(p.read_text().replace("value", "VALUE"))
    result = runner.invoke(app, ["audit", "verify", str(p)])
    assert result.exit_code == 1
    assert "FAIL" in result.output


def test_audit_verify_fails_on_missing_file(tmp_path):
    result = runner.invoke(app, ["audit", "verify", str(tmp_path / "nope.jsonl")])
    assert result.exit_code == 1
    assert "FAIL" in result.output


def test_run_requires_existing_directive():
    result = runner.invoke(app, ["run", "demo/directives/nope.yaml"])
    assert result.exit_code != 0


def test_run_no_ui_without_auto_approve_fails_fast(tmp_path, monkeypatch):
    """--no-ui kills the only approve() caller (the dashboard endpoint), so
    without auto-approve the run would deadlock at the first gated ring."""
    monkeypatch.chdir(tmp_path)  # no repo .env in scope
    directive = tmp_path / "s1.yaml"
    directive.write_text(
        "patch_id: s1\nservice: FleetService\ntarget_version: '2.1.4'\n")
    result = runner.invoke(
        app, ["run", str(directive), "--no-ui", "--no-auto-approve"])
    assert result.exit_code == 2
    assert "deadlock" in result.output
    assert "--auto-approve" in result.output


def test_reset_uses_execution_policy_bypass_and_anchored_path(monkeypatch):
    """`talos reset` must work from any cwd under the default ExecutionPolicy:
    Bypass flag present, script path absolute and pointing at a real file."""
    calls = {}

    def fake_run(argv, *a, **kw):
        calls["argv"] = argv
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    result = runner.invoke(app, ["reset"])
    assert result.exit_code == 0
    argv = calls["argv"]
    assert "-ExecutionPolicy" in argv and "Bypass" in argv
    script = Path(argv[argv.index("-File") + 1])
    assert script.is_absolute()
    assert script.exists()
    assert script.name == "reset-fleet.ps1"
