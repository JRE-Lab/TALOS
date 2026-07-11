# tests/test_diagnostician.py
"""Prompt-construction tests for the Diagnostician agent. Never calls the API."""
from talos.agents.diagnostician import build_diagnosis_prompt


def test_diagnosis_prompt_includes_breach_gate_sample_versions_and_available(sick_sample):
    failed = sick_sample("TALOS-CANARY")
    prompt = build_diagnosis_prompt(
        breach_reason="http_health gate failed: http 500",
        failed_sample=failed,
        last_good="2.1.4",
        target_version="2.1.5",
        available_versions=["2.1.3", "2.1.4", "2.1.5", "2.1.6"],
    )
    # the failed gate / breach reason is present
    assert "http_health" in prompt
    # the observed 500 + memory climb from the sick sample is present
    assert "500" in prompt
    assert "900" in prompt  # sick_sample memory_mb
    # target (regressed) and last-good versions are present
    assert "2.1.5" in prompt
    assert "2.1.4" in prompt
    # the available builds list is present so it can recommend 2.1.6
    assert "2.1.6" in prompt
    assert "Available builds" in prompt
