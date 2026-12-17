"""Write contract events to `trace.jsonl` and `audit.jsonl` per run (F8).

Stands in for `EventLog` of module D until D1 is merged: both take an `Event` through `emit` and number
events per run. Text is scanned once more here, because a log outlives every other copy.
"""

import json
import threading
from collections import defaultdict
from pathlib import Path

from gomay.contracts.quality import Event
from gomay.harness.privacy import log_id, scrub


class EventSink:
    def __init__(self, directory: Path | None = None) -> None:
        self.directory = directory
        self.events: list[Event] = []
        self._lock = threading.Lock()
        self._seq: dict[str, int] = defaultdict(int)

    def emit(self, event: Event) -> None:
        with self._lock:
            event = event.model_copy(
                update={
                    **{
                        key: log_id(value)
                        for key, value in event.model_dump().items()
                        if isinstance(value, str)
                    },
                    "details": scrub(event.details),
                }
            )
            if event.run_id not in self._seq:
                self._seq[event.run_id] = self._last(event.run_id)
            self._seq[event.run_id] += 1
            event = event.model_copy(update={"seq": self._seq[event.run_id]})
            self.events.append(event)
            if self.directory:
                path = self._path(event.run_id) / f"{event.channel}.jsonl"
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("a", encoding="utf-8") as file:
                    file.write(event.model_dump_json() + "\n")

    def of_run(self, run_id: str) -> list[Event]:
        return [e for e in self.events if e.run_id == log_id(run_id)]

    def _path(self, run_id: str) -> Path:
        if not run_id or run_id.startswith(".") or any(c in run_id for c in "/\\:"):
            raise ValueError(f"Mã lượt chạy không hợp lệ: {run_id!r}.")
        return self.directory / run_id

    def _last(self, run_id: str) -> int:
        """Keep numbering after a restart (E07)."""
        if not self.directory:
            return 0
        last = 0
        for path in self._path(run_id).glob("*.jsonl"):
            for line in path.read_text(encoding="utf-8").splitlines():
                last = max(last, json.loads(line)["seq"])
        return last
