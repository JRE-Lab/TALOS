"""Transport abstraction. The agent never sees this layer — tools call it with
explicit param() declarations forwarded as PSRP parameters (the FSToolkit
@PSBoundParameters lesson: never string-interpolate values into scripts)."""
import os
from typing import Protocol

from pydantic import BaseModel


class PSResult(BaseModel):
    stdout: str
    stderr: str
    rc: int

    @property
    def ok(self) -> bool:
        return self.rc == 0


class TransportError(Exception):
    pass


class Transport(Protocol):
    def run(self, host_ip: str, script: str, params: dict | None = None) -> PSResult: ...


class PsrpTransport:
    """PSRP over WinRM via pypsrp. Workgroup lab: negotiate auth, no SSL on 5985.
    NOTE: verify exact pypsrp parameter-passing API at implementation time
    (PowerShell.add_script + add_parameters per docs); creds from env only."""

    def __init__(self, username: str | None = None, password: str | None = None):
        self.username = username or os.environ["TALOS_FLEET_USER"]
        self.password = password or os.environ["TALOS_FLEET_PASS"]

    def run(self, host_ip: str, script: str, params: dict | None = None) -> PSResult:
        from pypsrp.powershell import PowerShell, RunspacePool
        from pypsrp.wsman import WSMan

        wsman = WSMan(server=host_ip, username=self.username, password=self.password,
                      ssl=False, auth="negotiate", cert_validation=False,
                      connection_timeout=10)
        try:
            with RunspacePool(wsman) as pool:
                ps = PowerShell(pool)
                ps.add_script(script)
                if params:
                    ps.add_parameters(params)  # pypsrp 0.9.x: takes a dict, not **kwargs
                output = ps.invoke()
                stdout = "\n".join(str(o) for o in output)
                stderr = "\n".join(str(e) for e in ps.streams.error)
                return PSResult(stdout=stdout, stderr=stderr, rc=1 if ps.had_errors else 0)
        except Exception as exc:  # connection-level failure, not script failure
            raise TransportError(f"{host_ip}: {exc}") from exc
        finally:
            wsman.close()


class FakeTransport:
    """Test double: queue PSResults, record every call."""

    def __init__(self):
        self.calls: list[tuple[str, str, dict | None]] = []
        self._queue: list[PSResult] = []

    def queue(self, *results: PSResult) -> None:
        self._queue.extend(results)

    def run(self, host_ip: str, script: str, params: dict | None = None) -> PSResult:
        self.calls.append((host_ip, script, params))
        if not self._queue:
            raise TransportError(f"FakeTransport exhausted (call to {host_ip})")
        return self._queue.pop(0)
