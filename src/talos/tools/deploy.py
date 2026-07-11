# src/talos/tools/deploy.py
"""Typed, allowlisted deploy/rollback. Version strings are validated against a
strict pattern before they go anywhere near a script parameter — the agent
cannot smuggle commands through this layer."""
import re
import time

from pydantic import BaseModel

from talos.tools.fleet import FleetTopology
from talos.tools.winrm import Transport

VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")

DEPLOY_SCRIPT = r"""
param([string]$ServiceName, [string]$Version, [string]$InstallDir)
$staged = Join-Path $InstallDir "dist\v$Version\$ServiceName.exe"
if (-not (Test-Path $staged)) { Write-Error "staged build not found: $staged"; exit 1 }
Stop-Service -Name $ServiceName -Force -ErrorAction SilentlyContinue
Start-Sleep -Seconds 2
Copy-Item $staged (Join-Path $InstallDir "$ServiceName.exe") -Force
Start-Service -Name $ServiceName
"deployed"
"""


class DeployError(Exception):
    pass


class DeployResult(BaseModel):
    host: str
    requested_version: str
    verified_version: str
    elapsed_s: float


def default_version_get(url: str, timeout: float) -> tuple[int, str]:
    import httpx
    try:
        r = httpx.get(url, timeout=timeout)
        return r.status_code, r.text.strip()
    except httpx.HTTPError:
        return 0, ""


class Deployer:
    def __init__(self, topology: FleetTopology, transport: Transport,
                 version_get=default_version_get, retries: int = 5, retry_wait_s: float = 2.0,
                 sleep_fn=time.sleep):
        self.topology = topology
        self.transport = transport
        self.version_get = version_get
        self.retries = retries
        self.retry_wait_s = retry_wait_s
        # Injectable seam (mirrors Orchestrator.sleep_fn). deploy_version runs in a
        # worker thread via asyncio.to_thread, so a sync sleep is fine there.
        self.sleep_fn = sleep_fn

    def deploy_version(self, host: str, version: str) -> DeployResult:
        if not VERSION_RE.match(version):
            raise DeployError(f"invalid version string: {version!r}")
        start = time.monotonic()
        ip = self.topology.ip_of(host)
        svc = self.topology.service
        result = self.transport.run(ip, DEPLOY_SCRIPT, {
            "ServiceName": svc.name, "Version": version, "InstallDir": svc.install_dir,
        })
        if not result.ok:
            raise DeployError(f"{host}: deploy script failed: {result.stderr}")
        observed = ""
        for attempt in range(self.retries):
            _, observed = self.version_get(f"http://{ip}:{svc.port}/version", 2.0)
            if observed == version:
                break
            if attempt < self.retries - 1:
                self.sleep_fn(self.retry_wait_s)
        if observed != version:
            raise DeployError(f"{host}: version mismatch after deploy: "
                              f"wanted {version}, got {observed!r}")
        return DeployResult(host=host, requested_version=version,
                            verified_version=observed,
                            elapsed_s=round(time.monotonic() - start, 1))

    def get_version(self, host: str) -> str:
        """Current running version per the service's /version endpoint, "" if unreachable."""
        ip = self.topology.ip_of(host)
        _, version = self.version_get(f"http://{ip}:{self.topology.service.port}/version", 2.0)
        return version

    def rollback(self, host: str, to_version: str) -> DeployResult:
        return self.deploy_version(host, to_version)
