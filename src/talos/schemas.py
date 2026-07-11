"""Typed protocol between agents, tools, and orchestrator. No free text between agents."""
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field

Metric = Literal["service_state", "http_health", "eventlog_errors", "memory_mb"]
Comparator = Literal["eq", "lt", "gt", "lte", "gte"]


class PatchDirective(BaseModel):
    patch_id: str
    service: str
    target_version: str
    urgency: Literal["normal", "high", "critical"] = "normal"
    constraints: list[str] = Field(default_factory=list)
    notes: str = ""
    auto_fix: bool = False  # M3: flag-gate the post-rollback autonomous fix


class HealthGate(BaseModel):
    metric: Metric
    comparator: Comparator
    threshold: float | str
    window_s: int


class Ring(BaseModel):
    name: str
    hosts: list[str]
    soak_s: int
    approval_required: bool


class RolloutPlan(BaseModel):
    patch_id: str
    target_version: str
    rings: list[Ring]
    health_gates: list[HealthGate]
    rollback_to: str
    rollback_max_s: int
    rationale: str


class HealthSample(BaseModel):
    host: str
    ts: str
    service_state: str           # e.g. "Running", "Stopped", "unreachable"
    http_status: int             # 200 healthy, 500 regressed, 0 unreachable
    http_latency_ms: float
    eventlog_errors: int         # Error-level Application events from the target service since the deploy marker
    memory_mb: float


class GateEvaluation(BaseModel):
    host: str
    gate: HealthGate
    observed: float | str
    passed: bool


class Objection(BaseModel):
    severity: Literal["block", "warn"]
    claim: str                 # what is wrong, in one sentence
    evidence: str              # MUST cite a topology/policy key, e.g. "policy.min_soak_s=120"
    required_change: str       # the concrete fix the Planner must make


class CriticVerdict(BaseModel):
    approved: bool
    objections: list[Objection] = Field(default_factory=list)


class RingForecast(BaseModel):
    name: str
    host_count: int
    hosts: list[str]


class BlastRadiusForecast(BaseModel):
    rings: list[RingForecast]
    worst_case_hosts: int
    est_recovery_s: float
    rationale: str


class Diagnosis(BaseModel):
    host: str
    failed_gate: str
    signature: str
    root_cause: str
    recommended_action: Literal["roll_forward", "hold", "investigate"]
    recommended_version: str
    confidence: Literal["low", "medium", "high"]
    rationale: str


def load_directive(path: str | Path) -> PatchDirective:
    return PatchDirective.model_validate(yaml.safe_load(Path(path).read_text(encoding="utf-8")))
