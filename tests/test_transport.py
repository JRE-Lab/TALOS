import pytest

from talos.tools.winrm import FakeTransport, PSResult, TransportError


def test_fake_transport_returns_queued_result_and_logs_call():
    t = FakeTransport()
    t.queue(PSResult(stdout='{"ok": true}', stderr="", rc=0))
    result = t.run("TALOS-CANARY", "Get-Service FleetService", {"Name": "FleetService"})
    assert result.stdout == '{"ok": true}'
    assert t.calls == [("TALOS-CANARY", "Get-Service FleetService", {"Name": "FleetService"})]


def test_fake_transport_raises_when_exhausted():
    with pytest.raises(TransportError):
        FakeTransport().run("h", "script", None)


def test_fake_transport_can_simulate_failure():
    t = FakeTransport()
    t.queue(PSResult(stdout="", stderr="access denied", rc=1))
    result = t.run("h", "s", None)
    assert result.rc == 1 and not result.ok
