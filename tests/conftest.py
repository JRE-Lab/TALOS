# tests/conftest.py
"""Shared fixtures: fake transport, fleet topology, health-sample factories, gates.
Everything M1 tests share lives here so M2 (critic/monitor) tests can reuse it."""
import pytest

from talos.schemas import HealthGate, HealthSample
from talos.tools.fleet import FleetTopology, load_topology
from talos.tools.winrm import FakeTransport

TOPOLOGY_YAML = """
service:
  name: FleetService
  port: 8080
  install_dir: 'C:\\FleetService'
policy:
  min_soak_s: 120
hosts:
  - name: TALOS-CANARY
    ip: 192.168.66.10
    ring: canary
  - name: TALOS-R1A
    ip: 192.168.66.11
    ring: ring1
    ha_pair: TALOS-R1B
  - name: TALOS-R1B
    ip: 192.168.66.12
    ring: ring1
    ha_pair: TALOS-R1A
"""


@pytest.fixture
def fake_transport() -> FakeTransport:
    return FakeTransport()


@pytest.fixture
def topo(tmp_path) -> FleetTopology:
    p = tmp_path / "topology.yaml"
    p.write_text(TOPOLOGY_YAML)
    return load_topology(p)


def _sample(host: str, **overrides) -> HealthSample:
    base = dict(host=host, ts="t", service_state="Running", http_status=200,
                http_latency_ms=10, eventlog_errors=0, memory_mb=80)
    base.update(overrides)
    return HealthSample(**base)


@pytest.fixture
def healthy_sample():
    """Factory: healthy_sample(host) -> passing HealthSample."""
    return lambda host: _sample(host)


@pytest.fixture
def sick_sample():
    """Factory: sick_sample(host) -> gate-breaching HealthSample."""
    return lambda host: _sample(host, http_status=500, eventlog_errors=9, memory_mb=900)


@pytest.fixture
def gates() -> list[HealthGate]:
    return [HealthGate(metric="http_health", comparator="eq", threshold=200, window_s=60)]
