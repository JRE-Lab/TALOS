# tests/test_gates.py
from talos.gates import evaluate_gate, evaluate_gates
from talos.schemas import GateEvaluation, HealthGate, HealthSample


def sample(**overrides) -> HealthSample:
    base = dict(host="TALOS-CANARY", ts="2026-06-12T00:00:00Z", service_state="Running",
                http_status=200, http_latency_ms=12.0, eventlog_errors=0, memory_mb=85.0)
    base.update(overrides)
    return HealthSample(**base)


def test_http_health_gate_passes_on_200():
    gate = HealthGate(metric="http_health", comparator="eq", threshold=200, window_s=120)
    ev = evaluate_gate(gate, sample())
    assert ev.passed and ev.observed == 200


def test_http_health_gate_breaches_on_500():
    gate = HealthGate(metric="http_health", comparator="eq", threshold=200, window_s=120)
    assert not evaluate_gate(gate, sample(http_status=500)).passed


def test_memory_gate_lt():
    gate = HealthGate(metric="memory_mb", comparator="lt", threshold=300, window_s=120)
    assert evaluate_gate(gate, sample(memory_mb=120)).passed
    assert not evaluate_gate(gate, sample(memory_mb=512)).passed


def test_service_state_gate_string_eq():
    gate = HealthGate(metric="service_state", comparator="eq", threshold="Running", window_s=120)
    assert evaluate_gate(gate, sample()).passed
    assert not evaluate_gate(gate, sample(service_state="Stopped")).passed


def test_numeric_metric_with_string_threshold_is_coerced():
    gate = HealthGate(metric="memory_mb", comparator="lt", threshold="300", window_s=120)
    assert evaluate_gate(gate, sample(memory_mb=120)).passed
    assert not evaluate_gate(gate, sample(memory_mb=512)).passed


def test_uncoercible_string_threshold_breaches_instead_of_crashing():
    gate = HealthGate(metric="memory_mb", comparator="lt", threshold="Running", window_s=120)
    ev = evaluate_gate(gate, sample(memory_mb=85.0))
    assert not ev.passed and ev.observed == 85.0


def test_string_metric_with_numeric_threshold_breaches_instead_of_crashing():
    gate = HealthGate(metric="service_state", comparator="lt", threshold=200, window_s=120)
    ev = evaluate_gate(gate, sample())
    assert not ev.passed and ev.observed == "Running"


def test_evaluate_gates_returns_one_eval_per_gate():
    gates = [
        HealthGate(metric="http_health", comparator="eq", threshold=200, window_s=120),
        HealthGate(metric="eventlog_errors", comparator="lte", threshold=2, window_s=120),
    ]
    evs = evaluate_gates(gates, sample(eventlog_errors=5))
    assert [e.passed for e in evs] == [True, False]
    assert all(isinstance(e, GateEvaluation) for e in evs)
