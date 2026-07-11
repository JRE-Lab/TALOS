# tests/test_health.py
import json

from talos.tools.health import HealthChecker
from talos.tools.winrm import PSResult


def vm_json(state="Running", errors=0, mem=85.0) -> str:
    return json.dumps({"service_state": state, "eventlog_errors": errors, "memory_mb": mem})


def fake_http_ok(url: str, timeout: float):
    return 200, 12.5


def fake_http_down(url: str, timeout: float):
    return 0, 0.0


def test_get_health_combines_vm_and_http(topo, fake_transport):
    fake_transport.queue(PSResult(stdout=vm_json(), stderr="", rc=0))
    hc = HealthChecker(topo, fake_transport, http_get=fake_http_ok)
    s = hc.get_health("TALOS-CANARY")
    assert s.service_state == "Running" and s.http_status == 200 and s.memory_mb == 85.0
    host_ip, script, params = fake_transport.calls[0]
    assert host_ip == "192.168.66.10"
    assert params["ServiceName"] == "FleetService"


def test_get_health_unreachable_http(topo, fake_transport):
    fake_transport.queue(PSResult(stdout=vm_json(state="Stopped"), stderr="", rc=0))
    hc = HealthChecker(topo, fake_transport, http_get=fake_http_down)
    s = hc.get_health("TALOS-CANARY")
    assert s.http_status == 0 and s.service_state == "Stopped"


def test_get_health_nonzero_rc_falls_back_to_unreachable(topo, fake_transport):
    fake_transport.queue(PSResult(stdout="", stderr="access denied", rc=1))
    hc = HealthChecker(topo, fake_transport, http_get=fake_http_down)
    s = hc.get_health("TALOS-CANARY")
    assert s.service_state == "unreachable"
    assert s.eventlog_errors == 0 and s.memory_mb == 0


def test_get_health_empty_stdout_falls_back_to_unreachable(topo, fake_transport):
    fake_transport.queue(PSResult(stdout="", stderr="", rc=0))
    hc = HealthChecker(topo, fake_transport, http_get=fake_http_down)
    s = hc.get_health("TALOS-CANARY")
    assert s.service_state == "unreachable"


def test_get_health_non_json_stdout_falls_back_to_unreachable(topo, fake_transport):
    # PSRP joins all output objects into stdout; a stray Write-Output breaks JSON parsing.
    fake_transport.queue(PSResult(stdout="WARNING: profile loaded\nnot-json", stderr="", rc=0))
    hc = HealthChecker(topo, fake_transport, http_get=fake_http_down)
    s = hc.get_health("TALOS-CANARY")
    assert s.service_state == "unreachable"
    assert s.eventlog_errors == 0 and s.memory_mb == 0


def test_capture_baseline_sets_marker(topo, fake_transport):
    fake_transport.queue(PSResult(stdout=vm_json(), stderr="", rc=0))
    hc = HealthChecker(topo, fake_transport, http_get=fake_http_ok)
    baseline = hc.capture_baseline("TALOS-CANARY")
    assert baseline.host == "TALOS-CANARY"
    assert hc.marker("TALOS-CANARY") is not None  # subsequent error counts are deltas
