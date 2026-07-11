# src/talos/agents/operator.py
"""The M1 single agent: authors the RolloutPlan (structured output) and writes the
post-deploy report. Execution is deterministic orchestrator code — the model
writes policy, code enforces it."""
import json
import os

from agents import Agent, Runner

from talos.schemas import Objection, PatchDirective, RolloutPlan
from talos.tools.fleet import FleetTopology

OPERATOR_INSTRUCTIONS = """You are TALOS, an autonomous patch-rollout operator for a Windows fleet.
You author ring-based rollout plans. Rules you must always follow:
- Order rings by blast radius: canary first, then wider rings.
- Never schedule both members of an HA pair in a way that violates availability; they share a ring but the plan must respect the policy soak minimum so regressions are caught at the canary.
- Soak every ring for at least the policy minimum (min_soak_s).
- Health gates must cover: service_state eq Running, http_health eq 200, eventlog_errors lte 2, memory_mb lt 300.
- rollback_to must be the concrete version string currently deployed on the fleet (e.g. "2.1.3"), never a description.
- Ring transitions after the canary require human approval (approval_required: true).
Be conservative: a missed soak window costs minutes; a bad rollout costs the fleet."""


def build_planning_prompt(directive: PatchDirective, topology: FleetTopology,
                          objections: list["Objection"] | None = None) -> str:
    base = (
        "Author a RolloutPlan for this directive.\n\n"
        f"DIRECTIVE:\n{directive.model_dump_json(indent=2)}\n\n"
        f"FLEET TOPOLOGY (ground truth, includes ha_pair relationships):\n"
        f"{topology.model_dump_json(indent=2)}\n\n"
        f"POLICY: min_soak_s={topology.policy.min_soak_s}\n"
    )
    if objections:
        from json import dumps
        items = dumps([o.model_dump() for o in objections], indent=2)
        base += (
            "\nYOUR PREVIOUS PLAN WAS BLOCKED BY THE CRITIC. "
            "Revise to resolve every objection below; keep everything else the same:\n"
            f"OBJECTIONS:\n{items}\n"
        )
    return base


def build_report_prompt(patch_id: str, events: list[dict]) -> str:
    return (
        f"Write a concise post-deployment report (markdown) for patch {patch_id}. "
        "Sections: Summary, Timeline, Health, Outcome. Base it ONLY on this event log:\n"
        + json.dumps(events, indent=2)
    )


def planner_agent() -> Agent:
    return Agent(
        name="TALOS Operator",
        instructions=OPERATOR_INSTRUCTIONS,
        model=os.environ.get("TALOS_PLANNER_MODEL", "gpt-5"),
        output_type=RolloutPlan,
    )


def reporter_agent() -> Agent:
    return Agent(
        name="TALOS Reporter",
        instructions="You write terse, factual operations reports in markdown.",
        model=os.environ.get("TALOS_AUDITOR_MODEL", "gpt-5-mini"),
    )


async def author_plan(directive: PatchDirective, topology: FleetTopology,
                      objections: list["Objection"] | None = None) -> RolloutPlan:
    result = await Runner.run(
        planner_agent(), build_planning_prompt(directive, topology, objections))
    return result.final_output


async def write_report(patch_id: str, events: list[dict]) -> str:
    result = await Runner.run(reporter_agent(), build_report_prompt(patch_id, events))
    return result.final_output
