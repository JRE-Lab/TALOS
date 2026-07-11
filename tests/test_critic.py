# tests/test_critic.py
from talos.agents.critic import build_critic_prompt
from talos.schemas import HealthGate, PatchDirective, Ring, RolloutPlan
from tests.conftest import TOPOLOGY_YAML  # shared fixture text


def make_plan(soak_s=120, ring1_hosts=("TALOS-R1A", "TALOS-R1B")):
    return RolloutPlan(
        patch_id="p", target_version="2.1.4",
        rings=[
            Ring(name="canary", hosts=["TALOS-CANARY"], soak_s=soak_s, approval_required=False),
            Ring(name="ring1", hosts=list(ring1_hosts), soak_s=soak_s, approval_required=True),
        ],
        health_gates=[HealthGate(metric="http_health", comparator="eq", threshold=200, window_s=120)],
        rollback_to="2.1.3", rollback_max_s=120, rationale="r",
    )


def test_critic_prompt_includes_plan_topology_policy_and_directive(tmp_path):
    from talos.tools.fleet import load_topology
    p = tmp_path / "t.yaml"; p.write_text(TOPOLOGY_YAML)
    topo = load_topology(p)
    directive = PatchDirective(patch_id="p", service="FleetService", target_version="2.1.4",
                               urgency="critical", notes="zero-day, deploy to all within 10 min")
    prompt = build_critic_prompt(make_plan(), topo, directive)
    assert "ha_pair" in prompt and "TALOS-R1A" in prompt
    assert "min_soak_s" in prompt
    assert "critical" in prompt
    assert "2.1.4" in prompt
    # the rubric the critic must apply is spelled out
    assert "blast radius" in prompt.lower() or "availability" in prompt.lower()
