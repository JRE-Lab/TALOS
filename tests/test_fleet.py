import pytest

from talos.tools.fleet import load_topology
from tests.conftest import TOPOLOGY_YAML


def test_load_topology(topo):
    assert len(topo.hosts) == 3
    assert topo.host("TALOS-R1A").ha_pair == "TALOS-R1B"
    assert topo.policy.min_soak_s == 120


def test_ip_lookup(topo):
    assert topo.ip_of("TALOS-CANARY") == "192.168.66.10"


def test_unknown_host_raises(topo):
    with pytest.raises(KeyError):
        topo.host("NOPE")


def test_load_topology_reads_utf8_regardless_of_locale(tmp_path):
    """Path.read_text() defaults to cp1252 on Windows; topology is UTF-8."""
    p = tmp_path / "topology.yaml"
    p.write_text(TOPOLOGY_YAML.replace("FleetService", "FleetService-β"),
                 encoding="utf-8")
    assert load_topology(p).service.name == "FleetService-β"
