# tests/test_deploy.py
import pytest

from talos.tools.deploy import DeployError, Deployer
from talos.tools.winrm import PSResult


def fake_version_get(expected: str):
    def _get(url: str, timeout: float):
        return 200, expected
    return _get


def test_deploy_runs_script_and_verifies_version(topo, fake_transport):
    fake_transport.queue(PSResult(stdout="deployed", stderr="", rc=0))
    d = Deployer(topo, fake_transport, version_get=fake_version_get("2.1.4"))
    res = d.deploy_version("TALOS-CANARY", "2.1.4")
    assert res.verified_version == "2.1.4"
    _, _, params = fake_transport.calls[0]
    assert params == {"ServiceName": "FleetService", "Version": "2.1.4",
                      "InstallDir": "C:\\FleetService"}


def test_deploy_rejects_invalid_version_string(topo, fake_transport):
    d = Deployer(topo, fake_transport, version_get=fake_version_get("x"))
    with pytest.raises(DeployError):
        d.deploy_version("TALOS-CANARY", "2.1.4; Remove-Item -Recurse C:\\")


def test_deploy_raises_on_script_failure(topo, fake_transport):
    fake_transport.queue(PSResult(stdout="", stderr="service not found", rc=1))
    d = Deployer(topo, fake_transport, version_get=fake_version_get("2.1.4"))
    with pytest.raises(DeployError, match="service not found"):
        d.deploy_version("TALOS-CANARY", "2.1.4")


def test_deploy_raises_on_version_mismatch_using_injected_sleep(topo, fake_transport):
    fake_transport.queue(PSResult(stdout="deployed", stderr="", rc=0))
    waits = []
    d = Deployer(topo, fake_transport, version_get=fake_version_get("2.1.3"),
                 retries=2, retry_wait_s=2.0, sleep_fn=waits.append)
    with pytest.raises(DeployError, match="version mismatch"):
        d.deploy_version("TALOS-CANARY", "2.1.4")
    assert waits == [2.0]  # injected sleep seam used between probes, no real sleep


def test_rollback_is_deploy_to_target(topo, fake_transport):
    fake_transport.queue(PSResult(stdout="deployed", stderr="", rc=0))
    d = Deployer(topo, fake_transport, version_get=fake_version_get("2.1.3"))
    res = d.rollback("TALOS-CANARY", "2.1.3")
    assert res.verified_version == "2.1.3"


# --- Task 5: capture last-good version at baseline -------------------------
def test_get_version_returns_running_version(topo, fake_transport):
    d = Deployer(topo, fake_transport, version_get=fake_version_get("2.1.3"))
    assert d.get_version("TALOS-CANARY") == "2.1.3"
