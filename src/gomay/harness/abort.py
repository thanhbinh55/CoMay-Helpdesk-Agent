"""One stop signal for the model, the tools and the loop, like the AbortSignal in Pi and DeepSeek Harness."""

import queue
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any, TypeVar

T = TypeVar("T")
POLL_SECONDS = 0.05


class Aborted(Exception):
    """The user asked to stop. Not a fault, so it is never retried or reported as one."""


class AbortSignal:
    def __init__(self) -> None:
        self._event = threading.Event()

    def abort(self) -> None:
        self._event.set()

    @property
    def aborted(self) -> bool:
        return self._event.is_set()

    def check(self) -> None:
        if self.aborted:
            raise Aborted

    def sleep(self, seconds: float) -> None:
        """Sleep, but wake at once when aborted."""
        if self._event.wait(seconds):
            raise Aborted


def iterate(
    source: Callable[[], Iterator[T]], *, signal: AbortSignal, deadline: float | None = None
) -> Iterator[T]:
    """Run `source()` on its own thread and stop as soon as the signal or the deadline says so.

    HTTP timeouts cover a single read, so a slow drip could last forever. The deadline covers the whole
    stream. An abandoned thread is a daemon and ends when its connection closes.
    """
    items: queue.SimpleQueue[tuple[str, Any]] = queue.SimpleQueue()
    stopped = threading.Event()

    def pump() -> None:
        try:
            for item in source():
                if stopped.is_set():
                    return
                items.put(("item", item))
            items.put(("end", None))
        except BaseException as error:  # Hand the original error to the waiting thread.
            items.put(("error", error))

    threading.Thread(target=pump, daemon=True).start()
    try:
        while True:
            signal.check()
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError("deadline passed")
            try:
                kind, value = items.get(timeout=POLL_SECONDS)
            except queue.Empty:
                continue
            if kind == "end":
                return
            if kind == "error":
                raise value
            yield value
    finally:
        stopped.set()
