# src/talos/tools/health.py
"""Health telemetry: VM-side facts over the transport, /health probed from the host.
Event-log errors are counted since the per-host deploy marker → gates see deltas."""
import json
import time
from datetime import datetime, timezone

from talos.schemas import HealthSample
from talos.tools.fleet import FleetTopology
from talos.tools.winrm import Transport

VM_HEALTH_SCRIPT = r"""
param([string]$ServiceName, [string]$SinceIso)
$svc = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
$state = if ($svc) { $svc.Status.ToString() } else { 'NotInstalled' }
$since = if ($SinceIso) { [datetime]::Parse($SinceIso).ToUniversalTime() } else { (Get-Date).AddMinutes(-5).ToUniversalTime() }
# Count Error-level (Level 2) Application events FROM THE TARGET SERVICE only,
# scoped by ProviderName. Counting the whole Application log trips on unrelated
# OS noise (e.g. Security-SPP license-activation errors on an offline eval VM),
# which is not a signal about the patched service's health.
$errors = @(Get-WinEvent -FilterHashtable @{LogName='Application'; ProviderName=$ServiceName; Level=2; StartTime=$since} -ErrorAction SilentlyContinue).Count
$proc = Get-Process -Name $ServiceName -ErrorAction SilentlyContinue
$mem = if ($proc) { [math]::Round($proc.WorkingSet64 / 1MB, 1) } else { 0 }
@{ service_state = $state; eventlog_errors = $errors; memory_mb = $mem } | ConvertTo-Json -Compress
"""


def default_http_get(url: str, timeout: float) -> tuple[int, float]:
    import httpx
    start = time.monotonic()
    try:
        r = httpx.get(url, timeout=timeout)
        return r.status_code, (time.monotonic() - start) * 1000
    except httpx.HTTPError:
        return 0, (time.monotonic() - start) * 1000


class HealthChecker:
    def __init__(self, topology: FleetTopology, transport: Transport, http_get=default_http_get):
        self.topology = topology
        self.transport = transport
        self.http_get = http_get
        self._markers: dict[str, str] = {}

    def marker(self, host: str) -> str | None:
        return self._markers.get(host)

    def capture_baseline(self, host: str) -> HealthSample:
        self._markers[host] = datetime.now(timezone.utc).isoformat()
        return self.get_health(host)

    def get_health(self, host: str) -> HealthSample:
        ip = self.topology.ip_of(host)
        svc = self.topology.service
        result = self.transport.run(ip, VM_HEALTH_SCRIPT, {
            "ServiceName": svc.name,
            "SinceIso": self._markers.get(host, ""),
        })
        # rc!=0, empty stdout, or non-JSON stdout (PSRP joins all output objects)
        # all collapse to the "unreachable" sentinel that gates breach on.
        vm = {"service_state": "unreachable", "eventlog_errors": 0, "memory_mb": 0}
        if result.ok and result.stdout:
            try:
                vm = json.loads(result.stdout)
            except json.JSONDecodeError:
                pass
        status, latency = self.http_get(f"http://{ip}:{svc.port}/health", 2.0)
        return HealthSample(
            host=host, ts=datetime.now(timezone.utc).isoformat(),
            service_state=vm["service_state"], http_status=status,
            http_latency_ms=round(latency, 1),
            eventlog_errors=vm["eventlog_errors"], memory_mb=vm["memory_mb"],
        )
