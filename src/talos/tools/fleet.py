"""Fleet inventory from lab/topology.yaml — the ground truth the Planner reads
and (M2) the Critic cites when it objects."""
from pathlib import Path

import yaml
from pydantic import BaseModel


class Host(BaseModel):
    name: str
    ip: str
    ring: str
    ha_pair: str | None = None


class ServiceInfo(BaseModel):
    name: str
    port: int
    install_dir: str


class Policy(BaseModel):
    min_soak_s: int


class FleetTopology(BaseModel):
    service: ServiceInfo
    policy: Policy
    hosts: list[Host]

    def host(self, name: str) -> Host:
        for h in self.hosts:
            if h.name == name:
                return h
        raise KeyError(name)

    def ip_of(self, name: str) -> str:
        return self.host(name).ip


def load_topology(path: str | Path) -> FleetTopology:
    return FleetTopology.model_validate(yaml.safe_load(Path(path).read_text(encoding="utf-8")))
