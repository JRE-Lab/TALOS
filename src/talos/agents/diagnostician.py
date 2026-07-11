# src/talos/agents/diagnostician.py
"""The Diagnostician: reasons over REAL breach telemetry after an auto-rollback.
It reads which gate failed, the observed health sample vs the regressed version,
and the list of available builds, then names a root cause + signature and
recommends an action (roll_forward / hold / investigate). It reasons; the
deterministic orchestrator enforces and deploys. Never sees live VMs directly."""
import os

from agents import Agent, Runner

from talos.schemas import Diagnosis, HealthSample

DIAGNOSTICIAN_INSTRUCTIONS = """You are the TALOS Diagnostician. A deployment just breached a
health gate and was auto-rolled-back. Read the breach evidence (which gate failed, the observed
health sample vs baseline, the version that regressed) and the list of available builds. Name the
most likely root cause and a signature, then recommend an action:
- roll_forward to a newer AVAILABLE build if one is likely the fix (e.g. the next patch version),
- hold at the last-good version if no fix is available,
- investigate if the cause is unclear.
recommended_version MUST be one of the available_versions (or the last-good if holding). Be precise
and honest about confidence. You reason; deterministic code will enforce/deploy."""


def build_diagnosis_prompt(breach_reason: str, failed_sample: HealthSample, last_good: str,
                           target_version: str, available_versions: list[str]) -> str:
    return (
        f"BREACH: {breach_reason}\n"
        f"FAILED HEALTH SAMPLE:\n{failed_sample.model_dump_json(indent=2)}\n"
        f"Regressed version: {target_version}; rolled back to last-good: {last_good}\n"
        f"Available builds: {available_versions}\n"
        "Diagnose the root cause and recommend an action + version."
    )


def diagnostician_agent() -> Agent:
    return Agent(
        name="TALOS Diagnostician",
        instructions=DIAGNOSTICIAN_INSTRUCTIONS,
        model=os.environ.get("TALOS_CRITIC_MODEL", "gpt-5"),
        output_type=Diagnosis,
    )


async def diagnose(breach_reason: str, failed_sample: HealthSample, last_good: str,
                   target_version: str, available_versions: list[str]) -> Diagnosis:
    result = await Runner.run(
        diagnostician_agent(),
        build_diagnosis_prompt(breach_reason, failed_sample, last_good,
                               target_version, available_versions),
    )
    return result.final_output
