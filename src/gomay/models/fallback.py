"""A chain of models, after the failover in Hermes: when the first fails, try the next."""

import time
from collections.abc import Sequence

from gomay.harness.types import Message, ModelReply

from .base import Listener, ModelClient, ModelError, ModelEvent

# A bad request or filtered content fails on any model, so those kinds are not here.
SWITCHABLE = frozenset(
    {
        "auth",
        "quota_exhausted",
        "rate_limit",
        "overloaded",
        "server_error",
        "timeout",
        "incomplete_stream",
        "certificate",
        "model_not_found",
        "repetition",
    }
)


class FallbackModel:
    """Try in order. A failed model rests for `cooldown` seconds so later turns do not wait for it."""

    def __init__(self, models: Sequence[ModelClient], *, cooldown: float = 60.0) -> None:
        self._models = list(models)
        self._cooldown = cooldown
        self._resting_until = [0.0] * len(self._models)

    @property
    def info(self):
        return self._models[self._candidates()[0]].info

    def complete(
        self,
        system: str,
        messages: Sequence[Message],
        *,
        listener: Listener | None = None,
        **options,
    ) -> ModelReply:
        failure: ModelError | None = None
        failed_window = 0
        for index in self._candidates():
            model = self._models[index]
            if (
                failure
                and failure.kind == "context_overflow"
                and model.info.context_window <= failed_window
            ):
                continue
            if failure and listener:
                listener(ModelEvent("fallback", {"model": model.info.name, "reason": failure.kind}))
            try:
                return model.complete(system, messages, listener=listener, **options)
            except ModelError as error:
                if error.kind not in SWITCHABLE and error.kind != "context_overflow":
                    raise
                if error.kind in SWITCHABLE:
                    self._resting_until[index] = time.monotonic() + self._cooldown
                failure, failed_window = error, model.info.context_window
        assert failure is not None
        raise failure

    def _candidates(self) -> list[int]:
        """Healthy models in priority order, or all of them when every one is resting."""
        now = time.monotonic()
        ready = [i for i, until in enumerate(self._resting_until) if until <= now]
        return ready or list(range(len(self._models)))
