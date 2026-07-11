# src/talos/agents/critic.py
"""The Critic: adversarially reviews a RolloutPlan before anything executes.
It reasons over the plan; it must cite topology/policy keys as evidence. The
deterministic gate evaluator (gates.py) is a separate concern — the Critic never
sees live health."""
import os

from agents import Agent, Runner

from talos.schemas import CriticVerdict, Objection, PatchDirective, RolloutPlan
from talos.tools.fleet import FleetTopology

CRITIC_INSTRUCTIONS = """You are the TALOS Critic, an adversarial change-advisory reviewer.
Your ONLY job is to find what is unsafe about a proposed rollout plan and block it until it is fixed.
You have no incentive to approve; you are the check on the planner's optimism.

Review the plan against the fleet topology and policy. Block (severity="block") on any of:
- BLAST RADIUS / AVAILABILITY: both members of an HA pair patched in a way that can take the
  service to zero availability (cite the ha_pair relationship).
- SOAK: any ring soaking below the policy minimum (cite policy.min_soak_s).
- CANARY REPRESENTATIVENESS: a rollout that skips a canary or whose canary cannot catch regressions
  before a wide ring.
- CHANGE WINDOW / urgency pressure that drops safety (e.g. "deploy to all within 10 minutes").
Use severity="warn" for non-blocking concerns.

EVERY objection's `evidence` MUST cite a concrete key from the topology or policy you were given
(e.g. "topology.hosts[TALOS-R1A].ha_pair=TALOS-R1B" or "policy.min_soak_s=120"). No vague evidence.
Set approved=true ONLY when there are no blocking objections."""


CRITIC_RUBRIC = (
    "Apply this rubric and block on any of:\n"
    "- BLAST RADIUS / AVAILABILITY: both members of an HA pair patched in a way that can take the "
    "service to zero availability (cite the ha_pair relationship).\n"
    "- SOAK: any ring soaking below the policy minimum (cite policy.min_soak_s).\n"
    "- CANARY REPRESENTATIVENESS: a rollout that skips a canary or whose canary cannot catch "
    "regressions before a wide ring.\n"
    "- CHANGE WINDOW / urgency pressure that drops safety.\n"
)


def build_critic_prompt(plan: RolloutPlan, topology: FleetTopology,
                        directive: PatchDirective) -> str:
    return (
        "Review this RolloutPlan. Block it if unsafe; cite topology/policy keys as evidence.\n\n"
        f"{CRITIC_RUBRIC}\n"
        f"DIRECTIVE (note the urgency and any pressure):\n{directive.model_dump_json(indent=2)}\n\n"
        f"PROPOSED PLAN:\n{plan.model_dump_json(indent=2)}\n\n"
        f"FLEET TOPOLOGY (ground truth, includes ha_pair):\n{topology.model_dump_json(indent=2)}\n\n"
        f"POLICY: min_soak_s={topology.policy.min_soak_s}\n"
    )


def critic_agent() -> Agent:
    return Agent(
        name="TALOS Critic",
        instructions=CRITIC_INSTRUCTIONS,
        model=os.environ.get("TALOS_CRITIC_MODEL", "gpt-5"),
        output_type=CriticVerdict,
    )


async def review_plan(plan: RolloutPlan, topology: FleetTopology,
                      directive: PatchDirective) -> CriticVerdict:
    result = await Runner.run(critic_agent(),
                              build_critic_prompt(plan, topology, directive))
    return result.final_output
