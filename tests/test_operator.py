# tests/test_operator.py
from talos.agents.operator import build_planning_prompt, build_report_prompt
from talos.schemas import Objection, PatchDirective


def test_planning_prompt_includes_directive_topology_and_policy(topo):
    d = PatchDirective(patch_id="s1", service="FleetService", target_version="2.1.4")
    prompt = build_planning_prompt(d, topo)
    assert "2.1.4" in prompt
    assert "TALOS-R1A" in prompt and "ha_pair" in prompt
    assert "min_soak_s" in prompt
    assert "canary" in prompt.lower()


def test_report_prompt_includes_events():
    events = [{"kind": "deploy_started", "ts": "t", "data": {"host": "h"}}]
    prompt = build_report_prompt("s1", events)
    assert "deploy_started" in prompt and "s1" in prompt


def test_planning_prompt_without_objections_has_no_revision_section(tmp_path):
    from tests.conftest import TOPOLOGY_YAML
    from talos.tools.fleet import load_topology
    p = tmp_path / "t.yaml"; p.write_text(TOPOLOGY_YAML)
    topo = load_topology(p)
    d = PatchDirective(patch_id="p", service="FleetService", target_version="2.1.4")
    assert "OBJECTIONS" not in build_planning_prompt(d, topo)


def test_planning_prompt_with_objections_lists_required_changes(tmp_path):
    from tests.conftest import TOPOLOGY_YAML
    from talos.tools.fleet import load_topology
    p = tmp_path / "t.yaml"; p.write_text(TOPOLOGY_YAML)
    topo = load_topology(p)
    d = PatchDirective(patch_id="p", service="FleetService", target_version="2.1.4")
    objs = [Objection(severity="block", claim="HA pair simultaneous",
                      evidence="topology.hosts[TALOS-R1A].ha_pair=TALOS-R1B",
                      required_change="do not patch R1A and R1B with zero soak between")]
    prompt = build_planning_prompt(d, topo, objections=objs)
    assert "OBJECTIONS" in prompt
    assert "HA pair simultaneous" in prompt
    assert "do not patch R1A and R1B" in prompt
