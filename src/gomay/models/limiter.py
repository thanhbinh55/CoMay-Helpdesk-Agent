"""Stay under a provider's request rate instead of running into it.

FIT-AI allows 120 requests a minute per key and answers 429 with a one-minute wait, longer than a
customer turn can afford. Spacing calls on our side turns that cliff into a short delay.
"""

import threading
import time
from collections import deque
from collections.abc import Callable, Sequence

from gomay.harness.abort import AbortSignal
from gomay.harness.types import Message, ModelReply

from .base import ModelClient, ModelError


class RateLimited:
    """Share one instance between threads. Waiting respects the turn's deadline and abort signal."""

    def __init__(
        self,
        model: ModelClient,
        per_minute: int,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.model = model
        self.info = model.info
        self.per_minute = per_minute
        self._clock = clock
        self._sent: deque[float] = deque()
        self._lock = threading.Lock()

    def complete(
        self,
        system: str,
        messages: Sequence[Message],
        *,
        deadline: float | None = None,
        signal: AbortSignal | None = None,
        **options,
    ) -> ModelReply:
        signal = signal or AbortSignal()
        while (wait := self._reserve()) > 0:
            if deadline is not None and self._clock() + wait >= deadline:
                raise ModelError("rate_limit", "Đã chạm giới hạn số yêu cầu mỗi phút của khóa này.")
            signal.sleep(wait)
        return self.model.complete(system, messages, deadline=deadline, signal=signal, **options)

    def _reserve(self) -> float:
        """Take a slot and return 0, or return the seconds until the oldest slot frees up."""
        with self._lock:
            now = self._clock()
            while self._sent and now - self._sent[0] >= 60:
                self._sent.popleft()
            if len(self._sent) < self.per_minute:
                self._sent.append(now)
                return 0.0
            return 60 - (now - self._sent[0])
