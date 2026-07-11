# src/talos/audit/hashchain.py
"""Tamper-evident audit log: hash = sha256(prev_hash || canonical(record)).
Flip one byte anywhere and verify() pinpoints the first broken record.

Known limits: verify() proves prefix integrity only. Deleting trailing records
leaves a shorter but internally consistent chain, so truncation passes — detecting
it needs a head pointer stored outside the file (M3 scope, if ever)."""
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from pydantic import BaseModel

GENESIS = "0" * 64


class AuditRecord(BaseModel):
    seq: int
    ts: str
    actor: str
    action: str
    payload_sha256: str
    prev_hash: str
    hash: str


def _canonical(d: dict) -> str:
    return json.dumps(d, sort_keys=True, separators=(",", ":"))


def _record_hash(seq: int, ts: str, actor: str, action: str,
                 payload_sha256: str, prev_hash: str) -> str:
    body = _canonical({"seq": seq, "ts": ts, "actor": actor,
                       "action": action, "payload_sha256": payload_sha256})
    return hashlib.sha256((prev_hash + body).encode()).hexdigest()


class HashChain:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._records = self._load()

    def _load(self) -> list[dict]:
        if not self.path.exists():
            return []
        return [json.loads(line) for line in
                self.path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def append(self, actor: str, action: str, payload: dict) -> AuditRecord:
        prev_hash = self._records[-1]["hash"] if self._records else GENESIS
        seq = len(self._records)
        ts = datetime.now(timezone.utc).isoformat()
        payload_sha256 = hashlib.sha256(_canonical(payload).encode()).hexdigest()
        rec = AuditRecord(
            seq=seq, ts=ts, actor=actor, action=action,
            payload_sha256=payload_sha256, prev_hash=prev_hash,
            hash=_record_hash(seq, ts, actor, action, payload_sha256, prev_hash),
        )
        line = json.dumps({**rec.model_dump(), "payload": payload}, sort_keys=True)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
        self._records.append(json.loads(line))
        return rec

    def verify(self) -> tuple[bool, int | None]:
        """Recompute the chain; (False, seq) at the first edited/reordered record.

        Catches any in-place mutation, insertion, or reordering. Does NOT catch
        truncation of trailing records — a shortened chain still verifies (see
        module docstring; an external head pointer is M3 scope)."""
        prev_hash = GENESIS
        for i, r in enumerate(self._records):
            payload_sha256 = hashlib.sha256(_canonical(r["payload"]).encode()).hexdigest()
            expected = _record_hash(r["seq"], r["ts"], r["actor"], r["action"],
                                    payload_sha256, prev_hash)
            if r["seq"] != i or r["prev_hash"] != prev_hash or r["hash"] != expected \
                    or r["payload_sha256"] != payload_sha256:
                return False, i
            prev_hash = r["hash"]
        return True, None
