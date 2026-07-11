# tests/test_schemas.py
import pytest
from pydantic import ValidationError

from talos.schemas import (
    HealthGate, Ring, RolloutPlan, PatchDirective, HealthSample, GateEvaluation,
    load_directive,
)


def test_health_gate_rejects_unknown_metric():
    with pytest.raises(ValidationError):
        HealthGate(metric="cpu_temp", comparator="lt", threshold=90, window_s=60)


def test_rollout_plan_roundtrip():
    plan = RolloutPlan(
        patch_id="s1", target_version="2.1.4",
        rings=[Ring(name="canary", hosts=["TALOS-CANARY"], soak_s=120, approval_required=False)],
        health_gates=[HealthGate(metric="http_health", comparator="eq", threshold=200, window_s=120)],
        rollback_to="2.1.3", rollback_max_s=60, rationale="test",
    )
    assert RolloutPlan.model_validate_json(plan.model_dump_json()) == plan


def test_load_directive(tmp_path):
    p = tmp_path / "s1.yaml"
    p.write_text(
        "patch_id: s1-fleetservice-214\n"
        "service: FleetService\n"
        "target_version: '2.1.4'\n"
        "urgency: normal\n"
        "notes: routine\n"
    )
    d = load_directive(p)
    assert d.target_version == "2.1.4"
    assert d.urgency == "normal"


def test_load_directive_reads_utf8_regardless_of_locale(tmp_path):
    """Path.read_text() defaults to cp1252 on Windows; directives are UTF-8."""
    p = tmp_path / "s1.yaml"
    p.write_text(
        "patch_id: s1\nservice: FleetService\ntarget_version: '2.1.4'\n"
        "notes: déployé — sí ✓\n", encoding="utf-8")
    assert load_directive(p).notes == "déployé — sí ✓"


def test_directive_rejects_bad_urgency(tmp_path):
    p = tmp_path / "bad.yaml"
    p.write_text("patch_id: x\nservice: FleetService\ntarget_version: '1'\nurgency: yolo\n")
    with pytest.raises(ValidationError):
        load_directive(p)


from talos.schemas import Objection, CriticVerdict


def test_objection_requires_evidence_and_severity():
    o = Objection(severity="block", claim="R1A and R1B patched together",
                  evidence="topology.hosts[TALOS-R1A].ha_pair=TALOS-R1B",
                  required_change="split the HA pair across soak or sub-rings")
    assert o.severity == "block"

    with pytest.raises(ValidationError):
        Objection(severity="catastrophe", claim="x", evidence="y", required_change="z")


def test_critic_verdict_roundtrip():
    v = CriticVerdict(approved=False, objections=[
        Objection(severity="block", claim="no soak", evidence="policy.min_soak_s=120",
                  required_change="soak >= 120s"),
    ])
    assert CriticVerdict.model_validate_json(v.model_dump_json()) == v
    assert not v.approved


def test_critic_verdict_approved_has_no_objections_by_default():
    v = CriticVerdict(approved=True)
    assert v.approved and v.objections == []


from talos.schemas import BlastRadiusForecast, Diagnosis


def test_blast_radius_forecast_roundtrip():
    f = BlastRadiusForecast(
        rings=[{"name": "canary", "host_count": 1, "hosts": ["TALOS-CANARY"]}],
        worst_case_hosts=1, est_recovery_s=10.0, rationale="canary isolates blast radius")
    assert BlastRadiusForecast.model_validate_json(f.model_dump_json()) == f


def test_diagnosis_rejects_bad_action():
    with pytest.raises(ValidationError):
        Diagnosis(host="h", failed_gate="http_health", signature="500s+mem",
                  root_cause="leak", recommended_action="nuke", recommended_version="2.1.6",
                  confidence="high", rationale="r")


def test_diagnosis_ok():
    d = Diagnosis(host="TALOS-CANARY", failed_gate="http_health",
                  signature="http 500 + memory climb ~45s post-deploy",
                  root_cause="memory-leak regression in 2.1.5",
                  recommended_action="roll_forward", recommended_version="2.1.6",
                  confidence="high", rationale="next available build is the patched fix")
    assert d.recommended_action == "roll_forward"
