"""In-process pub/sub. Sinks: console, JSONL, SSE queue (ui), audit hash chain (run.py)."""
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from pydantic import BaseModel


class Event(BaseModel):
    kind: str
    ts: str
    data: dict


class EventBus:
    def __init__(self):
        self._subs: list[Callable[[Event], None]] = []

    def subscribe(self, fn: Callable[[Event], None]) -> None:
        self._subs.append(fn)

    def emit(self, kind: str, data: dict) -> Event:
        ev = Event(kind=kind, ts=datetime.now(timezone.utc).isoformat(), data=data)
        for fn in self._subs:
            fn(ev)
        return ev


class JsonlSink:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def __call__(self, ev: Event) -> None:
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(ev.model_dump()) + "\n")
