"""Write contract events to `trace.jsonl` and `audit.jsonl` per run (F8).

Share D1's redaction rules while keeping the cross-process lock and crash recovery of the CLI.
"""

import os
import threading
from collections import defaultdict
from contextlib import nullcontext
from pathlib import Path

from gomay.contracts.quality import Event
from gomay.harness.privacy import log_id, scrub
from gomay.quality.sanitize import sanitize_details

from .locking import exclusive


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
                    "details": sanitize_details(scrub(event.details)),
                }
            )
            run_id = event.run_id
            folder = self._path(run_id) if self.directory else None
            with exclusive(folder / ".lock") if folder else nullcontext():
                last = self._last(run_id) if folder else self._seq[run_id]
                event = event.model_copy(update={"seq": last + 1})
                if folder:
                    # Create both channels even on turns with no tool call. Never touch
                    # an existing file through a symlink or change its timestamps.
                    if last == 0:
                        for channel in ("trace", "audit"):
                            try:
                                (folder / f"{channel}.jsonl").touch(mode=0o600, exist_ok=False)
                            except FileExistsError:
                                pass
                    path = folder / f"{event.channel}.jsonl"
                    fd = os.open(
                        path,
                        os.O_APPEND | os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0),
                        0o600,
                    )
                    with os.fdopen(fd, "a", encoding="utf-8") as file:
                        file.write(event.model_dump_json() + "\n")
                        if event.channel == "audit":
                            file.flush()
                            os.fsync(file.fileno())
                self._seq[run_id] = event.seq
                self.events.append(event)

    def of_run(self, run_id: str) -> list[Event]:
        return [e for e in self.events if e.run_id == log_id(run_id)]

    def _path(self, run_id: str) -> Path:
        if not run_id or run_id.startswith(".") or any(c in run_id for c in "/\\:"):
            raise ValueError(f"Mã lượt chạy không hợp lệ: {run_id!r}.")
        folder = self.directory / run_id
        if folder.is_symlink() or (folder / ".lock").is_symlink():
            raise ValueError("Đường dẫn nhật ký không hợp lệ.")
        return folder

    def _last(self, run_id: str) -> int:
        """Keep numbering after a restart (E07)."""
        if not self.directory:
            return 0
        last = 0
        for channel in ("trace", "audit"):
            path = self._path(run_id) / f"{channel}.jsonl"
            if path.is_symlink():
                raise ValueError("Từ chối ghi qua liên kết nhật ký.")

            if not path.exists():
                continue

            raw = path.read_bytes()
            complete = raw[: raw.rfind(b"\n") + 1]
            if len(complete) != len(raw):
                with path.open("r+b") as file:
                    file.truncate(len(complete))
            if complete:
                previous = Event.model_validate_json(complete.rstrip().rsplit(b"\n", 1)[-1])
                if previous.run_id != run_id or previous.channel != channel:
                    raise ValueError("Nhật ký thuộc lượt chạy hoặc kênh khác.")
                last = max(last, previous.seq)
        return last
