# tests/test_hashchain.py
from talos.audit.hashchain import GENESIS, HashChain


def test_first_record_links_to_genesis(tmp_path):
    chain = HashChain(tmp_path / "audit.jsonl")
    rec = chain.append(actor="planner", action="plan_created", payload={"patch_id": "s1"})
    assert rec.seq == 0 and rec.prev_hash == GENESIS and len(rec.hash) == 64


def test_records_link_and_verify(tmp_path):
    chain = HashChain(tmp_path / "audit.jsonl")
    chain.append(actor="planner", action="plan_created", payload={"a": 1})
    chain.append(actor="executor", action="deploy", payload={"host": "TALOS-CANARY"})
    chain.append(actor="human", action="approve", payload={"ring": "ring1"})
    ok, bad_seq = HashChain(tmp_path / "audit.jsonl").verify()
    assert ok and bad_seq is None


def test_tampering_one_byte_breaks_verify(tmp_path):
    path = tmp_path / "audit.jsonl"
    chain = HashChain(path)
    chain.append(actor="planner", action="plan_created", payload={"a": 1})
    chain.append(actor="executor", action="deploy", payload={"host": "TALOS-CANARY"})
    tampered = path.read_text().replace("TALOS-CANARY", "TALOS-CANARZ")
    path.write_text(tampered)
    ok, bad_seq = HashChain(path).verify()
    assert not ok and bad_seq == 1


def test_trailing_truncation_still_verifies(tmp_path):
    """Pins the documented limit (module docstring): verify() proves prefix
    integrity only, so deleting trailing records is NOT detected — an external
    head pointer is M3 scope. Keeps the demo claim precise: "flip a byte ->
    FAIL", not "delete a record -> FAIL"."""
    path = tmp_path / "audit.jsonl"
    chain = HashChain(path)
    chain.append(actor="planner", action="plan_created", payload={"a": 1})
    chain.append(actor="executor", action="deploy", payload={"host": "TALOS-CANARY"})
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text(lines[0] + "\n", encoding="utf-8")  # drop the last record
    assert HashChain(path).verify() == (True, None)


def test_reopened_chain_continues_sequence(tmp_path):
    path = tmp_path / "audit.jsonl"
    HashChain(path).append(actor="a", action="x", payload={})
    rec = HashChain(path).append(actor="b", action="y", payload={})
    assert rec.seq == 1
    assert HashChain(path).verify() == (True, None)
