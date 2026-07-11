"""Deterministic gate evaluation. The model AUTHORS gates as data; this code ENFORCES them.
No LLM decides whether the fleet is healthy."""
import operator

from talos.schemas import GateEvaluation, HealthGate, HealthSample

_METRIC_ATTR = {
    "service_state": "service_state",
    "http_health": "http_status",
    "eventlog_errors": "eventlog_errors",
    "memory_mb": "memory_mb",
}
_OPS = {"eq": operator.eq, "lt": operator.lt, "gt": operator.gt,
        "lte": operator.le, "gte": operator.ge}


def evaluate_gate(gate: HealthGate, sample: HealthSample) -> GateEvaluation:
    observed = getattr(sample, _METRIC_ATTR[gate.metric])
    threshold = gate.threshold
    try:
        if isinstance(observed, (int, float)) and isinstance(threshold, str):
            threshold = float(threshold)
        passed = _OPS[gate.comparator](observed, threshold)
    except (ValueError, TypeError):
        # Model-authored gate with a type-mismatched threshold (e.g. memory_mb vs
        # "Running", or service_state with lt). Treat as a breach so the run aborts
        # through the normal rollback path instead of crashing mid-soak.
        passed = False
    return GateEvaluation(host=sample.host, gate=gate, observed=observed, passed=passed)


def evaluate_gates(gates: list[HealthGate], sample: HealthSample) -> list[GateEvaluation]:
    return [evaluate_gate(g, sample) for g in gates]
